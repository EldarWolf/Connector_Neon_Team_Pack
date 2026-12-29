"""Canonical Location Catalog & AIR location helper interception.

Prevents AI Roguelite from inventing duplicate room names by overlaying the campaign's
canonical location tree on AIR's location helper requests and normalizing `Hierarchy:` replies.
"""
from copy import deepcopy
import json
import re
import unicodedata

_LOCATION_HELPER_RE = re.compile(r'Original location:\s*([^\r\n]+)\nPassage:', re.M)
_HIERARCHY_RE = re.compile(r'(?m)^(Hierarchy:\s*)([^\r\n]+)$')
_AIR_TAG_RE = re.compile(r'\((?:MOVED|CENTER|TOP|BOTTOM|LEFT|RIGHT)\b', re.I)


def _norm(text: str) -> str:
    clean = unicodedata.normalize('NFKC', str(text or '')).casefold().replace('ё', 'е')
    return re.sub(r'\s+', ' ', clean).strip()


class LocationCatalog:
    def __init__(self, raw: dict | None):
        data = raw if isinstance(raw, dict) else {}
        self.id = str(data.get('id') or 'default')
        self.world = str(data.get('world') or '').strip()
        self.region = str(data.get('region') or '').strip()
        self.nodes: list[dict] = [dict(n) for n in (data.get('nodes') or []) if isinstance(n, dict) and n.get('id')]
        self.by_id: dict[str, dict] = {str(n['id']): n for n in self.nodes}
        self._paths: dict[str, list[str]] = {}
        self._compute_paths()

    def _compute_paths(self) -> None:
        for nid in self.by_id:
            parts: list[str] = []
            seen: set[str] = set()
            cur: str | None = nid
            while cur and cur in self.by_id and cur not in seen:
                seen.add(cur)
                node = self.by_id[cur]
                parts.append(str(node.get('name') or cur).strip())
                cur = str(node.get('parent_id') or '').strip() or None
            parts.reverse()
            if self.region and (not parts or _norm(parts[0]) != _norm(self.region)):
                parts.insert(0, self.region)
            self._paths[nid] = parts

    @property
    def existing(self) -> list[dict]:
        return [n for n in self.nodes if str(n.get('status') or 'existing') == 'existing']

    def path_string(self, node_id: str) -> str:
        return ' -> '.join(self._paths.get(node_id) or [])

    def tree_items(self) -> list[dict]:
        out = []
        for n in self.nodes:
            nid = str(n['id'])
            parts = self._paths.get(nid) or []
            out.append({
                'id': nid,
                'parent_id': n.get('parent_id'),
                'name': str(n.get('name') or nid),
                'aliases': list(n.get('aliases') or []),
                'status': str(n.get('status') or 'existing'),
                'path': self.path_string(nid),
                'depth': max(0, len(parts) - 1),
            })
        return out

    def resolve(self, query: str) -> tuple[str, dict | None]:
        """Resolve a path, node name, or alias strictly (never guesses on ambiguity)."""
        q = _norm(query)
        if not q:
            return 'not_found', None
        if self.world:
            w_prefix = _norm(self.world) + ' -> '
            if q.startswith(w_prefix):
                q = q[len(w_prefix):].strip()

        existing = self.existing
        # 1. Exact full path match
        path_hits = [n for n in existing if _norm(self.path_string(str(n['id']))) == q]
        if len(path_hits) == 1:
            return 'found', path_hits[0]
        if len(path_hits) > 1:
            return 'ambiguous', None

        # 2. Exact node name match
        name_hits = [n for n in existing if _norm(n.get('name', '')) == q]
        if len(name_hits) == 1:
            return 'found', name_hits[0]
        if len(name_hits) > 1:
            return 'ambiguous', None

        # 3. Exact alias match
        alias_hits = [
            n for n in existing
            if any(_norm(a) == q for a in (n.get('aliases') or []))
        ]
        if len(alias_hits) == 1:
            return 'found', alias_hits[0]
        if len(alias_hits) > 1:
            return 'ambiguous', None

        return 'not_found', None


def is_location_helper_request(body: dict) -> bool:
    messages = body.get('messages') if isinstance(body, dict) else None
    if not isinstance(messages, list):
        return False
    for m in reversed(messages):
        if isinstance(m, dict) and m.get('role') == 'user' and isinstance(m.get('content'), str):
            return bool(_LOCATION_HELPER_RE.search(m['content']))
    return False


def prepare_location_request(body: dict, catalog: LocationCatalog) -> dict:
    """Inject canonical location catalog into AIR's location helper prompt."""
    if not catalog.existing:
        return body
    out = deepcopy(body)
    messages = list(out.get('messages') or [])
    canonical_list = [
        {'path': catalog.path_string(str(n['id'])), 'aliases': list(n.get('aliases') or [])}
        for n in catalog.existing
    ]
    addon = (
        '\n\n[NEON-LOCATION-CATALOG:1]\n'
        'Используй точные канонические названия мест из каталога ниже, не создавай дубли комнат:\n'
        + json.dumps(canonical_list, ensure_ascii=False)
    )
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], dict) and messages[idx].get('role') == 'user':
            messages[idx] = {**messages[idx], 'content': str(messages[idx].get('content') or '') + addon}
            break
    out['messages'] = messages
    return out


def normalize_location_reply(reply_text: str, catalog: LocationCatalog) -> str:
    """Canonicalize `Hierarchy: ...` in AIR's location helper reply when an unambiguous match exists."""
    if not reply_text or not catalog.existing:
        return reply_text

    def _rewrite_path(raw_path: str) -> str:
        if _AIR_TAG_RE.search(raw_path):
            return raw_path
        has_world = bool(catalog.world and _norm(raw_path).startswith(_norm(catalog.world) + ' -> '))
        status, node = catalog.resolve(raw_path)
        if status != 'found' or node is None:
            leaf = raw_path.split(' -> ')[-1].strip()
            status, node = catalog.resolve(leaf)
        if status == 'found' and node is not None:
            canon = catalog.path_string(str(node['id']))
            return f'{catalog.world} -> {canon}' if has_world else canon
        return raw_path

    if _HIERARCHY_RE.search(reply_text):
        return _HIERARCHY_RE.sub(lambda m: m.group(1) + _rewrite_path(m.group(2).strip()), reply_text, count=1)
    # Single-line hierarchy reply
    if '\n' not in reply_text.strip() and ' -> ' in reply_text:
        return _rewrite_path(reply_text.strip())
    return reply_text
