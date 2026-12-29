"""Compare immutable call snapshots. Do not reconstruct old retrieval from today's campaign."""
from difflib import unified_diff

from ..store import text_node


def _lines(a, b, limit=14000):
    if a == b:
        return ''
    chunks = []
    remaining = limit
    for line in unified_diff(a.splitlines(), b.splitlines(), fromfile='A', tofile='B', n=2, lineterm=''):
        if len(line) + 1 > remaining:
            return ''.join(chunks) + line[:remaining] + '\n… [сравнение сокращено]'
        chunks.append(line + '\n')
        remaining -= len(line) + 1
    return ''.join(chunks)


def _delta(a, b):
    return {'added': [v for k, v in b.items() if k not in a],
            'removed': [v for k, v in a.items() if k not in b],
            'kept_count': len(a.keys() & b.keys())}


def _episodes(tr):
    xray = tr['episode_xray']
    rows = {r['id']: {'id': r['id'], 'snippet': r['snippet']} for r in xray['selected']}
    return {k: rows.get(k, {'id': k, 'snippet': ''}) for k in xray.get('selected_ids', rows)}


def _roster(tr):
    return {aid: role for role in ('focused', 'background') for aid in tr.get('spotlight_' + role, [])}


def compare_traces(a, b):
    before, after = a['sent_to_writer'], b['sent_to_writer']
    stable_a = a.get('address_block', '') + before['stable_block']
    stable_b = b.get('address_block', '') + after['stable_block']
    ra, rb = _roster(a), _roster(b)
    roster = _delta({k: k for k in ra}, {k: k for k in rb})
    roster['shifted'] = [{'id': k, 'from': ra[k], 'to': role} for k, role in rb.items() if k in ra and ra[k] != role]
    result = {
        'stable_changed': stable_a != stable_b,
        'stable_diff': _lines(stable_a, stable_b),
        'turn_block_diff': _lines(before['turn_block'], after['turn_block']),
        'roster_diff': roster if all('spotlight_focused' in tr for tr in (a, b)) else None,
        'episodes_diff': None, 'section_deltas': None, 'lore_diff': None, 'hooks_diff': None,
        'keepsakes_diff': None, 'rumors_diff': None, 'quests_diff': None,
    }
    if 'section_chars' in a and 'section_chars' in b:
        sa, sb = a['section_chars'], b['section_chars']
        result['section_deltas'] = {k: sb.get(k, 0) - sa.get(k, 0) for k in sorted(sa.keys() | sb.keys())}
        result['section_deltas']['stable'] = len(after['stable_block']) - len(before['stable_block'])
        if a.get('address_block') or b.get('address_block'):
            result['section_deltas']['addresses'] = len(b.get('address_block', '')) - len(a.get('address_block', ''))
    if 'episode_xray' in a and 'episode_xray' in b:
        result['episodes_diff'] = _delta(_episodes(a), _episodes(b))
    if 'lore_selected' in a and 'lore_selected' in b:
        left, right = [{v['id']: v for v in tr['lore_selected']} for tr in (a, b)]
        lore = _delta(left, right)
        lore['changed'] = [v for k, v in right.items() if k in left
                           and any(left[k].get(f) != v.get(f) for f in ('secret_included', 'secret_mode', 'known_by'))]
        result['lore_diff'] = lore
    if 'eligible_hooks' in a and 'eligible_hooks' in b:
        result['hooks_diff'] = _delta(*({k: k for k in tr['eligible_hooks']} for tr in (a, b)))
    if 'keepsakes_selected' in a and 'keepsakes_selected' in b:
        left, right = [{v['id']: v for v in tr['keepsakes_selected']} for tr in (a, b)]
        result['keepsakes_diff'] = _delta(left, right)
        result['keepsakes_diff']['changed'] = [v for k, v in right.items() if k in left and left[k] != v]
    if 'rumors' in a and 'rumors' in b:
        left, right = [
            {
                str(v['id']): {
                    'id': str(v['id']),
                    'title': str(v.get('title') or v['id']),
                    'stage': str(v.get('stage') or ''),
                    'reason': str(v.get('reason') or ''),
                    'surface_source': str(v.get('surface_source') or ''),
                }
                for v in ((tr.get('rumors') or {}).get('selected') or [])
                if isinstance(v, dict) and v.get('id')
            }
            for tr in (a, b)
        ]
        rumors = _delta(left, right)
        rumors['changed'] = [
            v for k, v in right.items()
            if k in left and any(left[k].get(f) != v.get(f) for f in ('stage', 'surface_source', 'title'))
        ]
        result['rumors_diff'] = rumors
    if 'quests' in a and 'quests' in b:
        left, right = [
            {
                str(v['id']): {
                    'id': str(v['id']),
                    'title': str(v.get('title') or v['id']),
                    'reason': str(v.get('reason') or ''),
                    'triggered_clues_count': int(v.get('triggered_clues_count') or 0),
                }
                for v in ((tr.get('quests') or {}).get('selected') or [])
                if isinstance(v, dict) and v.get('id')
            }
            for tr in (a, b)
        ]
        quests = _delta(left, right)
        quests['changed'] = [
            v for k, v in right.items()
            if k in left and any(left[k].get(f) != v.get(f) for f in ('reason', 'triggered_clues_count', 'title'))
        ]
        result['quests_diff'] = quests
    return result


def trace_diff(pipeline, a: str, b: str):
    def load(key):
        row = pipeline.db.execute(
            'SELECT c.seq, t.trace_node, l.parent_call_id, l.parent_state, l.gap FROM calls c '
            'JOIN call_context_traces t ON t.call_id=c.id LEFT JOIN turn_log l ON l.call_id=c.id '
            'WHERE c.id=?', (key,),
        ).fetchone()
        if not row:
            return None
        trace = pipeline.tree.get(text_node(row[1])) if row[1] else {}
        sent = trace.get('sent_to_writer') if isinstance(trace, dict) else None
        if not isinstance(sent, dict) or not all(isinstance(sent.get(k), str) for k in ('stable_block', 'turn_block')):
            return None
        return {'id': key, 'seq': row[0], 'parent_call_id': row[2],
                'parent_state': row[3], 'gap': row[4] or 0}, trace

    if not b:
        return 400, {'error': 'Выбери ход для сравнения.'}
    with pipeline.db_lock:
        current = load(b)
        if not current:
            return 404, {'error': 'Для этого хода не сохранился промпт Ведущего.'}
        meta, right = current
        parent = meta['parent_call_id']
        if not a and not parent:
            return 409, {'error': 'Родитель в истории не определён. Выбери ход для сравнения вручную.'}
        previous = load(a or parent)
        if not previous:
            return 404, {'error': 'Нет сохранённого промпта для сравнения. Выбери другой ход.'}
        old_meta, left = previous
    return 200, {'a': old_meta, 'b': meta, 'is_parent': old_meta['id'] == parent, **compare_traces(left, right)}
