"""Chunk study material and retrieve context with embeddings or BM25."""

import hashlib
import math
import os
import re
from collections import Counter
from threading import Lock
from typing import List, Optional

import numpy as np

from .embedding_cache import cache_path, delete_cache, load_cache, save_cache
from .embeddings import DIMENSIONS, embed_chunks, embed_query, embedding_models
from .reranking import rerank


def _text_hash(text: str) -> str:
    """Short SHA-256 fingerprint of the raw text."""
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _bm25(query: str, chunks: List[str],
          k1: float = 1.5, b: float = 0.75) -> List[float]:
    q_terms = re.findall(r"\w+", query.lower())
    if not q_terms:
        return [0.0] * len(chunks)
    tokenized: List[Counter] = []
    df: Counter = Counter()
    total_len = 0
    for chunk in chunks:
        words = re.findall(r"\w+", chunk.lower())
        tf = Counter(words)
        tokenized.append(tf)
        total_len += len(words)
        for term in set(q_terms) & set(words):
            df[term] += 1
    N = len(chunks)
    avg_len = total_len / N if N else 1
    scores = []
    for tf in tokenized:
        dl = sum(tf.values())
        s = 0.0
        for term in q_terms:
            if term not in tf:
                continue
            idf  = math.log((N - df[term] + 0.5) / (df[term] + 0.5) + 1)
            tf_n = (tf[term] * (k1 + 1)) / (tf[term] + k1 * (1 - b + b * dl / avg_len))
            s   += idf * tf_n
        scores.append(s)
    return scores


# ── RAGHelper ─────────────────────────────────────────────────────────────────

class RAGHelper:
    CHUNK_SIZE    = 512
    CHUNK_OVERLAP = 80

    def __init__(self, cache_dir: Optional[str] = None):
        self.cache_dir = cache_dir
        self.chunks            : List[str]            = []
        self._vectors_by_model: dict[str, np.ndarray] = {}
        self.source_text = ""
        self._source_key = ""
        self._index_lock = Lock()
        self._last_cache_file  : Optional[str]        = None   # set after save

    # ── Chunker ───────────────────────────────────────────────────────────

    def _split(self, text: str) -> List[str]:
        """Boundary-aware chunker — paragraph > sentence > line."""
        chunks: List[str] = []
        text = text.strip()
        start = 0
        while start < len(text):
            end = min(start + self.CHUNK_SIZE, len(text))
            if end < len(text):
                for sep in ["\n\n", ".\n", ". ", "!\n", "? ", "\n"]:
                    idx = text.rfind(sep, start + self.CHUNK_SIZE // 2, end)
                    if idx != -1:
                        end = idx + len(sep)
                        break
            chunk = text[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if end == len(text):
                break
            next_start = end - self.CHUNK_OVERLAP
            if next_start <= start:
                next_start = start + 1
            start = next_start
        return chunks

    # ── Cache path ────────────────────────────────────────────────────────

    def restore_cache(self, text_hash: str, raw_text: str = "") -> bool:
        if not self.cache_dir or not text_hash:
            return False
        path = cache_path(self.cache_dir, text_hash)
        models = embedding_models(include_rate_limited=True)
        cached = load_cache(path, text_hash, self.cache_dir, models=set(models), dimensions=DIMENSIONS)
        if cached is None:
            return False
        self.chunks = cached.chunks
        self._vectors_by_model.clear()
        if cached.model and cached.embeddings is not None:
            self._vectors_by_model[cached.model] = cached.embeddings
        self.source_text = cached.raw_text or raw_text
        self._source_key = text_hash
        self._last_cache_file = path
        if not self._vectors_by_model:
            self._build_index()
        return True

    @property
    def embeddings(self) -> np.ndarray | None:
        return next(iter(self._vectors_by_model.values()), None)

    def _index_for_model(self, model: str, key: str) -> np.ndarray | None:
        with self._index_lock:
            if model in self._vectors_by_model:
                return self._vectors_by_model[model]
            vectors = embed_chunks(self.chunks, key, model)
            if vectors is None:
                return None
            self._vectors_by_model[model] = vectors
            if self.cache_dir and self._source_key:
                path = cache_path(self.cache_dir, self._source_key)
                save_cache(path, self.chunks, vectors, self._source_key, self.cache_dir,
                           model=model, raw_text=self.source_text)
                self._last_cache_file = path
            return vectors

    def _build_index(self) -> None:
        for model, key in embedding_models().items():
            if self._index_for_model(model, key) is not None:
                return

    def _ingest(self, chunks: List[str], raw_text: str = "", source_key: str = "") -> None:
        """
        Store chunks, build fresh index.
        raw_text is hashed to derive the cache filename.
        Old cache for THIS content is NOT deleted here — we only delete
        when documents are explicitly cleared.
        (Different sessions sharing the same PDF reuse the same cache.)
        """
        self.chunks = chunks
        self._vectors_by_model.clear()
        self.source_text = raw_text
        self._source_key = source_key or (_text_hash(raw_text) if raw_text else "")
        self._last_cache_file = None

        if chunks and embedding_models(include_rate_limited=True):
            if not self.restore_cache(self._source_key, raw_text):
                self._build_index()

    # ── Loaders ───────────────────────────────────────────────────────────

    def load_pdf_ocr(self, pages: list, raw_text: str = "", source_key: str = "") -> bool:
        chunks: List[str] = []
        for page in pages:
            text = (page.get("markdown") or "").strip()
            if not text:
                continue
            pnum = page.get("index", 0) + 1
            full = f"[Page {pnum}]\n{text}"
            chunks.extend(self._split(full) if len(full) > self.CHUNK_SIZE else [full])
        print(f"[RAGHelper] OCR: {len(pages)} pages → {len(chunks)} chunks", flush=True)
        self._ingest(chunks, raw_text=raw_text, source_key=source_key)
        return len(self.chunks) > 0

    def load_raw(self, text: str, source_key: str = "") -> None:
        chunks = self._split(text)
        print(f"[RAGHelper] Raw text: {len(chunks)} chunks", flush=True)
        self._ingest(chunks, raw_text=text, source_key=source_key)

    def load_from_cache_or_raw(self, text: str, source_key: str = "") -> bool:
        """
        Restore retrieval for a previously saved study session.
        Tries cache first (instant). Falls back to re-embedding from text.
        Returns True if semantic index is ready (or BM25 is active).
        """
        if not text.strip():
            return False

        text_hash = source_key or _text_hash(text)
        if self.restore_cache(text_hash, text):
            return True

        self.load_raw(text, source_key=source_key)
        return len(self.chunks) > 0

    # ── Retrieval ─────────────────────────────────────────────────────────

    def _semantic_scores(self, question: str) -> np.ndarray | None:
        for model, key in embedding_models().items():
            vector = embed_query(question, key, model)
            if vector is not None:
                vectors = self._index_for_model(model, key)
                if vectors is not None:
                    return vectors @ vector
        return None

    def query(self, question: str, k: int = 8) -> List[str]:
        if not self.chunks or k <= 0:
            return []
        if not question.strip():
            return self.chunks[:k]

        candidate_limit = max(k, min(k * 2, 24))
        semantic = self._semantic_scores(question)
        if semantic is not None:
            ranked = np.argsort(semantic)[::-1][:candidate_limit]
            candidates = [self.chunks[i] for i in ranked]
            fallback = candidates[:k]
        else:
            scores = _bm25(question, self.chunks)
            ranked = sorted(range(len(scores)), key=lambda i: -scores[i])[:candidate_limit]
            candidates = [self.chunks[i] for i in ranked]
            fallback = [self.chunks[i] for i in ranked[:k] if scores[i] > 0] or self.chunks[:k]
        return rerank(question, candidates, k) or fallback

    def count(self) -> int:
        return len(self.chunks)

    def clear(self) -> None:
        # Delete the cache file we last wrote (named by content hash)
        last = getattr(self, "_last_cache_file", None)
        if last:
            fname = os.path.basename(last)
            h = fname.replace("embed_", "").replace(".npz", "") \
                if fname.startswith("embed_") else ""
            delete_cache(last, cache_dir=self.cache_dir or "", text_hash=h)
        self.chunks            = []
        self._vectors_by_model.clear()
        self.source_text = ""
        self._source_key = ""
        self._last_cache_file  = None
