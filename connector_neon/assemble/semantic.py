"""Local MiniLM semantic search with SQLite vector cache and graceful fallback.

Automatically discovers the local semantic model & vendor packages from `Connector_Neon/runtime`
or read-only from `Connector_Evo/runtime`. If onnxruntime/fastembed or the model directory is
unavailable, degrades cleanly to `{}` without breaking retrieval.
"""
import hashlib
import math
from pathlib import Path
import sqlite3
import struct
import sys


def _pack_vec(vec: list[float]) -> bytes:
    return struct.pack(f'<{len(vec)}f', *vec)


def _unpack_vec(blob: bytes) -> tuple[float, ...]:
    count = len(blob) // 4
    return struct.unpack(f'<{count}f', blob)


def _cosine(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return (dot / (na * nb)) if (na > 0 and nb > 0) else 0.0


class SemanticIndex:
    def __init__(self, cache_db_path: Path | str, model_dir: Path | str | None = None):
        self.cache_db_path = Path(cache_db_path)
        self.model_dir = Path(model_dir) if model_dir else None
        self._embedder = None
        self._tried_load = False

    def _ensure_vendor_on_path(self) -> None:
        if self.model_dir is None:
            return
        vendor = self.model_dir.parent / 'vendor' / 'semantic'
        if vendor.exists() and str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))

    def _load_embedder(self):
        if self._tried_load:
            return self._embedder
        self._tried_load = True
        if self.model_dir is None or not self.model_dir.exists():
            return None
        self._ensure_vendor_on_path()
        try:
            from fastembed import TextEmbedding  # type: ignore
            self._embedder = TextEmbedding(
                model_name='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',
                cache_dir=str(self.model_dir),
                local_files_only=True,
            )
        except Exception:
            self._embedder = None
        return self._embedder

    def _open_cache(self):
        self.cache_db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.cache_db_path)
        db.execute('CREATE TABLE IF NOT EXISTS vec_cache(text_hash TEXT PRIMARY KEY, vec BLOB NOT NULL)')
        return db

    def _embed_many(self, texts: list[str]) -> list[tuple[float, ...]] | None:
        embedder = self._load_embedder()
        if embedder is None:
            return None
        db = self._open_cache()
        try:
            hashes = [hashlib.sha256(t.encode('utf-8')).hexdigest() for t in texts]
            cached: dict[str, tuple[float, ...]] = {}
            missing_idx = []
            for idx, h in enumerate(hashes):
                row = db.execute('SELECT vec FROM vec_cache WHERE text_hash=?', (h,)).fetchone()
                if row:
                    cached[h] = _unpack_vec(row[0])
                else:
                    missing_idx.append(idx)
            if missing_idx:
                to_encode = [texts[i][:1200] for i in missing_idx]
                vecs = list(embedder.embed(to_encode))
                for i, v in zip(missing_idx, vecs):
                    floats = [float(x) for x in v]
                    h = hashes[i]
                    cached[h] = tuple(floats)
                    db.execute('INSERT OR REPLACE INTO vec_cache(text_hash, vec) VALUES(?, ?)', (h, _pack_vec(floats)))
                db.commit()
            return [cached[h] for h in hashes]
        except Exception:
            return None
        finally:
            db.close()

    def score_texts(self, query: str, documents: dict[str, str], *, context: str = '') -> dict[str, float]:
        """A long place path must not drown out a short player action."""
        if not query or not documents:
            return {}
        queries = [query[:1200]] + ([context[:1200]] if context else [])
        texts = queries + [text[:1200] for text in documents.values()]
        vecs = self._embed_many(texts)
        if not vecs or len(vecs) != len(texts):
            return {}
        scores = {}
        for key, vec in zip(documents, vecs[len(queries):]):
            current = _cosine(vecs[0], vec)
            background = 0.65 * _cosine(vecs[1], vec) if context else 0.0
            scores[key] = round(max(0.0, current, background), 4)
        return scores

    def score_events(self, query: str, events: list[dict]) -> dict[int, float]:
        """Return `{event_id: cosine_score}` for readable events; returns `{}` on fallback."""
        if not query or not events:
            return {}
        texts = [query[:600]] + [str(ev.get('text') or ev.get('summary') or '')[:1000] for ev in events]
        vecs = self._embed_many(texts)
        if not vecs or len(vecs) != len(texts):
            return {}
        q_vec = vecs[0]
        out: dict[int, float] = {}
        for ev, ev_vec in zip(events, vecs[1:]):
            eid = ev.get('id')
            if eid is not None:
                out[int(eid)] = max(0.0, round(_cosine(q_vec, ev_vec), 4))
        return out
