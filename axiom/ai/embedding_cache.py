"""Content-addressed NumPy embedding files and their on-disk LRU index."""

import hashlib
import json
import os
import re
import zipfile
import threading
import time
from dataclasses import dataclass
from tempfile import NamedTemporaryFile

import numpy as np

_CACHE_MAX_BYTES = 200 * 1024 * 1024


@dataclass
class CachedIndex:
    chunks: list[str]
    embeddings: np.ndarray | None
    raw_text: str
    model: str | None


def cache_path(cache_dir: str, text_hash: str) -> str:
    """Return the path for a validated cache key."""
    if not isinstance(text_hash, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", text_hash):
        raise ValueError("Invalid embedding cache key")
    return os.path.join(cache_dir, f"embed_{text_hash}.npz")


def model_cache_key(source_key: str, model: str, chunks: list[str]) -> str:
    """Bind vectors to the private source key, exact chunk sequence, and model."""
    identity = json.dumps([source_key, model, chunks], ensure_ascii=False)
    return hashlib.sha256(identity.encode()).hexdigest()


def _index_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "cache_index.json")


# ── LRU index ─────────────────────────────────────────────────────────────────
# cache_index.json  →  { text_hash: { "path": str, "size": int, "last_used": float } }
# - Written on every save and every cache hit
# - Used for LRU eviction when cache exceeds _CACHE_MAX_BYTES

_idx_lock = threading.Lock()   # protects concurrent index reads/writes


def _read_index(cache_dir: str) -> dict:
    path = _index_path(cache_dir)
    try:
        if os.path.exists(path):
            with open(path, "r") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _write_index(cache_dir: str, index: dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_dir, delete=False) as f:
            temporary = f.name
            json.dump(index, f)
        os.replace(temporary, _index_path(cache_dir))
        temporary = None
    except Exception:
        print("[Cache] Index write failed", flush=True)
    finally:
        if temporary:
            os.unlink(temporary)


def _touch_index(cache_dir: str, text_hash: str, path: str, size: int) -> None:
    """Record or update a cache entry's last-used timestamp."""
    with _idx_lock:
        index = _read_index(cache_dir)
        index[text_hash] = {
            "path":      path,
            "size":      size,
            "last_used": time.time(),
        }
        _write_index(cache_dir, index)


def _remove_from_index(cache_dir: str, text_hash: str) -> None:
    with _idx_lock:
        index = _read_index(cache_dir)
        index.pop(text_hash, None)
        _write_index(cache_dir, index)


def _cache_total_bytes(cache_dir: str, index: dict) -> int:
    """Sum of sizes of all tracked cache files that still exist on disk."""
    total = 0
    for key in index:
        try:
            p = cache_path(cache_dir, key)
            if os.path.isfile(p) and not os.path.islink(p):
                total += os.path.getsize(p)
        except (ValueError, OSError):
            continue
    return total


def _evict_lru(cache_dir: str, needed_bytes: int,
               max_bytes: int) -> None:
    """
    Delete LRU cache files until (total + needed_bytes) fits within max_bytes.
    If even a full wipe isn't enough (single file > limit), wipes everything.
    """
    with _idx_lock:
        index = _read_index(cache_dir)
        total = _cache_total_bytes(cache_dir, index)

        if total + needed_bytes <= max_bytes:
            return  # nothing to do

        print(f"[Cache] Over limit: {(total+needed_bytes)/1024/1024:.1f} MB / "
              f"{max_bytes/1024/1024:.0f} MB — evicting LRU entries", flush=True)

        # Sort by last_used ascending (oldest first)
        lru_order = sorted(
            index.items(),
            key=lambda kv: kv[1].get("last_used", 0),
        )

        freed = 0
        for h, entry in lru_order:
            if total + needed_bytes - freed <= max_bytes:
                break
            try:
                p = cache_path(cache_dir, h)
                sz = os.path.getsize(p) if os.path.isfile(p) and not os.path.islink(p) else 0
                if sz:
                    os.remove(p)
                    freed += sz
                    print(f"[Cache] Evicted {p} ({sz/1024/1024:.1f} MB)", flush=True)
            except Exception as e:
                print("[Cache] Eviction error", flush=True)
            del index[h]

        # If still over limit (e.g. single incoming file > max), wipe all
        if total + needed_bytes - freed > max_bytes:
            print("[Cache] Still over limit after LRU — wiping entire cache",
                  flush=True)
            for h, entry in list(index.items()):
                try:
                    p = cache_path(cache_dir, h)
                    if os.path.isfile(p) and not os.path.islink(p):
                        os.remove(p)
                except Exception:
                    pass
            index = {}

        _write_index(cache_dir, index)


# ── Core cache I/O ────────────────────────────────────────────────────────────

def save_cache(path: str, chunks: list[str], embeddings: np.ndarray | None,
               text_hash: str, cache_dir: str, *, model: str = "", raw_text: str = "") -> bool:
    """
    Save source text or a model-specific embedding file with LRU eviction.
    """
    temporary_path = None
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

        vector_bytes = embeddings.nbytes if embeddings is not None else 0
        estimated = vector_bytes + sum(len(c.encode()) for c in chunks) + len(raw_text.encode()) + 4096

        if estimated > _CACHE_MAX_BYTES:
            return False
        if cache_dir:
            _evict_lru(cache_dir, estimated, _CACHE_MAX_BYTES)

        with NamedTemporaryFile(dir=os.path.dirname(path) or ".", delete=False) as temporary:
            temporary_path = temporary.name
            fields = {"chunks": np.asarray(chunks), "text_hash": np.array([text_hash]),
                      "raw_text": np.array([raw_text])}
            if embeddings is not None:
                fields.update(embeddings=embeddings, model=np.array([model]))
            np.savez_compressed(temporary, **fields)
        if os.path.getsize(temporary_path) > _CACHE_MAX_BYTES:
            return False
        os.replace(temporary_path, path)
        temporary_path = None
        actual_size = os.path.getsize(path)
        mb = actual_size / 1024 / 1024
        print(f"[Cache] Saved {path} ({mb:.1f} MB)", flush=True)

        if cache_dir:
            _touch_index(cache_dir, text_hash, path, actual_size)
        return True

    except Exception as e:
        print(f"[Cache] Save failed: {e}", flush=True)
        return False
    finally:
        if temporary_path:
            os.unlink(temporary_path)


def load_cache(path: str, expected_hash: str, cache_dir: str, *,
               models: set[str], dimensions: int) -> CachedIndex | None:
    """Reuse source chunks from old caches and vectors from the current model."""
    try:
        if os.path.islink(path) or os.path.getsize(path) > _CACHE_MAX_BYTES:
            return None
        with zipfile.ZipFile(path) as archive:
            if sum(member.file_size for member in archive.infolist()) > _CACHE_MAX_BYTES:
                return None
        with np.load(path, allow_pickle=False) as data:
            if str(data["text_hash"][0]) != expected_hash:
                return None
            chunks = data["chunks"].tolist()
            if not isinstance(chunks, list) or not chunks or not all(isinstance(c, str) for c in chunks):
                return None
            raw_text = str(data["raw_text"][0]) if "raw_text" in data else ""
            embeddings = None
            model = str(data["model"][0]) if "model" in data else None
            if model in models and "embeddings" in data:
                vectors = data["embeddings"].astype(np.float32)
                if vectors.shape == (len(chunks), dimensions) and np.isfinite(vectors).all():
                    embeddings = vectors
        size       = os.path.getsize(path)
        mb         = size / 1024 / 1024
        print(f"[Cache] Hit — {len(chunks)} chunks ({mb:.1f} MB)", flush=True)

        # Update LRU timestamp
        if cache_dir:
            _touch_index(cache_dir, expected_hash, path, size)

        return CachedIndex(chunks, embeddings, raw_text, model if embeddings is not None else None)
    except FileNotFoundError:
        return None
    except Exception as e:
        print("[Cache] Incompatible or invalid cache — rebuild from source", flush=True)
        return None


def delete_cache(path: str, cache_dir: str = "",
                  text_hash: str = "") -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
            print(f"[Cache] Deleted {path}", flush=True)
        if cache_dir and text_hash:
            _remove_from_index(cache_dir, text_hash)
    except Exception as e:
        print(f"[Cache] Delete failed: {e}", flush=True)
