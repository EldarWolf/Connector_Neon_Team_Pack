"""Unified Storylines & Plot/Scene/Support Nodes graph model for Connector Neon.

Improvements over Connector_Evo:
- Nodes link to storylines strictly by `line_id` (never fragile title-string `lane`).
- Unified node kinds: `plot` | `scene` | `support` (replaces 5 overlapping scenario kinds + separate supports).
- Automatic lossless importer from migrated Evo `world_state.scenarios` / `storylines` / `supports`.
- Full DFS cycle detection, outcome-reference checks, and `relative_to` validation on a candidate copy.
"""
from copy import deepcopy
import re
import uuid

from ..memory.model import utc_now
from ..world.calendar import add_days, date_ordinal

NODE_KINDS = frozenset({'plot', 'scene', 'support'})
NODE_STATUSES = frozenset({'prepared', 'active', 'paused', 'completed', 'cancelled'})
LINE_STATUSES = frozenset({'active', 'paused', 'done'})
_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_:-]{1,63}$')


class GraphValidationError(ValueError):
    """Raised when a storyline/node mutation violates graph invariants."""


def _fold(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip().lower().replace('ё', 'е'))


def _parse_beats(raw_beats) -> list[dict]:
    if isinstance(raw_beats, list):
        out = []
        for idx, item in enumerate(raw_beats):
            if isinstance(item, dict) and str(item.get('text') or '').strip():
                out.append({
                    'id': str(item.get('id') or f'b{idx + 1}'),
                    'text': str(item['text']).strip(),
                    'completion': str(item.get('completion') or '').strip(),
                    'focus': [str(a) for a in item['focus'] if a] if isinstance(item.get('focus'), list) else [],
                    'pinned': bool(item.get('pinned', False)),
                    'status': str(item.get('status') or 'next'),
                })
            elif isinstance(item, str) and item.strip():
                out.append({'id': f'b{idx + 1}', 'text': item.strip(), 'pinned': False, 'status': 'next'})
        return out
    if isinstance(raw_beats, str) and raw_beats.strip():
        lines = [ln.strip().lstrip('-•*0123456789.) ') for ln in raw_beats.splitlines() if ln.strip()]
        return [{'id': f'b{i + 1}', 'text': ln, 'pinned': False, 'status': 'next'} for i, ln in enumerate(lines) if ln]
    return []


def normalize_line(line_id: str, raw: dict) -> dict:
    d = deepcopy(raw) if isinstance(raw, dict) else {}
    lid = str(d.get('id') or line_id or f'line_{uuid.uuid4().hex[:8]}').strip()
    status = str(d.get('status') or 'active').strip().lower()
    if status not in LINE_STATUSES:
        status = 'active'
    return {
        'id': lid,
        'title': str(d.get('title') or lid).strip()[:100],
        'brief': str(d.get('brief') or '').strip(),
        'direction': str(d.get('direction') or '').strip(),
        'people': [str(x).strip() for x in (d.get('people') or []) if str(x).strip()],
        'status': status,
        'chronicle': list(d.get('chronicle') or [])[-30:],
        'source': str(d.get('source') or 'author'),
        'updated_at': str(d.get('updated_at') or utc_now()),
    }


def normalize_node(node_id: str, raw: dict) -> dict:
    d = deepcopy(raw) if isinstance(raw, dict) else {}
    nid = str(d.get('id') or node_id or f'node_{uuid.uuid4().hex[:8]}').strip()
    kind_raw = str(d.get('kind') or 'scene').strip().lower()
    if kind_raw in ('adapted_support', 'original_support', 'support'):
        kind = 'support'
    elif kind_raw in ('plot', 'quest'):
        kind = 'plot'
    else:
        kind = 'scene'

    status = str(d.get('status') or 'prepared').strip().lower()
    if status not in NODE_STATUSES:
        status = 'prepared'

    outcomes = []
    for o in (d.get('outcomes') or []):
        if isinstance(o, dict) and o.get('id'):
            outcomes.append({'id': str(o['id']).strip(), 'label': str(o.get('label') or o['id']).strip()})

    requires = []
    for req in (d.get('requires') or []):
        if isinstance(req, dict) and req.get('id'):
            requires.append({'id': str(req['id']).strip(), 'outcome': str(req.get('outcome') or '').strip()})
        elif isinstance(req, str) and req.strip():
            requires.append({'id': req.strip(), 'outcome': ''})

    rel = d.get('relative_to')
    relative_to = None
    if isinstance(rel, dict) and rel.get('id'):
        relative_to = {'id': str(rel['id']).strip(), 'days': max(0, int(rel.get('days', 0) or 0))}

    return {
        'id': nid,
        'line_id': str(d.get('line_id') or '').strip(),
        'kind': kind,
        'title': str(d.get('title') or nid).strip()[:120],
        'rank': str(d.get('rank') or '').strip()[:12],
        'premise': str(d.get('premise') or '').strip(),
        'beats': _parse_beats(d.get('beats')),
        'boundaries': str(d.get('boundaries') or '').strip(),
        'participants': [str(x).strip() for x in (d.get('participants') or []) if str(x).strip()],
        'status': status,
        'armed': d.get('armed') is True,
        'activation_id': str(d.get('activation_id') or ''),
        'snoozed_until_day': str(d.get('snoozed_until_day') or '')[:10],
        'place_hints': [s.strip() for s in d.get('place_hints', []) if isinstance(s, str) and s.strip()]
                       if isinstance(d.get('place_hints'), list) else [],
        'location_hint': str(d.get('location_hint') or '').strip(),
        'outcomes': outcomes,
        'outcome': str(d.get('outcome') or '').strip(),
        'completed_at': str(d.get('completed_at') or '').strip(),
        'requires': requires,
        'require_mode': 'any' if str(d.get('require_mode') or 'all').lower() == 'any' else 'all',
        'relative_to': relative_to,
        'starts_at': str(d.get('starts_at') or '').strip(),
        'ends_at': str(d.get('ends_at') or '').strip(),
        'progress': str(d.get('progress') or '').strip(),
        'cooldown_days': max(0, int(d.get('cooldown_days', 0) or 0)),
        'updated_at': str(d.get('updated_at') or utc_now()),
    }


def ensure_story_graph(state: dict) -> dict:
    """Return `state['world_state']['story_graph']`, lazily importing Evo scenarios/storylines/supports once."""
    ws = state.setdefault('world_state', {})
    graph = ws.get('story_graph')
    if isinstance(graph, dict) and isinstance(graph.get('lines'), dict) and isinstance(graph.get('nodes'), dict):
        return graph

    lines: dict[str, dict] = {}
    nodes: dict[str, dict] = {}
    title_to_line_id: dict[str, str] = {}

    # 1. Import Evo storylines
    for lid, raw_line in (ws.get('storylines') or {}).items():
        if isinstance(raw_line, dict):
            norm = normalize_line(lid, raw_line)
            lines[norm['id']] = norm
            title_to_line_id[_fold(norm['title'])] = norm['id']

    # 2. Import Evo scenarios, mapping string `lane` -> stable `line_id`
    for sid, raw_sc in (ws.get('scenarios') or {}).items():
        if not isinstance(raw_sc, dict):
            continue
        lane_title = str(raw_sc.get('lane') or '').strip()
        line_id = ''
        if lane_title:
            folded = _fold(lane_title)
            if folded not in title_to_line_id:
                new_lid = f'line_{uuid.uuid5(uuid.NAMESPACE_DNS, folded).hex[:8]}'
                lines[new_lid] = normalize_line(new_lid, {'id': new_lid, 'title': lane_title, 'source': 'evo_import'})
                title_to_line_id[folded] = new_lid
            line_id = title_to_line_id[folded]
        norm_node = normalize_node(sid, {**raw_sc, 'line_id': line_id})
        nodes[norm_node['id']] = norm_node

    # 3. Import Evo supports (C -> B -> A -> S ladders) as chained `support` nodes
    raw_supports = ws.get('supports') or {}
    if isinstance(raw_supports, dict):
        for sup_id, sup in raw_supports.items():
            if not isinstance(sup, dict):
                continue
            who = str(sup.get('who') or '').strip()
            sup_line_id = f'line_sup_{sup_id}'
            lines[sup_line_id] = normalize_line(sup_line_id, {
                'id': sup_line_id,
                'title': f"Support: {sup.get('title') or who or sup_id}",
                'brief': str(sup.get('theme') or ''),
                'people': [who] if who else [],
                'status': str(sup.get('status') or 'active'),
                'source': 'evo_support',
            })
            prev_nid = None
            days = int(sup.get('days', 2) or 2)
            for idx, r in enumerate(sup.get('ranks') or []):
                if not isinstance(r, dict):
                    continue
                label = str(r.get('label') or f'R{idx + 1}').strip()
                nid = f'sup_{sup_id}_{label.lower()}'
                done_on = str(r.get('done_on') or '').strip()
                reqs = [{'id': prev_nid, 'outcome': ''}] if prev_nid else []
                rel = {'id': prev_nid, 'days': days} if prev_nid else None
                nodes[nid] = normalize_node(nid, {
                    'id': nid,
                    'line_id': sup_line_id,
                    'kind': 'support',
                    'rank': label,
                    'title': str(r.get('title') or f'{who} ({label})'),
                    'premise': str(r.get('premise') or ''),
                    'beats': [str(r.get('shift') or '')] if r.get('shift') else [],
                    'participants': [who] if who else [],
                    'status': 'completed' if done_on else 'prepared',
                    'completed_at': done_on,
                    'requires': reqs,
                    'relative_to': rel,
                    'cooldown_days': days,
                    'progress': str(r.get('note') or ''),
                })
                prev_nid = nid

    graph = {'lines': lines, 'nodes': nodes}
    ws['story_graph'] = graph
    return graph


def migrate_support_hooks_to_story_graph(state: dict) -> dict:
    """Move legacy Evo `support:*` entries out of `state['hooks']` into `story_graph` and normalize remaining hooks."""
    from ..memory.hooks import normalize_hook

    graph = ensure_story_graph(state)
    lines = graph['lines']
    nodes = graph['nodes']
    hooks = state.setdefault('hooks', {})

    moved_supports = 0
    added_nodes = 0
    normalized_hooks = 0

    for key in list(hooks.keys()):
        raw = hooks.get(key)
        if not isinstance(raw, dict):
            continue
        is_support = key.startswith('support:') or (raw.get('kind') == 'support' and isinstance(raw.get('ranks'), list))
        if is_support:
            sup_id = str(raw.get('id') or key.split(':', 1)[-1]).strip()
            sup_line_id = f'line_sup_{sup_id}'
            who = str(raw.get('who') or raw.get('actor_id') or '').strip()
            if sup_line_id not in lines:
                lines[sup_line_id] = normalize_line(sup_line_id, {
                    'id': sup_line_id,
                    'title': f"Support: {raw.get('title') or who or sup_id}",
                    'brief': str(raw.get('theme') or ''),
                    'people': [who] if who else [],
                    'status': str(raw.get('status') or 'active'),
                    'source': 'evo_support',
                })
            prev_nid = None
            days = int(raw.get('days', 2) or 2)
            for idx, r in enumerate(raw.get('ranks') or []):
                if not isinstance(r, dict):
                    continue
                label = str(r.get('label') or f'R{idx + 1}').strip()
                nid = f'sup_{sup_id}_{label.lower()}'
                done_on = str(r.get('done_on') or '').strip()
                reqs = [{'id': prev_nid, 'outcome': ''}] if prev_nid else []
                rel = {'id': prev_nid, 'days': days} if prev_nid else None
                if nid not in nodes:
                    nodes[nid] = normalize_node(nid, {
                        'id': nid,
                        'line_id': sup_line_id,
                        'kind': 'support',
                        'rank': label,
                        'title': str(r.get('title') or f'{who} ({label})'),
                        'premise': str(r.get('premise') or ''),
                        'beats': [str(r.get('shift') or '')] if r.get('shift') else [],
                        'participants': [who] if who else [],
                        'status': 'completed' if done_on else 'prepared',
                        'completed_at': done_on,
                        'requires': reqs,
                        'relative_to': rel,
                        'cooldown_days': days,
                        'progress': str(r.get('note') or ''),
                    })
                    added_nodes += 1
                prev_nid = nid
            hooks.pop(key, None)
            moved_supports += 1
        else:
            hooks[key] = normalize_hook(key, raw)
            normalized_hooks += 1

    return {'moved_supports': moved_supports, 'added_nodes': added_nodes, 'normalized_hooks': normalized_hooks}


def validate_graph(nodes: dict[str, dict], lines: dict[str, dict]) -> None:
    """Validate whole graph: no cycles (DFS), valid parents/outcomes, valid relative_to."""
    for nid, node in nodes.items():
        if not _ID_RE.match(nid):
            raise GraphValidationError(f'Invalid node id {nid!r}.')
        if node.get('line_id') and node['line_id'] not in lines:
            raise GraphValidationError(f'Node {nid!r} references missing line_id {node["line_id"]!r}.')

        req_ids = set()
        for req in node.get('requires') or []:
            pid = req['id']
            if pid == nid:
                raise GraphValidationError(f'Node {nid!r} cannot require itself.')
            if pid not in nodes:
                raise GraphValidationError(f'Node {nid!r} requires missing node {pid!r}.')
            req_ids.add(pid)
            if req.get('outcome'):
                p_outcomes = {o['id'] for o in (nodes[pid].get('outcomes') or [])}
                if p_outcomes and req['outcome'] not in p_outcomes:
                    raise GraphValidationError(f'Node {nid!r} requires unknown outcome {req["outcome"]!r} on {pid!r}.')

        rel = node.get('relative_to')
        if isinstance(rel, dict) and rel.get('id'):
            if rel['id'] not in req_ids:
                raise GraphValidationError(f'Node {nid!r} relative_to {rel["id"]!r} must be listed in requires.')

        if node.get('status') == 'completed' and node.get('outcomes'):
            valid_o = {o['id'] for o in node['outcomes']}
            if node.get('outcome') and node['outcome'] not in valid_o:
                raise GraphValidationError(f'Node {nid!r} has invalid chosen outcome {node["outcome"]!r}.')

    # DFS cycle detection
    color: dict[str, int] = {}  # 0=white, 1=gray, 2=black

    def dfs(u: str) -> None:
        color[u] = 1
        for req in nodes[u].get('requires') or []:
            v = req['id']
            st = color.get(v, 0)
            if st == 1:
                raise GraphValidationError(f'Cycle detected in story graph involving {u!r} -> {v!r}.')
            if st == 0:
                dfs(v)
        color[u] = 2

    for nid in nodes:
        if color.get(nid, 0) == 0:
            dfs(nid)


def line_completions(nodes):
    by_line = {}
    for n in nodes.values():
        if n.get('status') == 'completed' and n.get('line_id'):
            by_line.setdefault(n['line_id'], []).append(str(n.get('completed_at') or '')[:10])
    return by_line


def is_node_ready(node: dict, nodes: dict[str, dict], *, current_day: str = '', leap_years=False,
                  completions=None) -> tuple[bool, str]:
    """Check whether a node's dependencies, outcomes, and date windows are satisfied."""
    if node.get('status') not in ('prepared', 'paused', 'active'):
        return False, f"status:{node.get('status')}"

    reqs = node.get('requires') or []
    if reqs:
        results = []
        for req in reqs:
            if isinstance(req, str):
                req = {'id': req}
            parent = nodes.get(req['id'])
            if not parent or parent.get('status') != 'completed':
                results.append(False)
                continue
            if req.get('outcome') and parent.get('outcome') != req['outcome']:
                results.append(False)
                continue
            results.append(True)
        if node.get('require_mode') == 'any':
            if not any(results):
                return False, 'waiting_any_dependency'
        else:
            if not all(results):
                return False, 'waiting_dependencies'

    day = str(current_day or '')[:10]
    rel = node.get('relative_to')
    waits = []
    if isinstance(rel, dict) and rel.get('id'):
        parent = nodes.get(rel['id'])
        if not parent or parent.get('status') != 'completed':
            return False, 'waiting_dependencies'
        if rel.get('days'):
            waits.append((str(parent.get('completed_at') or '')[:10], int(rel['days'])))
    if node.get('cooldown_days') and node.get('line_id'):
        by_line = completions if completions is not None else line_completions(nodes)
        dates = by_line.get(node['line_id'], [])
        if dates:
            waits.append((max(dates) if all(dates) else '', int(node['cooldown_days'])))
    start = str(node.get('starts_at') or '')[:10]
    end = str(node.get('ends_at') or '')[:10]
    if (start or end or waits) and date_ordinal(day, leap_years=leap_years) is None:
        return False, 'unknown_game_date'
    unlocks = []
    for done, delay in waits:
        until = add_days(done, delay, leap_years=leap_years)
        if not until or done > day:
            return False, 'check_completed_at'
        unlocks.append(until)
    if unlocks and day < max(unlocks):
        return False, f'cooldown_until:{max(unlocks)}'
    if start and (date_ordinal(start, leap_years=leap_years) is None or day < start):
        return False, f'starts_at:{start}'
    if end and (date_ordinal(end, leap_years=leap_years) is None or day > end):
        return False, f'expired:{end}'
    return True, 'ready'


def upsert_line(state: dict, raw_line: dict) -> dict:
    graph = ensure_story_graph(state)
    lid = str(raw_line.get('id') or f'line_{uuid.uuid4().hex[:8]}').strip()
    merged = {**(graph['lines'].get(lid) or {}), **raw_line, 'id': lid}
    norm = normalize_line(lid, merged)
    graph['lines'][lid] = norm
    return norm


def upsert_node(state: dict, raw_node: dict) -> dict:
    """Create or edit a node's content (never alters status/outcome/completed_at on existing nodes)."""
    graph = ensure_story_graph(state)
    nid = str(raw_node.get('id') or f'node_{uuid.uuid4().hex[:8]}').strip()
    existing = graph['nodes'].get(nid)
    merged = {**(existing or {}), **raw_node, 'id': nid}
    if existing is not None:
        # Preserve lifecycle fields during content edit
        merged['snoozed_until_day'] = existing.get('snoozed_until_day', '')
        merged['activation_id'] = existing.get('activation_id', '')
        merged['status'] = existing['status']
        merged['outcome'] = existing.get('outcome', '')
        merged['completed_at'] = existing.get('completed_at', '')
    norm = normalize_node(nid, merged)

    candidate_nodes = dict(graph['nodes'])
    candidate_nodes[nid] = norm
    validate_graph(candidate_nodes, graph['lines'])
    graph['nodes'][nid] = norm
    return norm


def apply_node_status(
    state: dict,
    node_id: str,
    status: str,
    *,
    outcome: str = '',
    completed_at: str = '',
    progress: str | None = None,
) -> dict:
    graph = ensure_story_graph(state)
    if node_id not in graph['nodes']:
        raise GraphValidationError(f'Unknown node {node_id!r}.')
    st = status.strip().lower()
    if st not in NODE_STATUSES:
        raise GraphValidationError(f'Invalid status {status!r}.')

    candidate = deepcopy(graph['nodes'])
    node = candidate[node_id]
    if st == 'active':
        if node.get('status') != 'active':
            node['activation_id'] = uuid.uuid4().hex
        # Only one active node at a time: pause any previously active node
        for other_id, other in candidate.items():
            if other_id != node_id and other.get('status') == 'active':
                other['status'] = 'paused'
    node['status'] = st
    if st == 'completed':
        if node.get('outcomes') and not outcome:
            raise GraphValidationError(f'Node {node_id!r} defines outcomes; specify one when completing.')
        node['outcome'] = outcome
        day = str(completed_at or state.get('scene', {}).get('clock') or '')[:10]
        if day and add_days(day, 0, leap_years=True) != day:
            raise GraphValidationError('Проверь игровую дату завершения узла.')
        node['completed_at'] = day
    elif st in ('prepared', 'active', 'paused'):
        node['outcome'] = ''
        node['completed_at'] = ''
    if progress is not None:
        node['progress'] = progress
    if st != 'prepared':
        node['armed'] = False
        node.pop('snoozed_until_day', None)
    node['updated_at'] = utc_now()

    validate_graph(candidate, graph['lines'])
    graph['nodes'] = candidate
    return node


def activate_node(state: dict, node_id: str) -> dict:
    return apply_node_status(state, node_id, 'active')


def _strip_node_refs(nodes: dict[str, dict], removed_ids: set[str]) -> None:
    if not removed_ids:
        return
    for n in nodes.values():
        reqs = n.get('requires') or []
        if reqs:
            cleaned = [r for r in reqs if not (isinstance(r, dict) and r.get('id') in removed_ids)]
            if len(cleaned) != len(reqs):
                n['requires'] = cleaned
                n['updated_at'] = utc_now()
        rel = n.get('relative_to')
        if isinstance(rel, dict) and rel.get('id') in removed_ids:
            n['relative_to'] = None
            n['updated_at'] = utc_now()


def delete_node(state: dict, node_id: str) -> bool:
    """Remove a node and clean dangling requires/relative_to references from other nodes."""
    graph = ensure_story_graph(state)
    nid = str(node_id or '').strip()
    if nid not in graph['nodes']:
        return False
    graph['nodes'].pop(nid, None)
    _strip_node_refs(graph['nodes'], {nid})
    return True


def delete_line(state: dict, line_id: str) -> int:
    """Remove a storyline and all its nodes, cleaning dangling references from remaining nodes.

    Returns the number of removed nodes.
    """
    graph = ensure_story_graph(state)
    lid = str(line_id or '').strip()
    graph['lines'].pop(lid, None)
    removed_ids = {nid for nid, n in graph['nodes'].items() if n.get('line_id') == lid}
    for nid in removed_ids:
        graph['nodes'].pop(nid, None)
    _strip_node_refs(graph['nodes'], removed_ids)
    return len(removed_ids)
