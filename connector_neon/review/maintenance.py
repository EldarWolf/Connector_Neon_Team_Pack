"""Memory Maintenance Jobs: Arc Compression (with strict known_by intersection) & Dossier Condensation."""
import json
import uuid

from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import node_text, text_node, transaction


def _event_date(ev: dict) -> str:
    """Resolve canonical YYYY-MM-DD date from either Neon (`date`) or Evo (`game_date`) fields."""
    if not isinstance(ev, dict):
        return ''
    for k in ('date', 'game_date', 'game_date_end', 'available_from'):
        val = str(ev.get(k) or '').strip()[:10]
        if val:
            return val
    return ''


def _event_date_range(events: list[dict]) -> tuple[str, str]:
    """Return `(earliest_day, latest_day)` across all dated events in the list."""
    days: list[str] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        for k in ('game_date', 'date', 'game_date_end'):
            val = str(ev.get(k) or '').strip()[:10]
            if val:
                days.append(val)
    if not days:
        return '', ''
    return min(days), max(days)


def common_knowers(events: list[dict]) -> list[str]:
    """Strict epistemic intersection: only actors who know EVERY folded episode know the arc."""
    sets = []
    for ev in events:
        kb = {str(x) for x in (ev.get('known_by') or []) if x}
        if kb:
            sets.append(kb)
    if not sets:
        return []
    inter = set.intersection(*sets)
    return sorted(inter)


def union_knowers(events: list[dict]) -> list[str]:
    """All actors who witnessed at least one of the folded episodes."""
    out: set[str] = set()
    for ev in events:
        for x in (ev.get('known_by') or []):
            if str(x or '').strip():
                out.add(str(x).strip())
    return sorted(out)


def safe_arc_visibility(events: list[dict], knowers: list[str]) -> str:
    """Never downgrade restricted/secret episodes into public when common_knowers is empty."""
    has_non_public = any(
        str(ev.get('visibility') or '').strip().lower() in ('restricted', 'secret')
        or bool(ev.get('known_by'))
        for ev in events
    )
    if has_non_public or knowers:
        return 'restricted'
    return 'public'


def cluster_episodes_by_scene(
    episodes: list[dict],
    *,
    protagonist_id: str = '',
    group_by_day: bool = True,
) -> list[dict]:
    """Group non-important compressible episodes by strict witness-circle tier (and optionally date).

    Separates solo (1 NPC), pair (2 NPCs), and group (3+ NPCs) episodes so a 1-NPC solo
    cluster can NEVER swallow multi-NPC group scenes (e.g. a whole classroom lecture).
    """
    by_day: dict[str, list[dict]] = {}
    important_by_day: dict[str, int] = {}
    for ev in episodes:
        raw_day = _event_date(ev)
        day_key = (raw_day or 'без даты') if group_by_day else 'период'
        if ev.get('important'):
            important_by_day[day_key] = important_by_day.get(day_key, 0) + 1
            continue
        by_day.setdefault(day_key, []).append(ev)

    def _scope_of(npcs: set[str]) -> str:
        if len(npcs) <= 1:
            return 'solo'
        if len(npcs) == 2:
            return 'pair'
        return 'group'

    clusters: list[dict] = []
    # Sort real ISO dates newest-first, putting 'без даты' at the end!
    sorted_days = sorted(by_day.keys(), key=lambda d: (d == 'без даты', d), reverse=False)
    real_days = sorted((d for d in by_day.keys() if d != 'без даты'), reverse=True)
    ordered_days = real_days + (['без даты'] if 'без даты' in by_day else [])
    for day in ordered_days:
        day_eps = by_day[day]
        buckets: list[tuple[str, set[str], list[dict]]] = []
        for ev in day_eps:
            npcs = {str(x) for x in (ev.get('known_by') or []) if str(x) and str(x) != protagonist_id}
            scope = _scope_of(npcs)
            best_idx = -1
            best_score = 0.0
            for idx, (b_scope, b_npcs, _) in enumerate(buckets):
                if b_scope != scope:
                    continue
                if scope == 'solo':
                    if npcs == b_npcs:
                        best_idx, best_score = idx, 1.0
                        break
                    continue
                inter = len(npcs & b_npcs)
                if inter == 0:
                    continue
                jacc = inter / len(npcs | b_npcs)
                threshold = 0.65 if scope == 'pair' else 0.55
                if jacc >= threshold and jacc > best_score:
                    best_idx, best_score = idx, jacc
            if best_idx >= 0:
                b_scope, b_npcs, b_list = buckets[best_idx]
                b_list.append(ev)
                new_core = b_npcs & npcs
                buckets[best_idx] = (b_scope, new_core if len(new_core) >= (3 if b_scope == 'group' else len(b_npcs)) else b_npcs, b_list)
            else:
                buckets.append((scope, set(npcs), [ev]))

        for c_idx, (b_scope, _, b_list) in enumerate(buckets):
            if len(b_list) < 2:
                continue
            ck = common_knowers(b_list)
            uk = union_knowers(b_list)
            ck_npcs = [x for x in ck if x != protagonist_id]
            d_start, d_end = _event_date_range(b_list)
            date_lbl = d_start if (d_start and d_start == d_end) else (f'{d_start}..{d_end}' if d_start else day)
            clusters.append({
                'id': f'cl_{day}_{b_scope}_{c_idx}',
                'date': date_lbl,
                'date_start': d_start,
                'date_end': d_end,
                'scope': b_scope,
                'count': len(b_list),
                'event_ids': [int(e['id']) for e in b_list],
                'common_knowers': ck,
                'common_npcs': ck_npcs,
                'union_knowers': uk,
                'skipped_important': important_by_day.get(day, 0),
            })
    return clusters


def _extract_rel_field(sheet: dict, protagonist_id: str) -> tuple[str, str]:
    """Return (source_kind, text) where source_kind is 'relationships' or 'relationship'."""
    rels = sheet.get('relationships') if isinstance(sheet.get('relationships'), dict) else {}
    p_rel = rels.get(protagonist_id) if protagonist_id else None
    if isinstance(p_rel, dict) and str(p_rel.get('text') or p_rel.get('summary') or '').strip():
        return 'relationships', str(p_rel.get('text') or p_rel.get('summary') or '').strip()
    if isinstance(p_rel, str) and p_rel.strip():
        return 'relationships', p_rel.strip()
    legacy = str(sheet.get('relationship') or '').strip()
    return 'relationship', legacy


def _parse_json_loose(raw: str) -> dict | None:
    txt = (raw or '').strip()
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        s, e = txt.find('{'), txt.rfind('}')
        if s != -1 and e > s:
            try:
                obj = json.loads(txt[s:e + 1])
                return obj if isinstance(obj, dict) else None
            except ValueError:
                return None
        return None


class MemoryMaintenance:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view

    def find_condense_candidates(self, *, min_chars: int = 800) -> list[dict]:
        pid = self.pipeline.campaign.protagonist.id
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            sheets = (state.get('characters') or {}).get('sheets') or {}
            out = []
            for aid, sh in sheets.items():
                if not isinstance(sh, dict):
                    continue
                src, rel = _extract_rel_field(sh, pid)
                if len(rel) >= min_chars:
                    cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                    out.append({
                        'actor_id': aid,
                        'name': str(cd.get('name') or sh.get('name') or aid),
                        'chars': len(rel),
                        'source': src,
                    })
            out.sort(key=lambda x: -x['chars'])
            return out

    def find_belief_candidates(self, *, min_count: int = 12) -> list[dict]:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            beliefs_root = state.get('beliefs') or {}
            out = []
            for aid, bmap in beliefs_root.items():
                if not isinstance(bmap, dict):
                    continue
                cnt = sum(1 for v in bmap.values() if isinstance(v, dict) and v.get('status') in (None, 'active'))
                if cnt >= min_count:
                    cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                    out.append({
                        'actor_id': aid,
                        'name': str(cd.get('name') or aid),
                        'active_count': cnt,
                        'over_limit': cnt > 20,
                    })
            out.sort(key=lambda x: (-x['active_count'], x['actor_id']))
            return out

    def list_compressible_episodes(self) -> tuple[list[dict], list[dict]]:
        """Return (day_groups, unpinned_episodes) eligible for arc compression."""
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            if cid is None:
                return [], []
            all_events = self.view.events(cid)
            state = self.view.state(cid)
            imp_raw = (state.get('episodes') or {}).get('important_memories') or []
            imp_ids = set(imp_raw.keys()) if isinstance(imp_raw, dict) else set(imp_raw)

        unpinned: list[dict] = []
        by_day: dict[str, list[int]] = {}
        by_day_regular: dict[str, list[int]] = {}
        by_day_important: dict[str, int] = {}
        for ev in all_events:
            if not isinstance(ev, dict):
                continue
            if ev.get('pinned') or ev.get('kind') == 'arc':
                continue
            eid = int(ev.get('id', -1))
            if eid < 0:
                continue
            ev_day = _event_date(ev)
            day = ev_day or 'без даты'
            is_imp = bool(ev.get('important') or (eid in imp_ids) or (str(eid) in imp_ids))
            by_day.setdefault(day, []).append(eid)
            if is_imp:
                by_day_important[day] = by_day_important.get(day, 0) + 1
            else:
                by_day_regular.setdefault(day, []).append(eid)
            unpinned.append({
                'id': eid,
                'date': ev_day,
                'text': str(ev.get('text') or ev.get('summary') or '')[:260],
                'known_by': list(ev.get('known_by') or []),
                'visibility': str(ev.get('visibility') or ''),
                'important': is_imp,
            })

        day_groups = [
            {
                'date': d,
                'count': len(eids),
                'regular_count': len(by_day_regular.get(d) or []),
                'important_count': by_day_important.get(d, 0),
                'event_ids': eids,
                'regular_event_ids': by_day_regular.get(d) or [],
            }
            for d, eids in sorted(by_day.items(), key=lambda kv: (kv[0] == 'без даты', kv[0]))
            if len(eids) >= 2
        ]
        return day_groups, unpinned

    def create_arc_draft(self, *, event_ids: list[int], title: str = '', include_important: bool = False) -> dict:
        """Fold selected episodes into an arc draft with strict `known_by` intersection & important-guard."""
        from ..connector.transport import extract_assistant_content

        wanted = {int(x) for x in event_ids}
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            all_events = self.view.events(cid)
            state = self.view.state(cid)
            imp_raw = (state.get('episodes') or {}).get('important_memories') or []
            imp_ids = set(imp_raw.keys()) if isinstance(imp_raw, dict) else set(imp_raw)

        chosen = []
        skipped_important = []
        for e in all_events:
            eid = int(e.get('id', -1))
            if eid not in wanted or e.get('pinned'):
                continue
            is_imp = bool(e.get('important') or (eid in imp_ids) or (str(eid) in imp_ids))
            if is_imp and not include_important:
                skipped_important.append(eid)
                continue
            chosen.append({**e, '_is_important': is_imp})

        if len(chosen) < 2:
            if skipped_important:
                raise ValueError(
                    f'Осталось меньше 2 обычных эпизодов (защищено ⭐ Важных: {len(skipped_important)}). '
                    'Сними защиту важных или выбери больше обычных эпизодов.'
                )
            raise ValueError('Выберите минимум 2 незакреплённых эпизода для сжатия в арку.')

        knowers = common_knowers(chosen)
        all_knowers = union_knowers(chosen)
        vis = safe_arc_visibility(chosen, knowers)
        folded_imp_cnt = sum(1 for e in chosen if e.get('_is_important'))
        date_start, date_end = _event_date_range(chosen)
        arc_date = date_end or date_start
        date_range_str = f'{date_start}..{date_end}' if (date_start and date_end and date_start != date_end) else arc_date
        payload = {
            'title_hint': title,
            'date_range': date_range_str,
            'episodes': [{'id': e['id'], 'date': _event_date(e), 'text': str(e.get('text') or '')[:1200]} for e in chosen],
        }
        body = {
            'messages': [
                {
                    'role': 'system',
                    'content': (
                        'Сожми перечисленные эпизоды одной сцены/ветки в одну лаконичную сюжетную арку (3–6 предложений) на чистом русском, '
                        'сохранив ключевые факты, договорённости, имена, шутки/детали и последствия. '
                        'Верни строго JSON: {"title": str, "summary": str}.'
                    ),
                },
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'temperature': 0.2,
        }
        resp = self.pipeline.dispatch_llm('review', body, purpose='Сжатие эпизодов в арку')
        raw = extract_assistant_content(resp).strip()
        parsed = _parse_json_loose(raw) or {'title': title or 'Сюжетная арка', 'summary': raw[:1000]}

        job_id = f'arc_{uuid.uuid4().hex[:10]}'
        draft = {
            'job_id': job_id,
            'kind': 'arc_compress',
            'title': str(parsed.get('title') or title or 'Сюжетная арка'),
            'summary': str(parsed.get('summary') or ''),
            'date': arc_date,
            'game_date': date_start,
            'game_date_end': date_end,
            'folded_event_ids': [int(e['id']) for e in chosen],
            'folded_count': len(chosen),
            'folded_important_count': folded_imp_cnt,
            'skipped_important_ids': skipped_important,
            'known_by': knowers,
            'union_knowers': all_knowers,
            'visibility': vis,
            'important': folded_imp_cnt > 0,
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'arc_compress', 'draft', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put(payload)), node_text(self.tree.put(draft)), utc_now()),
            )
        return draft

    def update_arc_draft(
        self,
        job_id: str,
        *,
        title: str | None = None,
        summary: str | None = None,
        known_by: list[str] | None = None,
        important: bool | None = None,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> dict:
        """Allow operator to edit arc title, summary, date range, known_by, and important flag before accepting."""
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            row = self.db.execute(
                'SELECT status, output_node FROM assistant_jobs WHERE id=?',
                (job_id,),
            ).fetchone()
            if row is None or row[0] != 'draft':
                raise RuntimeError(f'Arc draft {job_id!r} is not editable.')
            draft = dict(self.tree.get(text_node(row[1])) or {})
            if title is not None:
                draft['title'] = str(title).strip() or draft.get('title') or 'Сюжетная арка'
            if summary is not None:
                draft['summary'] = str(summary).strip()
            if date_start is not None:
                draft['game_date'] = str(date_start).strip()[:10]
            if date_end is not None:
                draft['game_date_end'] = str(date_end).strip()[:10]
            if date_start is not None or date_end is not None:
                draft['date'] = draft.get('game_date_end') or draft.get('game_date') or ''
            if known_by is not None:
                clean_kb = list(dict.fromkeys(str(x).strip() for x in known_by if str(x).strip()))
                draft['known_by'] = clean_kb
                if clean_kb:
                    draft['visibility'] = 'restricted'
            if important is not None:
                draft['important'] = bool(important)
            self.db.execute(
                'UPDATE assistant_jobs SET output_node=? WHERE id=?',
                (node_text(self.tree.put(draft)), job_id),
            )
        return draft

    def accept_arc_draft(self, job_id: str) -> int:
        with self.pipeline.db_lock:
            row = self.db.execute('SELECT status, output_node FROM assistant_jobs WHERE id=?', (job_id,)).fetchone()
            if row is None or row[0] != 'draft':
                raise RuntimeError(f'Arc draft {job_id!r} not ready.')
            draft = self.tree.get(text_node(row[1]))

        vis = str(draft.get('visibility') or ('restricted' if draft.get('known_by') else 'restricted'))
        is_imp = bool(draft.get('important', False))
        d_start = str(draft.get('game_date') or draft.get('date') or '')[:10]
        d_end = str(draft.get('game_date_end') or draft.get('date') or d_start)[:10]

        def mutate(state: dict):
            arcs = state.setdefault('episodes', {}).setdefault('arcs', {})
            arcs[job_id] = {
                'id': job_id,
                'title': draft['title'],
                'summary': draft['summary'],
                'date': d_end,
                'game_date': d_start,
                'game_date_end': d_end,
                'folded_event_ids': draft['folded_event_ids'],
                'known_by': draft['known_by'],
                'visibility': vis,
                'important': is_imp,
                'created_at': utc_now(),
            }

        def after(new_cid: int):
            self.db.execute(
                'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                (new_cid, node_text(self.tree.put({
                    'kind': 'arc',
                    'arc_id': job_id,
                    'date': d_end,
                    'game_date': d_start,
                    'game_date_end': d_end,
                    'text': f"[Арка: {draft['title']}] {draft['summary']}",
                    'known_by': draft['known_by'],
                    'visibility': vis,
                    'important': is_imp,
                    'created_at': utc_now(),
                }))),
            )
            for eid in draft['folded_event_ids']:
                self.db.execute(
                    'INSERT INTO memory_retirements(commit_id, event_id, reason) VALUES(?, ?, ?)',
                    (new_cid, int(eid), f'folded_into:{job_id}'),
                )
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? WHERE id=?",
                (new_cid, job_id),
            )

        return write_commit(self.db, self.tree, mutate, origin=f'arc:{job_id}', after=after, lock=self.pipeline.db_lock)

    def unfold_arc(self, arc_id: str) -> tuple[int, int]:
        """Unfold an accepted arc or chapter: restore all its retired source episodes/arcs and retire this arc event.

        Returns `(new_commit_id, restored_count)`.
        """
        aid = str(arc_id or '').strip()
        if not aid:
            raise ValueError('arc_id is required.')
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            arcs = (state.get('episodes') or {}).get('arcs') or {}
            arc_rec = arcs.get(aid) if isinstance(arcs, dict) else None
            if not isinstance(arc_rec, dict):
                raise KeyError(f'Arc {aid!r} not found.')
            folded_ids = [int(x) for x in (arc_rec.get('folded_event_ids') or [])]
            source_arcs_snapshot = arc_rec.get('source_arcs_snapshot') if isinstance(arc_rec.get('source_arcs_snapshot'), dict) else {}
            all_evs = self.view.events(cid) if cid is not None else []
            arc_ev_ids: list[int] = []
            # 1. Exact match by payload arc_id (safe when multiple arcs share one batch commit!)
            for ev in all_evs:
                if ev.get('kind') == 'arc' and str(ev.get('arc_id') or '') == aid:
                    arc_ev_ids.append(int(ev['id']))
            # 2. Fallback for legacy 1-step arcs by accepted_commit_id (only if not a studio batch)
            if not arc_ev_ids and not arc_rec.get('studio_job_id'):
                job_row = self.db.execute(
                    'SELECT accepted_commit_id FROM assistant_jobs WHERE id=?',
                    (aid,),
                ).fetchone()
                acc_cid = int(job_row[0]) if (job_row and job_row[0] is not None) else None
                if acc_cid is not None:
                    rows_ev = self.db.execute(
                        'SELECT id, payload_node FROM memory_events WHERE commit_id=?',
                        (acc_cid,),
                    ).fetchall()
                    for ev_id, pnode in rows_ev:
                        ev_obj = self.tree.get(text_node(pnode))
                        if isinstance(ev_obj, dict) and ev_obj.get('kind') == 'arc':
                            arc_ev_ids.append(int(ev_id))
            # 3. Fallback by title prefix
            if not arc_ev_ids:
                prefixes = (
                    f"[Арка: {arc_rec.get('title') or ''}]",
                    f"[Глава: {arc_rec.get('title') or ''}]",
                )
                for ev in all_evs:
                    if ev.get('kind') == 'arc' and any(str(ev.get('text') or '').startswith(p) for p in prefixes):
                        arc_ev_ids.append(int(ev['id']))

        restored = {'count': 0}

        def mutate(st: dict):
            arcs_m = st.setdefault('episodes', {}).setdefault('arcs', {})
            if isinstance(arcs_m, dict):
                arcs_m.pop(aid, None)
                # If this was a chapter (meta-arc), restore all child arc metadata records!
                for child_id, child_rec in source_arcs_snapshot.items():
                    if isinstance(child_rec, dict) and child_id not in arcs_m:
                        arcs_m[child_id] = dict(child_rec)

        def after(new_cid: int):
            cur = self.db.execute(
                'DELETE FROM memory_retirements WHERE reason=?',
                (f'folded_into:{aid}',),
            )
            restored['count'] = cur.rowcount if cur.rowcount and cur.rowcount > 0 else max(len(folded_ids), len(source_arcs_snapshot))
            for aev_id in arc_ev_ids:
                self.db.execute(
                    'INSERT INTO memory_retirements(commit_id, event_id, reason) VALUES(?, ?, ?)',
                    (new_cid, int(aev_id), f'unfolded:{aid}'),
                )
            self.db.execute(
                "UPDATE assistant_jobs SET status='unfolded' WHERE id=?",
                (aid,),
            )

        new_cid = write_commit(
            self.db,
            self.tree,
            mutate,
            origin=f'arc_unfold:{aid}',
            after=after,
            lock=self.pipeline.db_lock,
        )
        return new_cid, restored['count']

    def create_condense_draft(self, *, actor_id: str) -> dict:
        from ..connector.transport import extract_assistant_content

        pid = self.pipeline.campaign.protagonist.id
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid)
            sheet = ((state.get('characters') or {}).get('sheets') or {}).get(actor_id) or {}
            src, rel_text = _extract_rel_field(sheet, pid)
        if not rel_text:
            raise ValueError(f'У персонажа {actor_id!r} нет текста отношений для сжатия.')

        body = {
            'messages': [
                {
                    'role': 'system',
                    'content': (
                        'Сожми историю отношений NPC с протагонистом в актуальное, плотное резюме (до 850 символов) '
                        'на чистом русском, сохранив ключевые повороты, доверие, границы и текущее отношение без повторов. '
                        'Верни строго JSON: {"condensed": str}.'
                    ),
                },
                {'role': 'user', 'content': json.dumps({'actor_id': actor_id, 'relationship': rel_text}, ensure_ascii=False)},
            ],
            'temperature': 0.2,
        }
        resp = self.pipeline.dispatch_llm('review', body, purpose=f'Сжатие досье отношений ({actor_id})')
        raw = extract_assistant_content(resp).strip()
        parsed = _parse_json_loose(raw)
        condensed = str((parsed or {}).get('condensed') or raw[:900]).strip()

        job_id = f'cnd_{uuid.uuid4().hex[:10]}'
        draft = {
            'job_id': job_id,
            'kind': 'condense',
            'actor_id': actor_id,
            'source': src,
            'before': rel_text,
            'condensed': condensed,
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'condense', 'draft', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put({'actor_id': actor_id})), node_text(self.tree.put(draft)), utc_now()),
            )
        return draft

    def accept_condense_draft(self, job_id: str) -> int:
        pid = self.pipeline.campaign.protagonist.id
        with self.pipeline.db_lock:
            row = self.db.execute('SELECT status, output_node FROM assistant_jobs WHERE id=?', (job_id,)).fetchone()
            if row is None or row[0] != 'draft':
                raise RuntimeError(f'Condense draft {job_id!r} not ready.')
            draft = self.tree.get(text_node(row[1]))

        def mutate(state: dict):
            sheets = state.setdefault('characters', {}).setdefault('sheets', {})
            sheet = sheets.setdefault(draft['actor_id'], {'name': draft['actor_id']})
            if draft.get('source') == 'relationships' and pid:
                rels = sheet.setdefault('relationships', {})
                prev = rels.get(pid) if isinstance(rels.get(pid), dict) else {}
                rels[pid] = {**prev, 'text': draft['condensed'], 'updated_at': utc_now()}
                if 'relationship' in sheet:
                    sheet['relationship'] = ''
            else:
                sheet['relationship'] = draft['condensed']

        def after(new_cid: int):
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? WHERE id=?",
                (new_cid, job_id),
            )

        return write_commit(self.db, self.tree, mutate, origin=f'condense:{job_id}', after=after, lock=self.pipeline.db_lock)

    def discard_job(self, job_id: str) -> bool:
        with transaction(self.db, lock=self.pipeline.db_lock):
            cur = self.db.execute(
                "UPDATE assistant_jobs SET status='discarded' WHERE id=? AND status='draft'",
                (job_id,),
            )
            return cur.rowcount > 0
