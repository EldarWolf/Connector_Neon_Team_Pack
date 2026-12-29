"""Three-stage Arc Studio: Cartographer (plan) -> Synthesizer (with anchors) -> Loss Auditor -> Atomic Apply.

Supports two reversible modes:
- `episodes`: fold raw episodes into structured thematic arcs (protecting `⭐ Important` by default while still
  passing them as read-only context so surrounding scenes keep full meaning; or inheriting `⭐ Important` >=55% floor
  when explicitly included).
- `arcs`: consolidate smaller existing arcs into thematic chapters (`[Глава: ...]`), preserving a full snapshot in
  `folded_arcs_backup` so `unfold_arc` restores the original arcs losslessly.
"""
from copy import deepcopy
import json
import uuid

from ..connector.transport import extract_assistant_content
from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import node_text, text_node, transaction
from ..world.calendar import render_calendar_months_rule
from .maintenance import (
    _event_date,
    _event_date_range,
    _parse_json_loose,
    common_knowers,
    safe_arc_visibility,
    union_knowers,
)


def format_arc_event_text(title: str, summary: str, anchors: list[str] | None = None, *, is_chapter: bool = False) -> str:
    tag = 'Глава' if is_chapter else 'Арка'
    base = f'[{tag}: {title.strip()}] {summary.strip()}'.strip()
    clean_anchors = [str(a).strip() for a in (anchors or []) if str(a).strip()]
    if clean_anchors:
        base += '\nКлючевые детали: ' + '; '.join(clean_anchors)
    return base


class ArcStudio:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view

    def _resolve_pool_maps(self, cid: int) -> tuple[dict, list[dict], dict[int, dict], dict[str, dict], dict[str, int]]:
        state = self.view.state(cid) if cid is not None else {}
        all_events = self.view.events(cid) if cid is not None else []
        imp_raw = (state.get('episodes') or {}).get('important_memories') or []
        imp_ids = set(imp_raw.keys()) if isinstance(imp_raw, dict) else set(imp_raw)

        ep_map: dict[int, dict] = {}
        arc_ev_by_id: dict[str, int] = {}
        arc_evs: list[dict] = []
        for ev in all_events:
            if not isinstance(ev, dict):
                continue
            eid = int(ev.get('id', -1))
            if eid < 0:
                continue
            if ev.get('kind') == 'arc':
                arc_evs.append(ev)
                aid = str(ev.get('arc_id') or '').strip()
                if aid:
                    arc_ev_by_id[aid] = eid
                continue
            if ev.get('pinned'):
                continue
            is_imp = bool(ev.get('important') or (eid in imp_ids) or (str(eid) in imp_ids))
            ep_map[eid] = {**ev, 'id': eid, '_is_important': is_imp}

        arcs_raw = (state.get('episodes') or {}).get('arcs') or {}
        arc_map: dict[str, dict] = {}
        if isinstance(arcs_raw, dict):
            for aid, rec in arcs_raw.items():
                if not isinstance(rec, dict):
                    continue
                arc_id = str(rec.get('id') or aid)
                ev_id = arc_ev_by_id.get(arc_id)
                if ev_id is None:
                    ev_id = self._find_arc_event_id(arc_id, rec, arc_evs)
                if ev_id is not None:
                    arc_ev_by_id[arc_id] = ev_id
                arc_map[arc_id] = {**rec, 'id': arc_id, '_event_id': ev_id, '_is_important': bool(rec.get('important'))}
        return state, all_events, ep_map, arc_map, arc_ev_by_id


    def _find_arc_event_id(self, arc_id: str, arc_rec: dict, arc_evs: list[dict]) -> int | None:
        if not arc_rec.get('studio_job_id'):
            row = self.db.execute('SELECT accepted_commit_id FROM assistant_jobs WHERE id=?', (arc_id,)).fetchone()
            acc_cid = int(row[0]) if (row and row[0] is not None) else None
            if acc_cid is not None:
                for ev in arc_evs:
                    if int(ev.get('commit_id') or -1) == acc_cid:
                        return int(ev['id'])
        title = str(arc_rec.get('title') or '').strip()
        if title:
            prefixes = (f'[Арка: {title}]', f'[Глава: {title}]')
            for ev in arc_evs:
                if any(str(ev.get('text') or '').startswith(p) for p in prefixes):
                    return int(ev['id'])
        return None

    def _item_snapshot(self, item: dict, mode: str, *, text_limit: int | None = None) -> dict:
        if mode == 'arcs':
            lim = int(text_limit) if text_limit is not None else 1400
            d_start = str(item.get('game_date') or item.get('date') or '')[:10]
            d_end = str(item.get('game_date_end') or item.get('date') or d_start)[:10]
            return {
                'id': str(item['id']),
                'title': str(item.get('title') or item['id']),
                'date': d_end or d_start,
                'game_date': d_start,
                'game_date_end': d_end,
                'text': str(item.get('summary') or '')[:lim],
                'anchors': list(item.get('anchors') or []),
                'known_by': list(item.get('known_by') or []),
                'visibility': str(item.get('visibility') or 'restricted'),
                'important': bool(item.get('_is_important', item.get('important'))),
                'folded_count': len(item.get('folded_event_ids') or []),
                'is_chapter': bool(item.get('is_chapter')),
            }
        lim = int(text_limit) if text_limit is not None else 1200
        ev_day = _event_date(item)
        return {
            'id': int(item['id']),
            'date': ev_day,
            'game_date': ev_day,
            'game_date_end': ev_day,
            'text': str(item.get('text') or item.get('summary') or '')[:lim],
            'known_by': list(item.get('known_by') or []),
            'visibility': str(item.get('visibility') or ''),
            'important': bool(item.get('_is_important', item.get('important'))),
        }


    def _compute_group_metrics(self, item_ids: list, items_by_id: dict) -> dict:
        pid = self.pipeline.campaign.protagonist.id
        items = [items_by_id[i] for i in item_ids if i in items_by_id]
        ck = common_knowers(items)
        uk = union_knowers(items)
        vis = safe_arc_visibility(items, ck)
        d_start, d_end = _event_date_range(items)
        d_range = f'{d_start}..{d_end}' if (d_start and d_end and d_start != d_end) else (d_end or d_start)
        ck_npcs = {x for x in ck if x != pid}
        uk_npcs = {x for x in uk if x != pid}
        mixed = bool(uk_npcs - ck_npcs) or (not ck_npcs and len(uk_npcs) >= 2)
        has_imp = any(bool(it.get('important')) for it in items)
        return {
            'date_start': d_start,
            'date_end': d_end,
            'date_range': d_range,
            'common_knowers': ck,
            'union_knowers': uk,
            'mixed_witnesses': mixed,
            'has_important': has_imp,
            'visibility': vis,
        }

    def _load_draft(self, job_id: str, *, require_draft: bool = True) -> tuple[str, dict]:
        with self.pipeline.db_lock:
            row = self.db.execute(
                "SELECT status, output_node FROM assistant_jobs WHERE id=? AND kind='arc_studio'",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f'Студийный черновик {job_id!r} не найден.')
            status, out_node = str(row[0]), row[1]
            if require_draft and status != 'draft':
                raise RuntimeError(f'Черновик {job_id!r} уже в статусе {status!r} и не может быть изменён.')
            draft = deepcopy(self.tree.get(text_node(out_node)) or {}) if out_node else {}
            return status, draft

    def _save_draft(self, job_id: str, draft: dict) -> dict:
        draft['updated_at'] = utc_now()
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "UPDATE assistant_jobs SET output_node=? WHERE id=? AND kind='arc_studio'",
                (node_text(self.tree.put(draft)), job_id),
            )
        return draft


    def list_jobs(self, *, limit: int = 20) -> list[dict]:
        with self.pipeline.db_lock:
            rows = self.db.execute(
                "SELECT id, status, output_node, created_at, accepted_commit_id FROM assistant_jobs "
                "WHERE kind='arc_studio' ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            out = []
            for jid, status, out_node, created_at, acc_cid in rows:
                data = self.tree.get(text_node(out_node)) if out_node else {}
                out.append({
                    'id': jid,
                    'status': status,
                    'created_at': created_at,
                    'accepted_commit_id': acc_cid,
                    'output': data,
                })
            return out

    def get_job(self, job_id: str) -> dict:
        status, draft = self._load_draft(job_id, require_draft=False)
        return {'id': job_id, 'status': status, 'output': draft}

    def discard_job(self, job_id: str) -> bool:
        with transaction(self.db, lock=self.pipeline.db_lock):
            cur = self.db.execute(
                "UPDATE assistant_jobs SET status='discarded' WHERE id=? AND kind='arc_studio' AND status='draft'",
                (job_id,),
            )
            return cur.rowcount > 0

    def _select_important_context(
        self,
        *,
        mode: str,
        pool_items: list[dict],
        skipped_items: list[dict],
        ep_map: dict[int, dict],
        arc_map: dict[str, dict],
    ) -> list[dict]:
        d_start, d_end = _event_date_range(pool_items)
        pool_id_set = {it['id'] for it in pool_items}
        ctx: dict = {}
        for it in skipped_items:
            ctx[it['id']] = self._item_snapshot(it, mode)
        source_map = arc_map if mode == 'arcs' else ep_map
        for iid, item in source_map.items():
            if iid in pool_id_set or iid in ctx or not item.get('_is_important'):
                continue
            day = _event_date(item)
            if d_start and d_end and day and (d_start <= day <= d_end):
                ctx[iid] = self._item_snapshot(item, mode)
        return sorted(ctx.values(), key=lambda x: (str(x.get('date') or ''), str(x.get('id'))))[:25]


    def _normalize_plan_groups(
        self,
        raw_groups: list,
        raw_keep: list,
        items_by_id: dict,
        pool_order: list,
        *,
        mode: str,
        allow_empty: bool = False,
    ) -> tuple[list[dict], list[dict]]:
        def _coerce(raw_id):
            if mode == 'episodes':
                try:
                    return int(raw_id)
                except (TypeError, ValueError):
                    return None
            val = str(raw_id or '').strip()
            return val or None

        used: set = set()
        groups: list[dict] = []
        keep_map: dict = {}
        for item in (raw_keep or []):
            if isinstance(item, dict):
                cid = _coerce(item.get('item_id', item.get('id')))
                if cid in items_by_id:
                    keep_map[cid] = str(item.get('reason') or 'Оставлено отдельно').strip()
            else:
                cid = _coerce(item)
                if cid in items_by_id:
                    keep_map[cid] = 'Оставлено отдельно'

        for idx, grp in enumerate(raw_groups or []):
            if not isinstance(grp, dict):
                continue
            raw_ids = grp.get('item_ids') or grp.get('event_ids') or grp.get('arc_ids') or []
            clean_ids = []
            for rid in raw_ids:
                cid = _coerce(rid)
                if cid in items_by_id and cid not in used and cid not in clean_ids:
                    clean_ids.append(cid)
            if len(clean_ids) < 2:
                for cid in clean_ids:
                    keep_map.setdefault(cid, 'Слишком мало элементов для отдельной группы')
                continue
            used.update(clean_ids)
            for cid in clean_ids:
                keep_map.pop(cid, None)
            metrics = self._compute_group_metrics(clean_ids, items_by_id)
            gid = str(grp.get('group_id') or f'g{idx + 1}').strip() or f'g{idx + 1}'
            groups.append({
                'group_id': gid,
                'selected': bool(grp.get('selected', True)),
                'title': str(grp.get('title') or f'{"Глава" if mode == "arcs" else "Арка"} {len(groups) + 1}').strip(),
                'rationale': str(grp.get('rationale') or '').strip(),
                'item_ids': clean_ids,
                **metrics,
            })

        if not groups and not allow_empty and len(pool_order) >= 2:
            metrics = self._compute_group_metrics(pool_order, items_by_id)
            groups.append({
                'group_id': 'g1',
                'selected': True,
                'title': 'Объединённая глава' if mode == 'arcs' else 'Сюжетная арка',
                'rationale': 'Базовая группировка выбранного пула',
                'item_ids': list(pool_order),
                **metrics,
            })
            used.update(pool_order)
            keep_map.clear()

        keep_separate = [
            {'item_id': cid, 'reason': keep_map.get(cid, 'Не включено в группы плана')}
            for cid in pool_order
            if cid not in used
        ]
        return groups, keep_separate


    def _prepare_plan_pool(
        self,
        *,
        mode: str,
        item_ids: list,
        include_important: bool,
    ) -> tuple[int, list[dict], list[dict], list[dict]]:
        if mode not in ('episodes', 'arcs'):
            raise ValueError('Режим студии должен быть episodes или arcs.')
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            if cid is None:
                raise RuntimeError('Нет активного коммита памяти.')
            _, _, ep_map, arc_map, _ = self._resolve_pool_maps(cid)

        source_map = arc_map if mode == 'arcs' else ep_map
        chosen: list[dict] = []
        skipped_imp: list[dict] = []
        seen: set = set()
        for raw_id in (item_ids or []):
            key = str(raw_id).strip() if mode == 'arcs' else int(raw_id)
            if key in seen or key not in source_map:
                continue
            seen.add(key)
            item = source_map[key]
            if item.get('_is_important') and not include_important:
                skipped_imp.append(item)
                continue
            chosen.append(item)

        if len(chosen) < 2:
            if skipped_imp:
                raise ValueError(
                    f'Осталось меньше 2 элементов (защищено ⭐ Важных: {len(skipped_imp)}). '
                    'Включи «Разрешить сворачивать ⭐ Важные» или выбери больше обычных.'
                )
            label = 'арки' if mode == 'arcs' else 'незакреплённых эпизода'
            raise ValueError(f'Выбери минимум 2 {label} для запуска Студии арок.')

        imp_ctx = self._select_important_context(
            mode=mode, pool_items=chosen, skipped_items=skipped_imp, ep_map=ep_map, arc_map=arc_map,
        )
        return cid, chosen, skipped_imp, imp_ctx


    def run_plan(
        self,
        *,
        mode: str = 'episodes',
        item_ids: list,
        include_important: bool = False,
        hint: str = '',
    ) -> dict:
        """Step 1 (Cartographer): propose 1..N thematic groups + keep_separate list."""
        cid, chosen, skipped_imp, imp_ctx = self._prepare_plan_pool(
            mode=mode, item_ids=item_ids, include_important=include_important,
        )
        pool_snaps = [self._item_snapshot(it, mode) for it in chosen]
        items_by_id = {it['id']: it for it in pool_snaps}
        pool_order = [it['id'] for it in pool_snaps]
        payload = {
            'mode': mode,
            'user_hint': str(hint or '').strip(),
            'protagonist_id': self.pipeline.campaign.protagonist.id,
            'pool': pool_snaps,
            'important_context_readonly': imp_ctx,
        }
        unit = 'мелких арок в 1..N крупных глав' if mode == 'arcs' else 'эпизодов в 1..N тематических арок'
        sys_prompt = (
            f'Ты Картограф памяти RPG. Разбей пул {unit}. '
            'Учитывай хронологию, сюжетную связность и круг свидетелей (known_by): не смешивай без нужды приватные сцены с разными свидетелями. '
            'Список important_context_readonly дан ТОЛЬКО для контекста сцены — НИКОГДА не включай его ID в groups. '
            'Каждый ID из pool может попасть максимум в одну группу (минимум 2 элемента в группе). '
            'Спорные или одиночные элементы отправь в keep_separate с причиной. '
            'Верни строго JSON: {"groups": [{"title": str, "rationale": str, "item_ids": [...]}], '
            '"keep_separate": [{"item_id": ..., "reason": str}]}.'
        )
        resp = self.pipeline.dispatch_llm(
            'review',
            {'messages': [{'role': 'system', 'content': sys_prompt}, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}], 'temperature': 0.2},
            purpose=f'Студия арок ({mode}) — Шаг 1: Картограф',
        )
        parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
        groups, keep_sep = self._normalize_plan_groups(
            parsed.get('groups') or [], parsed.get('keep_separate') or [], items_by_id, pool_order, mode=mode,
        )
        return self._store_plan_job(cid, mode, include_important, hint, pool_order, pool_snaps, imp_ctx, skipped_imp, groups, keep_sep, payload)


    def _store_plan_job(
        self, cid: int, mode: str, include_important: bool, hint: str, pool_order: list,
        pool_snaps: list[dict], imp_ctx: list[dict], skipped_imp: list[dict],
        groups: list[dict], keep_sep: list[dict], payload: dict, *,
        extra: dict | None = None,
    ) -> dict:
        job_id = f'arcs_{uuid.uuid4().hex[:10]}'
        now_ts = utc_now()
        draft = {
            'job_id': job_id, 'kind': 'arc_studio', 'mode': mode, 'stage': 'planned',
            'include_important': bool(include_important), 'user_hint': str(hint or '').strip(),
            'pool_ids': pool_order, 'pool_items': pool_snaps, 'important_context': imp_ctx,
            'skipped_important_ids': [it['id'] for it in skipped_imp],
            'plan': {'groups': groups, 'keep_separate': keep_sep},
            'arcs': [], 'applied_arc_ids': [], 'applied_commit_id': None, 'updated_at': now_ts,
        }
        if extra:
            draft.update(extra)
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'arc_studio', 'draft', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put(payload)), node_text(self.tree.put(draft)), now_ts),
            )
        return draft

    def run_revise_draft(
        self,
        *,
        target_arc_id: str,
        add_episode_ids: list[int] = (),
        add_arc_ids: list[str] = (),
        as_chapter: bool | None = None,
        tighten: bool = False,
        hint: str = '',
        auto_synthesize: bool = True,
    ) -> dict:
        """Create a revision/merge draft targeting an existing arc or chapter, optionally folding arcs and/or raw episodes."""
        target_id = str(target_arc_id or '').strip()
        if not target_id:
            raise ValueError('Укажи целевую арку или главу для пересмотра.')
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            if cid is None:
                raise RuntimeError('Нет активного коммита памяти.')
            _, _, ep_map, arc_map, _ = self._resolve_pool_maps(cid)
            if target_id not in arc_map:
                raise KeyError(f'Арка или глава {target_id!r} не найдена в активной памяти.')

            target_rec = arc_map[target_id]
            target_snap = self._item_snapshot(target_rec, 'arcs', text_limit=12000)
            pool_snaps: list[dict] = [{
                **target_snap,
                'id': f'arc:{target_id}',
                'raw_id': target_id,
                'item_kind': 'arc',
                'role': 'target',
            }]
            seen_arcs = {target_id}
            for raw_aid in (add_arc_ids or ()):
                aid = str(raw_aid or '').strip()
                if not aid or aid in seen_arcs or aid not in arc_map:
                    continue
                seen_arcs.add(aid)
                snap = self._item_snapshot(arc_map[aid], 'arcs', text_limit=12000)
                pool_snaps.append({
                    **snap,
                    'id': f'arc:{aid}',
                    'raw_id': aid,
                    'item_kind': 'arc',
                    'role': 'merge_arc',
                })
            seen_eps: set[int] = set()
            for raw_eid in (add_episode_ids or ()):
                try:
                    eid = int(raw_eid)
                except (TypeError, ValueError):
                    continue
                if eid in seen_eps or eid not in ep_map:
                    continue
                seen_eps.add(eid)
                snap = self._item_snapshot(ep_map[eid], 'episodes', text_limit=3000)
                pool_snaps.append({
                    **snap,
                    'id': f'ep:{eid}',
                    'raw_id': eid,
                    'item_kind': 'episode',
                    'role': 'add_episode',
                })

        is_chapter = bool(target_rec.get('is_chapter')) if as_chapter is None else bool(as_chapter)
        items_by_id = {it['id']: it for it in pool_snaps}
        pool_order = [it['id'] for it in pool_snaps]
        metrics = self._compute_group_metrics(pool_order, items_by_id)
        added_a = len(seen_arcs) - 1
        added_e = len(seen_eps)
        parts = []
        if added_a:
            parts.append(f'вливаем арок: {added_a}')
        if added_e:
            parts.append(f'эпизодов: {added_e}')
        if tighten:
            parts.append('поджатие без потерь')
        rationale = 'Пересмотр цели' + (f' ({", ".join(parts)})' if parts else '')
        groups = [{
            'group_id': 'g1',
            'selected': True,
            'is_chapter': is_chapter,
            'title': str(target_rec.get('title') or target_id).strip(),
            'rationale': rationale,
            'item_ids': list(pool_order),
            **metrics,
        }]
        payload = {
            'mode': 'revise',
            'target_arc_id': target_id,
            'as_chapter': is_chapter,
            'tighten': bool(tighten),
            'user_hint': str(hint or '').strip(),
            'pool': pool_snaps,
        }
        draft = self._store_plan_job(
            cid,
            'revise',
            True,
            hint,
            pool_order,
            pool_snaps,
            [],
            [],
            groups,
            [],
            payload,
            extra={
                'target_arc_id': target_id,
                'as_chapter': is_chapter,
                'tighten': bool(tighten),
            },
        )
        if auto_synthesize:
            return self.run_synthesize(draft['job_id'])
        return draft

    def update_plan(self, job_id: str, *, groups: list[dict], keep_separate: list[dict] | None = None) -> dict:
        """Edit plan after Step 1: toggle groups, rename, drop/move items between groups and keep_separate."""
        _, draft = self._load_draft(job_id, require_draft=True)
        mode = draft.get('mode') or 'episodes'
        pool_items = draft.get('pool_items') or []
        items_by_id = {it['id']: it for it in pool_items}
        pool_order = [it['id'] for it in pool_items]
        clean_groups, clean_keep = self._normalize_plan_groups(
            groups, keep_separate or [], items_by_id, pool_order, mode=mode, allow_empty=True,
        )
        draft['plan'] = {'groups': clean_groups, 'keep_separate': clean_keep}
        if draft.get('stage') in ('synthesized', 'audited'):
            draft['stage'] = 'planned'
            draft['arcs'] = []
        return self._save_draft(job_id, draft)


    def run_synthesize(self, job_id: str) -> dict:
        """Step 2 (Synthesizer): build structured arcs/chapters with anchors, dates, witnesses & important inheritance."""
        _, draft = self._load_draft(job_id, require_draft=True)
        mode = draft.get('mode') or 'episodes'
        is_revise = mode == 'revise'
        is_chapter = bool(draft.get('as_chapter', False)) if is_revise else (mode == 'arcs')
        min_items = 1 if is_revise else 2
        items_by_id = {it['id']: it for it in (draft.get('pool_items') or [])}
        selected_groups = [
            g for g in ((draft.get('plan') or {}).get('groups') or [])
            if g.get('selected', True) and len(g.get('item_ids') or []) >= min_items
        ]
        if not selected_groups:
            raise ValueError(f'Нет ни одной выбранной группы с минимум {min_items} элементами для синтеза.')

        kind_word = 'крупных глав (мета-арок)' if is_chapter else 'сюжетных арок'
        if is_revise:
            target_len = sum(
                len(str(it.get('text') or ''))
                for it in items_by_id.values()
                if it.get('role') == 'target'
            )
            want_tight = bool(draft.get('tighten')) or target_len > 3000
            tight_note = (
                f' ОБЯЗАТЕЛЬНО ПОДЖИМАЙ БЕЗ ПОТЕРЬ: итоговый `summary` сделай плотным и читаемым '
                f'({"1200–2000" if is_chapter else "900–1500"} символов), убери воду и повторы, '
                f'но сохрани все ключевые факты, имена, даты, обещания и предметы (важные детали выноси в 5–10 плотных `anchors`).'
                if want_tight
                else ''
            )
            sys_prompt = (
                f'Ты Синтезатор-редактор памяти RPG. Перед тобой пересмотр/дополнение существующей записи ({kind_word}). '
                'Элемент с `role="target"` — это БАЗОВАЯ запись; элементы с `role="merge_arc"` и `role="add_episode"` — '
                'новые данные, которые нужно аккуратно вплести в неё. Сохрани сюжетную ось и все важные детали цели, '
                'органично добавь новые события, даты и последствия, обнови `title` (если нужно), `summary` и `anchors`.'
                + tight_note +
                ' Укажи `witness_notes`, если часть событий видела лишь часть свидетелей. '
                'КАТЕГОРИЧЕСКИ НЕ оставляй относительные слова «сегодня», «завтра», «послезавтра», «вчера» — '
                'пересчитывай их в точную дату и используй названия месяцев из calendar_months (если указаны). '
                'Не выдумывай факты, которых нет в исходниках. '
                'Верни строго JSON: {"arcs": [{"group_id": str, "title": str, "summary": str, "anchors": [str], "witness_notes": str}]}.'
            )
        else:
            sys_prompt = (
                f'Ты Синтезатор памяти RPG. Собери структурированные записи {kind_word} по одобренным группам на чистом русском. '
                'Для каждой группы верни: title (ёмкое название), summary (живой связный пересказ 3–7 предложений без потери причин и последствий), '
                'anchors (3–8 конкретных несгораемых якорей: обещания, предметы, имена, даты, ключевые фразы/метафоры, улики; '
                'если в группе есть элемент с important=true — его суть ОБЯЗАТЕЛЬНО вынеси в anchors!), '
                'witness_notes (краткая пометка, кто из NPC видел лишь часть событий, либо пустая строка если свидетели одинаковы). '
                'КАТЕГОРИЧЕСКИ НЕ оставляй в title, summary и anchors относительные слова «сегодня», «завтра», «послезавтра», «вчера» — '
                'пересчитывай их в точную дату относительно даты эпизода и используй названия месяцев мира из calendar_months (если указаны). '
                'Не выдумывай факты, которых нет в исходниках. '
                'Верни строго JSON: {"arcs": [{"group_id": str, "title": str, "summary": str, "anchors": [str], "witness_notes": str}]}.'
            )
        synthesized: list[dict] = []
        for start in range(0, len(selected_groups), 5):
            batch = selected_groups[start:start + 5]
            payload = {
                'mode': mode,
                'user_hint': str(draft.get('user_hint') or '').strip(),
                'protagonist_id': self.pipeline.campaign.protagonist.id,
                'important_context_readonly': draft.get('important_context') or [],
                'groups': [
                    {
                        'group_id': g['group_id'], 'title_hint': g.get('title') or '',
                        'rationale': g.get('rationale') or '', 'date_range': g.get('date_range') or '',
                        'common_knowers': g.get('common_knowers') or [], 'union_knowers': g.get('union_knowers') or [],
                        'items': [items_by_id[i] for i in g['item_ids'] if i in items_by_id],
                    }
                    for g in batch
                ],
            }
            cal_rule_arc = render_calendar_months_rule(self.pipeline.campaign.calendar)
            if cal_rule_arc:
                payload['calendar_months'] = cal_rule_arc
            resp = self.pipeline.dispatch_llm(
                'review',
                {'messages': [{'role': 'system', 'content': sys_prompt}, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}], 'temperature': 0.2},
                purpose=f'Студия арок ({mode}) — Шаг 2: Синтезатор',
            )
            synthesized.extend(self._merge_synthesized_batch(batch, extract_assistant_content(resp).strip(), items_by_id, is_chapter))

        draft['arcs'] = synthesized
        draft['stage'] = 'synthesized'
        return self._save_draft(job_id, draft)


    def _merge_synthesized_batch(
        self, batch: list[dict], raw: str, items_by_id: dict, is_chapter: bool,
    ) -> list[dict]:
        parsed = _parse_json_loose(raw) or {}
        raw_list = parsed.get('arcs') if isinstance(parsed.get('arcs'), list) else []
        by_gid = {str(a.get('group_id') or '').strip(): a for a in raw_list if isinstance(a, dict) and a.get('group_id')}
        out: list[dict] = []
        for idx, g in enumerate(batch):
            gid = g['group_id']
            llm_a = by_gid.get(gid) or (raw_list[idx] if idx < len(raw_list) and isinstance(raw_list[idx], dict) else {})
            metrics = self._compute_group_metrics(g['item_ids'], items_by_id)
            raw_anchors = llm_a.get('anchors') if isinstance(llm_a.get('anchors'), list) else []
            anchors = [str(a).strip() for a in raw_anchors if str(a).strip()][:12]
            summary = str(llm_a.get('summary') or '').strip()
            if not summary:
                summary = ' '.join(str(items_by_id[i].get('text') or '')[:220] for i in g['item_ids'] if i in items_by_id)[:900]
            d_start, d_end = metrics['date_start'], metrics['date_end']
            out.append({
                'group_id': gid,
                'selected': True,
                'is_chapter': is_chapter,
                'item_ids': list(g['item_ids']),
                'title': str(llm_a.get('title') or g.get('title') or ('Глава' if is_chapter else 'Сюжетная арка')).strip(),
                'game_date': d_start,
                'game_date_end': d_end,
                'date': d_end or d_start,
                'summary': summary,
                'anchors': anchors,
                'known_by': list(metrics['common_knowers']),
                'union_knowers': list(metrics['union_knowers']),
                'mixed_witnesses': bool(metrics['mixed_witnesses']),
                'witness_notes': str(llm_a.get('witness_notes') or '').strip(),
                'visibility': metrics['visibility'],
                'important': bool(metrics['has_important']),
                'audit': None,
            })
        return out


    def run_audit(self, job_id: str) -> dict:
        """Step 3 (Loss Auditor): critically verify each synthesized arc against its sources."""
        _, draft = self._load_draft(job_id, require_draft=True)
        arcs = draft.get('arcs') or []
        if not arcs:
            raise ValueError('Сначала выполни Шаг 2 (Синтезатор), чтобы было что проверять.')
        items_by_id = {it['id']: it for it in (draft.get('pool_items') or [])}
        active_arcs = [a for a in arcs if a.get('selected', True)]
        if not active_arcs:
            raise ValueError('Нет ни одной выбранной арки для аудита.')

        sys_prompt = (
            'Ты Аудитор потерь и эпистемики памяти RPG. Критически сверь каждую синтезированную арку с её исходниками. '
            'Проверь: (1) missing_details — пропавшие факты, имена, даты, обещания, предметы, важные детали/фразы; '
            '(2) epistemic_risks — утечка секретов в более широкий круг, потеря части свидетелей при пересечении known_by, '
            'обрезка приватности или свёртывание чужой тайны. '
            'Выставь status: "clean" (всё точно и безопасно), "warnings" (есть мелкие потери или расхождение свидетелей), '
            'или "critical" (утечка секрета, потерян ключевой поворот/⭐ Важный факт или искажён смысл). '
            'Если есть что улучшить — верни готовые suggested_summary и suggested_anchors. '
            'Верни строго JSON: {"audits": [{"group_id": str, "status": "clean"|"warnings"|"critical", '
            '"missing_details": [str], "epistemic_risks": [str], "suggested_summary": str, "suggested_anchors": [str]}]}.'
        )
        mode = draft.get('mode') or 'episodes'
        for start in range(0, len(active_arcs), 5):
            batch = active_arcs[start:start + 5]
            payload = {
                'mode': mode,
                'protagonist_id': self.pipeline.campaign.protagonist.id,
                'important_context_readonly': draft.get('important_context') or [],
                'pairs': [
                    {
                        'group_id': a['group_id'],
                        'sources': [items_by_id[i] for i in (a.get('item_ids') or []) if i in items_by_id],
                        'arc': {
                            k: a.get(k) for k in (
                                'title', 'game_date', 'game_date_end', 'summary', 'anchors',
                                'known_by', 'union_knowers', 'witness_notes', 'visibility', 'important',
                            )
                        },
                    }
                    for a in batch
                ],
            }
            resp = self.pipeline.dispatch_llm(
                'review',
                {'messages': [{'role': 'system', 'content': sys_prompt}, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}], 'temperature': 0.1},
                purpose=f'Студия арок ({mode}) — Шаг 3: Аудитор потерь',
            )
            self._merge_audit_batch(batch, extract_assistant_content(resp).strip(), items_by_id)

        draft['stage'] = 'audited'
        return self._save_draft(job_id, draft)


    def _merge_audit_batch(self, batch: list[dict], raw: str, items_by_id: dict) -> None:
        parsed = _parse_json_loose(raw) or {}
        raw_list = parsed.get('audits') if isinstance(parsed.get('audits'), list) else []
        by_gid = {str(x.get('group_id') or '').strip(): x for x in raw_list if isinstance(x, dict) and x.get('group_id')}
        pid = self.pipeline.campaign.protagonist.id
        for idx, arc in enumerate(batch):
            gid = arc['group_id']
            llm_au = by_gid.get(gid) or (raw_list[idx] if idx < len(raw_list) and isinstance(raw_list[idx], dict) else {})
            status = str(llm_au.get('status') or 'clean').strip().lower()
            if status not in ('clean', 'warnings', 'critical'):
                status = 'warnings'
            missing = [str(x).strip() for x in (llm_au.get('missing_details') or []) if str(x).strip()]
            risks = [str(x).strip() for x in (llm_au.get('epistemic_risks') or []) if str(x).strip()]
            s_sum = str(llm_au.get('suggested_summary') or '').strip()
            s_anc = [str(x).strip() for x in (llm_au.get('suggested_anchors') or []) if str(x).strip()][:12]

            # Deterministic safety checks on top of LLM audit
            src_items = [items_by_id[i] for i in (arc.get('item_ids') or []) if i in items_by_id]
            kb_npcs = {x for x in (arc.get('known_by') or []) if x != pid}
            uk_npcs = {x for x in (arc.get('union_knowers') or []) if x != pid}
            if not kb_npcs and len(uk_npcs) >= 2:
                note = 'Строгое пересечение known_by не оставило ни одного общего NPC — уточни свидетелей или раздели группу.'
                if not any('пересечен' in r.lower() or 'known_by' in r.lower() for r in risks):
                    risks.append(note)
                if status == 'clean':
                    status = 'warnings'
            if any(it.get('important') for it in src_items) and not arc.get('important'):
                risks.append('Внутри есть ⭐ Важный элемент, но у арки снят флаг important (пол 55%).')
                status = 'critical'
            if (missing or risks) and status == 'clean':
                status = 'warnings'
            arc['audit'] = {
                'status': status,
                'missing_details': missing,
                'epistemic_risks': risks,
                'suggested_summary': s_sum,
                'suggested_anchors': s_anc,
                'applied_suggestion': False,
            }


    def update_arc(
        self,
        job_id: str,
        group_id: str,
        *,
        selected: bool | None = None,
        title: str | None = None,
        summary: str | None = None,
        anchors: list[str] | None = None,
        game_date: str | None = None,
        game_date_end: str | None = None,
        known_by: list[str] | None = None,
        witness_notes: str | None = None,
        important: bool | None = None,
        visibility: str | None = None,
        is_chapter: bool | None = None,
    ) -> dict:
        """Manually edit any field of a synthesized arc before final atomic apply."""
        _, draft = self._load_draft(job_id, require_draft=True)
        arc = next((a for a in (draft.get('arcs') or []) if a.get('group_id') == group_id), None)
        if arc is None:
            raise KeyError(f'Арка {group_id!r} не найдена в черновике {job_id!r}.')
        if selected is not None:
            arc['selected'] = bool(selected)
        if is_chapter is not None:
            arc['is_chapter'] = bool(is_chapter)
        if title is not None:
            arc['title'] = str(title).strip() or arc.get('title') or 'Сюжетная арка'
        if summary is not None:
            arc['summary'] = str(summary).strip()
        if anchors is not None:
            arc['anchors'] = [str(x).strip() for x in anchors if str(x).strip()][:12]
        if game_date is not None:
            arc['game_date'] = str(game_date).strip()[:10]
        if game_date_end is not None:
            arc['game_date_end'] = str(game_date_end).strip()[:10]
        if game_date is not None or game_date_end is not None:
            arc['date'] = arc.get('game_date_end') or arc.get('game_date') or ''
        if known_by is not None:
            clean_kb = list(dict.fromkeys(str(x).strip() for x in known_by if str(x).strip()))
            arc['known_by'] = clean_kb
            if clean_kb and str(arc.get('visibility') or '') != 'secret':
                arc['visibility'] = 'restricted'
        if witness_notes is not None:
            arc['witness_notes'] = str(witness_notes).strip()
        if important is not None:
            arc['important'] = bool(important)
        if visibility is not None and str(visibility).strip() in ('public', 'restricted', 'secret'):
            items_by_id = {it['id']: it for it in (draft.get('pool_items') or [])}
            src_items = [items_by_id[i] for i in (arc.get('item_ids') or []) if i in items_by_id]
            want_vis = str(visibility).strip()
            if want_vis == 'public' and safe_arc_visibility(src_items, arc.get('known_by') or []) != 'public':
                want_vis = 'restricted'
            arc['visibility'] = want_vis
        return self._save_draft(job_id, draft)


    def apply_audit_suggestion(self, job_id: str, group_id: str) -> dict:
        """One-click accept of the Loss Auditor's suggested_summary / suggested_anchors."""
        _, draft = self._load_draft(job_id, require_draft=True)
        arc = next((a for a in (draft.get('arcs') or []) if a.get('group_id') == group_id), None)
        if arc is None:
            raise KeyError(f'Арка {group_id!r} не найдена в черновике {job_id!r}.')
        audit = arc.get('audit')
        if not isinstance(audit, dict):
            raise ValueError('У этой арки ещё нет результата аудита.')
        s_sum = str(audit.get('suggested_summary') or '').strip()
        s_anc = [str(x).strip() for x in (audit.get('suggested_anchors') or []) if str(x).strip()]
        if not s_sum and not s_anc:
            raise ValueError('Аудитор не предложил текстовых правок для этой арки.')
        if s_sum:
            arc['summary'] = s_sum
        if s_anc:
            arc['anchors'] = s_anc[:12]
        audit['applied_suggestion'] = True
        return self._save_draft(job_id, draft)

    def _prepare_apply_specs(self, job_id: str, draft: dict, cid: int) -> list[dict]:
        mode = draft.get('mode') or 'episodes'
        is_chapter_default = bool(draft.get('as_chapter', False)) if mode == 'revise' else (mode == 'arcs')
        selected = [a for a in (draft.get('arcs') or []) if a.get('selected', True)]
        if not selected:
            raise ValueError('Выбери хотя бы одну арку для применения.')
        _, _, ep_map, arc_map, arc_ev_by_id = self._resolve_pool_maps(cid)
        short = job_id.removeprefix('arcs_')
        specs: list[dict] = []
        claimed: set = set()
        for idx, arc in enumerate(selected, start=1):
            item_ids = list(arc.get('item_ids') or [])
            dup = [x for x in item_ids if x in claimed]
            if dup:
                raise ValueError(f'Элементы дублируются между выбранными арками: {", ".join(map(str, dup))}.')
            claimed.update(item_ids)
            item_is_chapter = bool(arc.get('is_chapter', is_chapter_default)) if mode == 'revise' else is_chapter_default
            prefix = 'chap' if item_is_chapter else 'arc'
            source_arc_ids: list[str] = []
            source_ep_ids: list[int] = []
            if mode == 'revise':
                folded_evs: list[int] = []
                snapshot: dict[str, dict] = {}
                src_items: list[dict] = []
                for key in item_ids:
                    ks = str(key)
                    if ks.startswith('arc:'):
                        aid = ks[4:]
                        if aid not in arc_map:
                            raise ValueError(f'Исходная арка/глава уже отсутствует в памяти: {aid}.')
                        if aid in arc_ev_by_id:
                            folded_evs.append(arc_ev_by_id[aid])
                        snapshot[aid] = {k: v for k, v in arc_map[aid].items() if not k.startswith('_')}
                        src_items.append(arc_map[aid])
                        source_arc_ids.append(aid)
                    elif ks.startswith('ep:'):
                        eid = int(ks[3:])
                        if eid not in ep_map:
                            raise ValueError(f'Исходный эпизод уже неактивен: {eid}.')
                        folded_evs.append(eid)
                        src_items.append(ep_map[eid])
                        source_ep_ids.append(eid)
                    else:
                        raise ValueError(f'Неизвестный тип элемента в пересмотре: {ks}.')
            elif item_is_chapter:
                missing = [x for x in item_ids if str(x) not in arc_map]
                if missing:
                    raise ValueError(f'Часть исходных арок уже отсутствует в памяти: {", ".join(map(str, missing))}.')
                folded_evs = [arc_ev_by_id[str(x)] for x in item_ids if str(x) in arc_ev_by_id]
                snapshot = {str(x): {k: v for k, v in arc_map[str(x)].items() if not k.startswith('_')} for x in item_ids}
                src_items = [arc_map[str(x)] for x in item_ids]
                source_arc_ids = [str(x) for x in item_ids]
            else:
                missing = [x for x in item_ids if int(x) not in ep_map]
                if missing:
                    raise ValueError(f'Часть исходных эпизодов уже неактивна: {", ".join(map(str, missing))}.')
                folded_evs = [int(x) for x in item_ids]
                snapshot = {}
                src_items = [ep_map[int(x)] for x in item_ids]
                source_ep_ids = [int(x) for x in item_ids]
            specs.append({
                'arc_id': f'{prefix}_{short}_{idx}', 'arc': arc, 'is_chapter': item_is_chapter,
                'item_ids': item_ids, 'folded_event_ids': folded_evs, 'snapshot': snapshot,
                'source_arc_ids': source_arc_ids, 'source_ep_ids': source_ep_ids,
                'vis': safe_arc_visibility(src_items, arc.get('known_by') or []),
            })
        return specs


    def apply_job(self, job_id: str, *, expected_commit: int | None = None) -> dict:
        """Atomically commit all selected arcs/chapters in 1 commit with full unfold support."""
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            if cid is None:
                raise RuntimeError('Нет активного коммита памяти.')
            if expected_commit is not None and int(expected_commit) != int(cid):
                raise RuntimeError('CONFLICT: Память изменилась. Обнови вкладку и проверь арки.')
            _, draft = self._load_draft(job_id, require_draft=True)
            specs = self._prepare_apply_specs(job_id, draft, cid)

        now_ts = utc_now()
        mode = draft.get('mode') or 'episodes'
        applied_ids = [s['arc_id'] for s in specs]

        def mutate(state: dict):
            arcs_m = state.setdefault('episodes', {}).setdefault('arcs', {})
            for s in specs:
                a = s['arc']
                d_start = str(a.get('game_date') or a.get('date') or '')[:10]
                d_end = str(a.get('game_date_end') or a.get('date') or d_start)[:10]
                vis = 'secret' if str(a.get('visibility') or '') == 'secret' else s['vis']
                for child_id in s['snapshot']:
                    arcs_m.pop(child_id, None)
                rec = {
                    'id': s['arc_id'], 'title': a['title'], 'summary': a['summary'],
                    'anchors': list(a.get('anchors') or []), 'date': d_end, 'game_date': d_start, 'game_date_end': d_end,
                    'mode': mode, 'is_chapter': s['is_chapter'], 'studio_job_id': job_id,
                    'folded_event_ids': list(s['folded_event_ids']),
                    'known_by': list(a.get('known_by') or []), 'union_knowers': list(a.get('union_knowers') or []),
                    'witness_notes': str(a.get('witness_notes') or ''), 'visibility': vis,
                    'important': bool(a.get('important', False)), 'created_at': now_ts,
                }
                if s['snapshot']:
                    rec['source_arc_ids'] = list(s.get('source_arc_ids') or s['snapshot'].keys())
                    rec['source_arcs_snapshot'] = deepcopy(s['snapshot'])
                if s.get('source_ep_ids'):
                    rec['source_event_ids'] = list(s['source_ep_ids'])
                arcs_m[s['arc_id']] = rec

        def after(new_cid: int):
            for s in specs:
                a = s['arc']
                d_start = str(a.get('game_date') or a.get('date') or '')[:10]
                d_end = str(a.get('game_date_end') or a.get('date') or d_start)[:10]
                vis = 'secret' if str(a.get('visibility') or '') == 'secret' else s['vis']
                self.db.execute(
                    'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                    (new_cid, node_text(self.tree.put({
                        'kind': 'arc', 'arc_id': s['arc_id'], 'is_chapter': s['is_chapter'],
                        'studio_job_id': job_id, 'date': d_end, 'game_date': d_start, 'game_date_end': d_end,
                        'text': format_arc_event_text(a['title'], a['summary'], a.get('anchors'), is_chapter=s['is_chapter']),
                        'anchors': list(a.get('anchors') or []), 'known_by': list(a.get('known_by') or []),
                        'witness_notes': str(a.get('witness_notes') or ''), 'visibility': vis,
                        'important': bool(a.get('important', False)), 'created_at': now_ts,
                    }))),
                )
                for ev_id in s['folded_event_ids']:
                    self.db.execute(
                        'INSERT INTO memory_retirements(commit_id, event_id, reason) VALUES(?, ?, ?)',
                        (new_cid, int(ev_id), f"folded_into:{s['arc_id']}"),
                    )
            draft['stage'] = 'applied'
            draft['applied_arc_ids'] = applied_ids
            draft['applied_commit_id'] = new_cid
            draft['updated_at'] = now_ts
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=?, output_node=? WHERE id=?",
                (new_cid, node_text(self.tree.put(draft)), job_id),
            )

        new_cid = write_commit(
            self.db, self.tree, mutate, origin=f'arc_studio:{job_id}', after=after,
            expected=int(expected_commit) if expected_commit is not None else cid, lock=self.pipeline.db_lock,
        )
        return {'commit_id': new_cid, 'arc_ids': applied_ids, 'count': len(applied_ids), 'job_id': job_id}

    def latest_library_audit(self) -> dict | None:
        """Return the latest saved library audit report (if any)."""
        with self.pipeline.db_lock:
            row = self.db.execute(
                "SELECT id, commit_id, output_node, created_at FROM assistant_jobs "
                "WHERE kind='arc_library_audit' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            jid, cid, out_node, created_at = row
            data = self.tree.get(text_node(out_node)) if out_node else {}
            if not isinstance(data, dict):
                return None
            return {
                'job_id': jid,
                'commit_id': cid,
                'created_at': created_at,
                **data,
            }

    def run_library_audit(self, *, hint: str = '', focus_actor: str = '') -> dict:
        """Audit all active arcs and chapters to detect merges, chapter absorptions, new chapters, and oversized records."""
        focus_actor = str(focus_actor or '').strip()
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            if cid is None:
                raise RuntimeError('Нет активного коммита памяти.')
            _, _, _, arc_map, _ = self._resolve_pool_maps(cid)

        catalog: list[dict] = []
        for aid, rec in arc_map.items():
            kb = list(rec.get('known_by') or [])
            if focus_actor and focus_actor not in kb:
                continue
            title = str(rec.get('title') or aid).strip()
            summary = str(rec.get('summary') or '').strip()
            anchors = [str(a).strip() for a in (rec.get('anchors') or []) if str(a).strip()]
            is_ch = bool(rec.get('is_chapter'))
            full_len = len(format_arc_event_text(title, summary, anchors, is_chapter=is_ch))
            d_start = str(rec.get('game_date') or rec.get('date') or '')[:10]
            d_end = str(rec.get('game_date_end') or rec.get('date') or d_start)[:10]
            d_range = f'{d_start}..{d_end}' if (d_start and d_end and d_start != d_end) else (d_end or d_start)
            catalog.append({
                'id': aid,
                'is_chapter': is_ch,
                'title': title,
                'date_range': d_range,
                'known_by': kb,
                'visibility': str(rec.get('visibility') or 'restricted'),
                'important': bool(rec.get('important')),
                'char_len': full_len,
                'anchors': anchors[:6],
                'teaser': summary[:280],
            })
        catalog.sort(key=lambda x: (not x['is_chapter'], str(x.get('date_range') or ''), x['title']))

        stats = {
            'total': len(catalog),
            'chapters': sum(1 for c in catalog if c['is_chapter']),
            'arcs': sum(1 for c in catalog if not c['is_chapter']),
            'oversized': sum(1 for c in catalog if c['char_len'] > 3200),
        }
        now_ts = utc_now()
        if len(catalog) < 2 and stats['oversized'] == 0:
            return {
                'summary': 'В библиотеке пока мало арок и нет переросших записей — аудит не требуется.',
                'stats': stats,
                'recommendations': [],
                'user_hint': str(hint or '').strip(),
                'focus_actor': focus_actor,
                'created_at': now_ts,
            }

        sys_prompt = (
            'Ты Архивариус-аудитор библиотеки арок и глав RPG. Проанализируй весь каталог активных арок и глав '
            'и найди до 12 самых полезных улучшений структуры. Допустимые типы (`kind`):\n'
            '- "absorb_into_chapter": влить 1–4 существующие арки в уже готовую главу (`target_arc_id` = глава, `source_arc_ids` = арки, `as_chapter`: true).\n'
            '- "merge_arcs": слить 2+ пересекающиеся арки в одну арку (`target_arc_id` = основная арка, `source_arc_ids` = остальные, `as_chapter`: false).\n'
            '- "form_chapter": собрать новую главу из 3+ арок одной темы или персонажа (`target_arc_id` = первая/основная арка, `source_arc_ids` = остальные, `as_chapter`: true).\n'
            '- "tighten": поджать переросшую арку или главу с `char_len > 3200` без потерь (`target_arc_id` = она, `source_arc_ids`: [], `as_chapter`: оставить как было).\n'
            'СТРОГИЙ ЭПИСТЕМИЧЕСКИЙ ЗАПРЕТ: НИКОГДА не предлагай вливать приватную/интимную арку (узкий `known_by`, 1–2 свидетеля) '
            'в общую групповую главу (факультет, патруль, совет). Если свидетели расходятся — либо не объединяй, либо явно предупреди в `epistemic_warning`.\n'
            'Используй ТОЛЬКО реальные `id` из `catalog`. Верни СТРОГО JSON:\n'
            '{"summary": str, "recommendations": [{"kind": "absorb_into_chapter"|"merge_arcs"|"form_chapter"|"tighten", '
            '"priority": "high"|"medium"|"low", "title": str, "reason": str, "target_arc_id": str, '
            '"source_arc_ids": [str], "as_chapter": bool, "epistemic_warning": str}]}.'
        )
        payload = {
            'protagonist_id': self.pipeline.campaign.protagonist.id,
            'user_hint': str(hint or '').strip(),
            'focus_actor': focus_actor,
            'stats': stats,
            'catalog': catalog,
        }
        resp = self.pipeline.dispatch_llm(
            'review',
            {'messages': [{'role': 'system', 'content': sys_prompt}, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}], 'temperature': 0.2},
            purpose='Студия арок — Аудит библиотеки арок и глав',
        )
        parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
        cat_by_id = {c['id']: c for c in catalog}
        valid_kinds = {'absorb_into_chapter', 'merge_arcs', 'form_chapter', 'tighten'}
        valid_prios = {'high', 'medium', 'low'}

        recs: list[dict] = []
        for idx, raw in enumerate(parsed.get('recommendations') or [], start=1):
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get('kind') or '').strip().lower()
            if kind not in valid_kinds:
                continue
            target_id = str(raw.get('target_arc_id') or '').strip()
            if not target_id or target_id not in arc_map:
                continue
            src_ids: list[str] = []
            seen_s = {target_id}
            for sid in (raw.get('source_arc_ids') or []):
                s = str(sid or '').strip()
                if s and s not in seen_s and s in arc_map:
                    seen_s.add(s)
                    src_ids.append(s)
            if kind != 'tighten' and not src_ids:
                continue
            prio = str(raw.get('priority') or 'medium').strip().lower()
            if prio not in valid_prios:
                prio = 'medium'

            target_meta = cat_by_id.get(target_id) or {}
            if kind == 'tighten':
                as_ch = bool(arc_map[target_id].get('is_chapter'))
            elif kind in ('absorb_into_chapter', 'form_chapter'):
                as_ch = True
            else:
                as_ch = bool(raw.get('as_chapter', False))

            ep_warn = str(raw.get('epistemic_warning') or '').strip()
            all_ids = [target_id] + src_ids
            mixed = False
            if len(all_ids) >= 2:
                group_snaps = {aid: self._item_snapshot(arc_map[aid], 'arcs') for aid in all_ids}
                metrics = self._compute_group_metrics(all_ids, group_snaps)
                mixed = bool(metrics.get('mixed_witnesses'))
                if mixed and not ep_warn:
                    ep_warn = 'Разные свидетели (known_by) — проверь приватность перед слиянием.'

            recs.append({
                'rec_id': f'rec_{idx}',
                'kind': kind,
                'priority': prio,
                'title': str(raw.get('title') or target_meta.get('title') or target_id).strip(),
                'reason': str(raw.get('reason') or '').strip(),
                'target_arc_id': target_id,
                'target_title': str(arc_map[target_id].get('title') or target_id).strip(),
                'target_is_chapter': bool(arc_map[target_id].get('is_chapter')),
                'target_char_len': int(target_meta.get('char_len') or 0),
                'source_arc_ids': src_ids,
                'source_titles': [
                    {
                        'id': s,
                        'title': str(arc_map[s].get('title') or s).strip(),
                        'is_chapter': bool(arc_map[s].get('is_chapter')),
                        'char_len': int((cat_by_id.get(s) or {}).get('char_len') or 0),
                    }
                    for s in src_ids
                ],
                'as_chapter': as_ch,
                'mixed_witnesses': mixed,
                'epistemic_warning': ep_warn,
            })
            if len(recs) >= 12:
                break

        job_id = f'arcaud_{uuid.uuid4().hex[:10]}'
        result = {
            'job_id': job_id,
            'commit_id': cid,
            'summary': str(parsed.get('summary') or '').strip(),
            'stats': stats,
            'recommendations': recs,
            'user_hint': str(hint or '').strip(),
            'focus_actor': focus_actor,
            'created_at': now_ts,
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'arc_library_audit', 'done', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put({'stats': stats, 'hint': hint, 'focus_actor': focus_actor})), node_text(self.tree.put(result)), now_ts),
            )
        return result