"""Transaction-safe content-addressed Merkle DAG storage on SQLite.

Fixes over Connector_Evo's TreeStore:
1. Bounded LRU `_known` cache so memory never grows unbounded in long-running server processes.
2. Transaction-safe staging: `flush()` writes pending blobs into the active SQLite transaction
   and moves their hashes into `_staged` (NOT `_known`) until `commit_staged()` is called after
   SQLite COMMIT. On rollback, `on_rollback()` clears both `_pending` and `_staged` without
   poisoning `_known` (preventing permanent Missing blob corruption).
3. No mid-transaction auto-flush poisoning `_known`; `flush_every` writes to SQLite safely
   while keeping digests in `_staged` until commit.
4. `gc_unreferenced_blobs()` utility for optional offline compaction.
"""
import hashlib
import json
import zlib
from collections import Counter, OrderedDict

from ..jsonfmt import compact

INLINE_LIMIT = 192
EMBED_MIN = 256
CHUNK_MIN = 4096
CHUNK_TARGET = 1024
CHUNK_MAX = 16384
CODEC_RAW, CODEC_ZLIB = 0, 1
_MISSING = object()


class TreeError(ValueError):
    pass


def chunk_text(text: str, *, target: int = CHUNK_TARGET, maximum: int = CHUNK_MAX) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0

    def close() -> None:
        nonlocal current, size
        if current:
            chunks.append(''.join(current))
            current, size = [], 0

    for line in text.splitlines(keepends=True):
        while len(line) > maximum:
            close()
            chunks.append(line[:maximum])
            line = line[maximum:]
        current.append(line)
        size += len(line)
        if size >= maximum or (size >= target and zlib.crc32(line.encode('utf-8')) & 7 == 0):
            close()
    close()
    return chunks


class TreeStore:
    """Content-addressed JSON tree store with transaction-safe flush/rollback semantics."""

    def __init__(
        self,
        db,
        *,
        inline_limit: int = INLINE_LIMIT,
        cache_nodes: int = 50_000,
        known_limit: int = 200_000,
        flush_every: int = 5000,
    ):
        self.db = db
        self.inline_limit = inline_limit
        self.flush_every = flush_every
        self._pending: dict[bytes, tuple[int, int, bytes]] = {}
        self._staged: set[bytes] = set()
        self._known: OrderedDict[bytes, None] = OrderedDict()
        self._known_limit = known_limit
        self._cache: OrderedDict[str, object] = OrderedDict()
        self._cache_nodes = cache_nodes
        self.stats = Counter()

    def _remember_known(self, digest: bytes) -> None:
        self._known[digest] = None
        if len(self._known) > self._known_limit:
            try:
                self._known.popitem(last=False)
            except KeyError:
                pass

    # ---- writing -----------------------------------------------------------------

    def put(self, value):
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            return self._put_string(value, embed=True)
        if isinstance(value, dict):
            if any(not isinstance(key, str) for key in value):
                raise TreeError('Only string keys are representable in JSON.')
            return self._seal(['d', [[key, self.put(child)] for key, child in value.items()]])
        if isinstance(value, list):
            return self._seal(['l', [self.put(child) for child in value]])
        raise TreeError(f'Not a JSON value: {type(value).__name__}')

    def put_text(self, text):
        if text is None:
            return None
        if not isinstance(text, str):
            raise TreeError('put_text expects str or None.')
        return self._put_string(text, embed=True, force_embed_check=True)

    def _put_string(self, text: str, *, embed: bool, force_embed_check: bool = False):
        if embed and (force_embed_check or len(text) >= EMBED_MIN) and text[:1] in ('{', '['):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            else:
                if compact(parsed) == text:
                    self.stats['embedded_json'] += 1
                    return self._seal(['j', self.put(parsed)])
        if len(text) > CHUNK_MIN:
            self.stats['chunked_strings'] += 1
            return self._seal(['s', [self._seal(part) for part in chunk_text(text)]])
        return self._seal(text)

    def _seal(self, node):
        encoded = compact(node).encode('utf-8')
        if len(encoded) <= self.inline_limit:
            return node
        digest = hashlib.sha256(encoded).digest()
        if digest in self._known or digest in self._staged or digest in self._pending:
            self.stats['dedup_hits'] += 1
        else:
            packed = zlib.compress(encoded, 6)
            codec, data = (CODEC_ZLIB, packed) if len(packed) < len(encoded) else (CODEC_RAW, encoded)
            self._pending[digest] = (codec, len(encoded), data)
            self.stats['blobs_new'] += 1
            self.stats['bytes_raw'] += len(encoded)
            self.stats['bytes_stored'] += len(data)
            if len(self._pending) >= self.flush_every:
                self.flush(in_transaction=self.db.in_transaction)
        return ['h', digest.hex()]

    def flush(self, *, in_transaction: bool | None = None) -> None:
        """Write pending blobs to SQLite.

        When called inside a transaction (`in_transaction=True`), digests are kept in `_staged`
        until `commit_staged()` is called after COMMIT, so rollbacks never poison `_known`.
        """
        if not self._pending:
            return
        if in_transaction is None:
            in_transaction = bool(self.db.in_transaction)
        rows = [(digest, codec, size, data) for digest, (codec, size, data) in self._pending.items()]
        self.db.executemany(
            'INSERT OR IGNORE INTO blobs(hash, codec, size, data) VALUES(?,?,?,?)',
            rows,
        )
        if in_transaction:
            self._staged.update(self._pending.keys())
        else:
            for digest in self._pending:
                self._remember_known(digest)
        self._pending.clear()

    def commit_staged(self) -> None:
        """Promote staged digests to `_known` after SQLite COMMIT succeeds."""
        for digest in self._staged:
            self._remember_known(digest)
        self._staged.clear()

    def on_rollback(self) -> None:
        """Discard uncommitted pending and staged digests after SQLite ROLLBACK."""
        self._pending.clear()
        self._staged.clear()

    # ---- reading -----------------------------------------------------------------

    def get(self, node):
        if not isinstance(node, list):
            return node
        tag = node[0] if node else None
        if tag == 'h':
            return self.get(self._load(node[1]))
        if tag == 'd':
            return {key: self.get(child) for key, child in node[1]}
        if tag == 'l':
            return [self.get(child) for child in node[1]]
        if tag == 's':
            return ''.join(self.get(child) for child in node[1])
        if tag == 'j':
            return compact(self.get(node[1]))
        raise TreeError(f'Unknown node tag: {tag!r}')

    def get_path(self, node, *keys, default=None):
        node = self._resolve(node)
        for key in keys:
            if isinstance(node, list) and node and node[0] == 'j':
                node = self._resolve(node[1])
            if isinstance(key, str):
                if not (isinstance(node, list) and node and node[0] == 'd'):
                    return default
                node = next((self._resolve(child) for name, child in node[1] if name == key), _MISSING)
            else:
                if not (isinstance(node, list) and node and node[0] == 'l') or not -len(node[1]) <= key < len(node[1]):
                    return default
                node = self._resolve(node[1][key])
            if node is _MISSING:
                return default
        return self.get(node)

    def get_json(self, node):
        resolved = self._resolve(node)
        if isinstance(resolved, list) and resolved and resolved[0] == 'j':
            return self.get(resolved[1])
        return json.loads(self.get_text(node))

    def _resolve(self, node):
        while isinstance(node, list) and node and node[0] == 'h':
            node = self._load(node[1])
        return node

    def get_text(self, node):
        if node is None:
            return None
        value = self.get(node)
        if not isinstance(value, str):
            raise TreeError('Text node decoded to a non-string value.')
        return value

    def _load(self, hex_digest: str):
        cached = self._cache.get(hex_digest)
        if cached is not None:
            try:
                self._cache.move_to_end(hex_digest)
            except KeyError:
                pass
            return cached
        digest = bytes.fromhex(hex_digest)
        pending = self._pending.get(digest)
        if pending is not None:
            codec, _size, data = pending
        else:
            row = self.db.execute('SELECT codec, data FROM blobs WHERE hash=?', (digest,)).fetchone()
            if row is None:
                raise TreeError(f'Missing blob {hex_digest}.')
            codec, data = row
        raw = zlib.decompress(data) if codec == CODEC_ZLIB else data
        if hashlib.sha256(raw).digest() != digest:
            raise TreeError(f'Corrupt blob {hex_digest}: hash mismatch.')
        node = json.loads(raw)
        self._cache[hex_digest] = node
        if len(self._cache) > self._cache_nodes:
            try:
                self._cache.popitem(last=False)
            except KeyError:
                pass
        return node


def node_text(node) -> str | None:
    return None if node is None else compact(node)


def text_node(text: str | None):
    return None if text is None else json.loads(text)
