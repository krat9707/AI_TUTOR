"""Chunk study material and retrieve context with embeddings or BM25."""

import hashlib
import heapq
import math
import os
import re
from collections import Counter, defaultdict
from threading import Lock
from typing import List, Optional

import numpy as np

from .embedding_cache import cache_path, delete_cache, load_cache, model_cache_key, save_cache
from .embeddings import CLOUDFLARE_MODEL, DIMENSIONS, embed_chunks, embed_query, embedding_models
from .provider_events import fallback as provider_fallback
from .reranking import rerank


def _text_hash(text: str) -> str:
    """Short SHA-256 fingerprint of the raw text."""
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


class _BM25Index:
    def __init__(self, chunks: list[str]):
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths = []
        for index, chunk in enumerate(chunks):
            words = re.findall(r"\w+", chunk.lower())
            lengths.append(len(words))
            for term, frequency in Counter(words).items():
                self.postings[term].append((index, frequency))
        self.size = len(chunks)
        average = (sum(lengths) / self.size if self.size else 0) or 1
        self.length_norms = [1.5 * (0.25 + 0.75 * length / average) for length in lengths]

    def scores(self, query: str) -> list[float]:
        scores = [0.0] * self.size
        for term, query_frequency in Counter(re.findall(r"\w+", query.lower())).items():
            matches = self.postings.get(term, ())
            document_frequency = len(matches)
            weight = query_frequency * math.log1p((self.size - document_frequency + 0.5) / (document_frequency + 0.5))
            for index, frequency in matches:
                scores[index] += weight * frequency * 2.5 / (frequency + self.length_norms[index])
        return scores


def fuse_rankings(semantic: list[int], lexical: list[int], limit: int) -> list[int]:
    """Combine ranked chunk IDs without comparing scores from different rankers."""
    scores: dict[int, float] = {}
    for ranking in (semantic, lexical):
        for rank, index in enumerate(ranking, start=1):
            scores[index] = scores.get(index, 0.0) + 1 / (60 + rank)
    return sorted(scores, key=scores.__getitem__, reverse=True)[:limit]


# ── RAGHelper ─────────────────────────────────────────────────────────────────

class RAGHelper:
    CHUNK_SIZE    = 512
    CHUNK_OVERLAP = 80

    def __init__(self, cache_dir: Optional[str] = None):
        self.cache_dir = cache_dir
        self._embedding_limit = int(os.getenv("AXIOM_MAX_EMBEDDING_CHUNKS", "4096"))
        if self._embedding_limit < 0:
            raise ValueError("AXIOM_MAX_EMBEDDING_CHUNKS must be nonnegative")
        self.chunks            : List[str]            = []
        self._vectors_by_model: dict[str, np.ndarray] = {}
        self.source_text = ""
        self._source_key = ""
        self._index_lock = Lock()
        self._source_cached = False
        self._lexical_index: _BM25Index | None = None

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
        self._lexical_index = None
        self._vectors_by_model.clear()
        if cached.model and cached.embeddings is not None:
            self._vectors_by_model[cached.model] = cached.embeddings
        self.source_text = cached.raw_text or raw_text
        self._source_key = text_hash
        self._source_cached = True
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
            cache_dir = self.cache_dir
            entry = model_cache_key(self._source_key, model, self.chunks) if cache_dir and self._source_key else ""
            vectors = None
            if cache_dir and entry:
                path = cache_path(cache_dir, entry)
                cached = load_cache(path, entry, cache_dir, models={model}, dimensions=DIMENSIONS)
                if cached is not None and cached.chunks == self.chunks:
                    vectors = cached.embeddings
            if vectors is None:
                vectors = embed_chunks(self.chunks, key, model)
                if vectors is not None and cache_dir and entry:
                    save_cache(path, self.chunks, vectors, entry, cache_dir, model=model)
            if vectors is None:
                return None
            self._vectors_by_model[model] = vectors
            if cache_dir and entry and not self._source_cached:
                source_path = cache_path(cache_dir, self._source_key)
                self._source_cached = save_cache(source_path, self.chunks, None, self._source_key, cache_dir,
                                                 raw_text=self.source_text)
            return vectors

    def _build_index(self) -> None:
        if len(self.chunks) > self._embedding_limit:
            return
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
        self._lexical_index = None
        self._vectors_by_model.clear()
        self.source_text = raw_text
        self._source_key = source_key or (_text_hash(raw_text) if raw_text else "")
        self._source_cached = False

        if 0 < len(chunks) <= self._embedding_limit and embedding_models(include_rate_limited=True):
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
        if len(self.chunks) > self._embedding_limit:
            return None
        for model, key in embedding_models().items():
            vector = embed_query(question, key, model)
            if vector is not None:
                vectors = self._index_for_model(model, key)
                if vectors is not None:
                    if model != CLOUDFLARE_MODEL and CLOUDFLARE_MODEL in embedding_models(include_rate_limited=True):
                        provider_fallback("embedding", "voyage")
                    return vectors @ vector
        if embedding_models(include_rate_limited=True):
            provider_fallback("embedding", "bm25")
        return None

    def query(self, question: str, k: int = 8) -> List[str]:
        if not self.chunks or k <= 0:
            return []
        if not question.strip():
            return self.chunks[:k]

        candidate_limit = max(k, min(k * 2, 24))
        semantic = self._semantic_scores(question)
        if self._lexical_index is None:
            self._lexical_index = _BM25Index(self.chunks)
        scores = self._lexical_index.scores(question)
        lexical = heapq.nlargest(candidate_limit, range(len(scores)), key=scores.__getitem__)
        lexical_matches = [i for i in lexical if scores[i] > 0]
        if semantic is not None:
            semantic_rank = np.argsort(-semantic, kind="stable")[:candidate_limit].tolist()
            ranked = fuse_rankings(semantic_rank, lexical_matches, candidate_limit)
            candidates = [self.chunks[i] for i in ranked]
            fallback = candidates[:k]
        else:
            candidates = [self.chunks[i] for i in lexical]
            fallback = [self.chunks[i] for i in lexical_matches[:k]] or self.chunks[:k]
        return rerank(question, candidates, k) or fallback

    def count(self) -> int:
        return len(self.chunks)

    def clear(self) -> None:
        if self.cache_dir and self._source_cached:
            keys = [self._source_key] + [model_cache_key(self._source_key, model, self.chunks)
                                         for model in self._vectors_by_model]
            for key in keys:
                delete_cache(cache_path(self.cache_dir, key), self.cache_dir, key)
        self.chunks = []
        self._lexical_index = None
        self._vectors_by_model.clear()
        self.source_text = ""
        self._source_key = ""
        self._source_cached = False
