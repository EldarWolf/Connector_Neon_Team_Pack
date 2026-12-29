"""Three-stage Protagonist Fact Studio:
Cartographer (plan: merge groups + prune noise + keep) ->
Synthesizer (epistemically safe consolidated blocks with anchors & versions) ->
Loss & Epistemics Auditor (checks missing details, known_by leaks, unsafe prunes) ->
Atomic Apply & Lossless Unfold.
"""
from copy import deepcopy
import json
import uuid

from ..connector.transport import extract_assistant_content
from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import node_text, text_node, transaction
from .maintenance import _parse_json_loose


def _is_active_pc_fact(item: dict) -> bool:
    if not isinstance(item, dict) or item.get('source_domain') != 'protagonist_facts':
        return False
    if item.get('retired'):
        return False
    return str(item.get('status') or 'active').strip().lower() not in ('off', 'archived', 'retired')


def _clean_str_list(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(str(x).strip() for x in raw if str(x).strip()))


def _normalize_versions(raw_versions, *, allowed_actors: set[str] | None = None) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    for v in (raw_versions or []):
        if not isinstance(v, dict):
            continue
        txt = str(v.get('text') or '').strip()
        if not txt:
            continue
        kind = str(v.get('kind') or 'half').strip().lower()
        if kind not in ('half', 'lie', 'rumor', 'partial', 'cover'):
            kind = 'half'
        heard = _clean_str_list(v.get('heard_by') or v.get('who') or [])
        if allowed_actors is not None:
            heard = [a for a in heard if a in allowed_actors]
        if not heard:
            continue
        sig = (kind, txt.casefold(), tuple(sorted(heard)))
        if sig in seen:
            continue
        seen.add(sig)
        out.append({'kind': kind, 'text': txt, 'heard_by': heard})
    return out


class FactStudio:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view

    def _active_facts_map(self, cid: int) -> tuple[dict, dict[str, dict]]:
        state = self.view.state(cid) if cid is not None else {}
        items = (state.get('knowledge') or {}).get('items') or {}
        fmap: dict[str, dict] = {}
        for fid, item in items.items():
            if _is_active_pc_fact(item):
                fmap[fid] = {**item, 'id': fid}
        return state, fmap

    def _fact_snapshot(self, fid: str, item: dict) -> dict:
        versions = []
        for v in (item.get('versions') or []):
            if isinstance(v, dict) and str(v.get('text') or '').strip():
                versions.append({
                    'kind': str(v.get('kind') or 'half').strip(),
                    'text': str(v.get('text') or '').strip()[:400],
                    'heard_by': _clean_str_list(v.get('heard_by') or v.get('who') or []),
                })
        return {
            'id': fid,
            'title': str(item.get('title') or fid).strip(),
            'truth': str(item.get('truth') or item.get('text') or '').strip()[:1200],
            'public': bool(item.get('public')) or str(item.get('visibility') or '').lower() == 'public',
            'known_by': _clean_str_list(item.get('known_by') or []),
            'versions': versions,
            'is_consolidated': bool(item.get('is_consolidated')),
            'anchors': _clean_str_list(item.get('anchors') or []),
        }

    def _group_metrics(self, fact_ids: list[str], facts_by_id: dict[str, dict]) -> dict:
        items = [facts_by_id[fid] for fid in fact_ids if fid in facts_by_id]
        if not items:
            return {
                'common_knowers': [], 'union_knowers': [], 'all_public': False,
                'any_public': False, 'mixed_knowers': False, 'versions_count': 0,
                'version_hearers': [],
            }
        kb_sets = [set(it.get('known_by') or []) for it in items]
        union_k = sorted(set().union(*kb_sets)) if kb_sets else []
        non_pub_sets = [set(it.get('known_by') or []) for it in items if not it.get('public')]
        if non_pub_sets:
            common_k = sorted(set.intersection(*non_pub_sets))
        else:
            common_k = sorted(set.intersection(*kb_sets)) if kb_sets else []
        all_pub = all(bool(it.get('public')) for it in items)
        any_pub = any(bool(it.get('public')) for it in items)
        mixed = (set(union_k) != set(common_k)) or (any_pub and not all_pub)
        ver_cnt = sum(len(it.get('versions') or []) for it in items)
        ver_hearers = sorted({
            a for it in items for v in (it.get('versions') or []) for a in (v.get('heard_by') or [])
        })
        return {
            'common_knowers': common_k,
            'union_knowers': union_k,
            'all_public': all_pub,
            'any_public': any_pub,
            'mixed_knowers': mixed,
            'versions_count': ver_cnt,
            'version_hearers': ver_hearers,
        }

    def _load_draft(self, job_id: str, *, require_draft: bool = True) -> tuple[str, dict]:
        with self.pipeline.db_lock:
            row = self.db.execute(
                "SELECT status, output_node FROM assistant_jobs WHERE id=? AND kind='fact_studio'",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f'Черновик студии фактов {job_id!r} не найден.')
            status, out_node = str(row[0]), row[1]
            if require_draft and status != 'draft':
                raise RuntimeError(f'Черновик {job_id!r} уже в статусе {status!r} и не может быть изменён.')
            draft = deepcopy(self.tree.get(text_node(out_node)) or {}) if out_node else {}
            return status, draft

    def _save_draft(self, job_id: str, draft: dict) -> dict:
        draft['updated_at'] = utc_now()
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "UPDATE assistant_jobs SET output_node=? WHERE id=? AND kind='fact_studio'",
                (node_text(self.tree.put(draft)), job_id),
            )
        return draft

    def list_jobs(self, *, limit: int = 20) -> list[dict]:
        with self.pipeline.db_lock:
            rows = self.db.execute(
                "SELECT id, status, output_node, created_at, accepted_commit_id FROM assistant_jobs "
                "WHERE kind='fact_studio' ORDER BY created_at DESC LIMIT ?",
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
                "UPDATE assistant_jobs SET status='discarded' WHERE id=? AND kind='fact_studio' AND status='draft'",
                (job_id,),
            )
            return cur.rowcount > 0

    def _normalize_plan(
        self,
        raw_groups: list,
        raw_prune: list,
        raw_keep: list,
        facts_by_id: dict[str, dict],
        pool_order: list[str],
    ) -> tuple[list[dict], list[dict], list[dict]]:
        used: set[str] = set()
        groups: list[dict] = []
        for idx, g in enumerate(raw_groups or [], 1):
            if not isinstance(g, dict):
                continue
            fids = []
            for raw_id in (g.get('fact_ids') or g.get('item_ids') or []):
                fid = str(raw_id or '').strip()
                if fid in facts_by_id and fid not in used and fid not in fids:
                    fids.append(fid)
            if len(fids) < 2:
                continue
            used.update(fids)
            gid = str(g.get('group_id') or f'fg_{idx}').strip() or f'fg_{idx}'
            metrics = self._group_metrics(fids, facts_by_id)
            groups.append({
                'group_id': gid,
                'title': str(g.get('title') or f'Блок фактов #{idx}').strip()[:160],
                'rationale': str(g.get('rationale') or '').strip()[:360],
                'fact_ids': fids,
                'selected': bool(g.get('selected', True)),
                **metrics,
            })

        prune: list[dict] = []
        for p in (raw_prune or []):
            if not isinstance(p, dict):
                continue
            fid = str(p.get('fact_id') or p.get('id') or '').strip()
            if fid in facts_by_id and fid not in used:
                used.add(fid)
                prune.append({
                    'fact_id': fid,
                    'title': facts_by_id[fid]['title'],
                    'reason': str(p.get('reason') or 'Дублирует другой факт или относится к разовому эпизоду.').strip()[:300],
                    'selected': bool(p.get('selected', True)),
                    'audit': p.get('audit') if isinstance(p.get('audit'), dict) else None,
                })

        keep_reasons: dict[str, str] = {}
        for k in (raw_keep or []):
            if isinstance(k, dict):
                fid = str(k.get('fact_id') or k.get('id') or '').strip()
                if fid in facts_by_id:
                    keep_reasons[fid] = str(k.get('reason') or '').strip()[:240]
            elif isinstance(k, str) and k.strip() in facts_by_id:
                keep_reasons[k.strip()] = ''

        keep_separate: list[dict] = []
        for fid in pool_order:
            if fid not in used:
                keep_separate.append({
                    'fact_id': fid,
                    'title': facts_by_id[fid]['title'],
                    'reason': keep_reasons.get(fid) or 'Уникальный факт — оставить отдельно.',
                })
        return groups, prune, keep_separate

    # -------------------- Step 1: Plan / Cartographer --------------------

    def run_plan(self, *, fact_ids: list[str] | None = None, hint: str = '') -> dict:
        """Step 1 (Cartographer): classify protagonist facts into merge groups, prune candidates, and keep_separate."""
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            _, fmap = self._active_facts_map(cid)

        if fact_ids:
            selected_ids = list(dict.fromkeys(str(x).strip() for x in fact_ids if str(x).strip() in fmap))
        else:
            selected_ids = list(fmap.keys())
        if len(selected_ids) < 2:
            raise ValueError('Для разбора нужно минимум 2 активных факта о протагонисте.')

        pool_snaps = [self._fact_snapshot(fid, fmap[fid]) for fid in selected_ids]
        facts_by_id = {s['id']: s for s in pool_snaps}
        pname = self.pipeline.campaign.protagonist.name

        compact_pool = [
            {
                'id': s['id'],
                'title': s['title'],
                'truth': s['truth'][:360],
                'public': s['public'],
                'known_by': s['known_by'],
                'versions': [
                    {'kind': v['kind'], 'heard_by': v['heard_by'], 'text': v['text'][:180]}
                    for v in s['versions']
                ],
            }
            for s in pool_snaps
        ]
        payload = {
            'protagonist': pname,
            'total_facts': len(compact_pool),
            'user_hint': str(hint or '').strip(),
            'facts': compact_pool,
        }
        sys_prompt = (
            f'Ты картограф-архивист фактов о протагонисте ({pname}) в RPG-кампании (Шаг 1 из 3).\n'
            'У героя накопилось слишком много разрозненных фактов, дублей и одноразовых мелочей.\n'
            'ЗАДАЧА: разбей входной список `facts` на три категории:\n'
            '1. `groups` — объединение дублей и тесно связанных фактов в компактные тематические блоки («арки фактов» — например: '
            'детство и приёмная семья; Знак и боевые режимы; Золотые Волки и Нувель; маскировка/бордель/навыки; прошлые утраты и т.д.).\n'
            '   - В каждой группе минимум 2 факта. Каждый fact_id может попасть максимум в одну группу.\n'
            '   - Учитывай `known_by` и `public`! НЕ сливай совершенно разные тайны с несовместимыми кругами знания в одну кашу '
            '(если у фактов чуть отличаются `known_by` — объединять допустимо, если тема одна, тогда на Шаге 2 частичное знание разнесётся в `versions`, но строго тайные клятвы вроде Клятвы Пламени лучше держать отдельно от публичного быта).\n'
            '2. `prune` — откровенный шум, точные повторы или одноразовые эпизодические мелочи, которым место в эпизодах, а не в постоянных фактах о герое '
            '(например: «однажды выспался утром 27 мая», «случайная разовая шутка»). Укажи короткую `reason`.\n'
            '3. `keep_separate` — важные, уникальные и уже лаконичные факты, которые лучше оставить как есть.\n'
            'Верни строго JSON:\n'
            '{"groups": [{"title": str, "rationale": str, "fact_ids": ["fact:..."]}], '
            '"prune": [{"fact_id": "fact:...", "reason": str}], '
            '"keep_separate": [{"fact_id": "fact:...", "reason": str}]}.'
        )
        resp = self.pipeline.dispatch_llm(
            'review',
            {
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
                ],
                'temperature': 0.2,
            },
            purpose='Студия фактов — Шаг 1: Разбор и Картограф',
        )
        parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
        groups, prune, keep_sep = self._normalize_plan(
            parsed.get('groups') or [],
            parsed.get('prune') or [],
            parsed.get('keep_separate') or [],
            facts_by_id,
            selected_ids,
        )

        job_id = f'fstu_{uuid.uuid4().hex[:10]}'
        now_ts = utc_now()
        draft = {
            'job_id': job_id,
            'kind': 'fact_studio',
            'stage': 'planned',
            'base_commit_id': cid,
            'user_hint': str(hint or '').strip(),
            'pool_ids': selected_ids,
            'pool_items': pool_snaps,
            'plan': {'groups': groups, 'prune': prune, 'keep_separate': keep_sep},
            'consolidated': [],
            'applied_fact_ids': [],
            'archived_fact_ids': [],
            'applied_commit_id': None,
            'updated_at': now_ts,
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'fact_studio', 'draft', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put(payload)), node_text(self.tree.put(draft)), now_ts),
            )
        return draft

    def update_plan(
        self,
        job_id: str,
        *,
        groups: list[dict] | None = None,
        prune: list[dict] | None = None,
        keep_separate: list[dict] | None = None,
    ) -> dict:
        _, draft = self._load_draft(job_id, require_draft=True)
        pool_items = draft.get('pool_items') or []
        facts_by_id = {it['id']: it for it in pool_items}
        pool_order = [it['id'] for it in pool_items]
        cur_plan = draft.get('plan') or {}
        clean_groups, clean_prune, clean_keep = self._normalize_plan(
            groups if groups is not None else (cur_plan.get('groups') or []),
            prune if prune is not None else (cur_plan.get('prune') or []),
            keep_separate if keep_separate is not None else (cur_plan.get('keep_separate') or []),
            facts_by_id,
            pool_order,
        )
        draft['plan'] = {'groups': clean_groups, 'prune': clean_prune, 'keep_separate': clean_keep}
        if draft.get('stage') in ('synthesized', 'audited'):
            draft['stage'] = 'planned'
            draft['consolidated'] = []
        return self._save_draft(job_id, draft)

    # -------------------- Step 2: Synthesizer --------------------

    def run_synthesize(self, job_id: str) -> dict:
        """Step 2 (Synthesizer): write consolidated fact blocks with anchors and epistemically safe known_by/versions."""
        _, draft = self._load_draft(job_id, require_draft=True)
        facts_by_id = {it['id']: it for it in (draft.get('pool_items') or [])}
        plan_groups = [g for g in ((draft.get('plan') or {}).get('groups') or []) if g.get('selected', True)]
        if not plan_groups:
            # Allow skipping straight to audit/apply if user only wants to prune noise
            draft['consolidated'] = []
            draft['stage'] = 'synthesized'
            return self._save_draft(job_id, draft)

        pname = self.pipeline.campaign.protagonist.name
        batch_input = []
        for g in plan_groups:
            src_facts = [facts_by_id[fid] for fid in (g.get('fact_ids') or []) if fid in facts_by_id]
            if len(src_facts) < 2:
                continue
            batch_input.append({
                'group_id': g['group_id'],
                'suggested_title': g['title'],
                'rationale': g.get('rationale', ''),
                'common_knowers': g.get('common_knowers') or [],
                'union_knowers': g.get('union_knowers') or [],
                'all_public': bool(g.get('all_public')),
                'mixed_knowers': bool(g.get('mixed_knowers')),
                'source_facts': src_facts,
            })

        sys_prompt = (
            f'Ты редактор-синтезатор досье протагониста ({pname}) в RPG-кампании (Шаг 2 из 3).\n'
            'Для каждой группы из `groups` объедини `source_facts` в ОДИН ёмкий, точный тематический факт-блок.\n'
            'СТРОГИЕ ПРАВИЛА:\n'
            '1. НЕ теряй конкретные имена, прозвища, числа, географию, клятвы, шрамы и важные связи — вынеси ключевые опоры в `anchors` (3–6 коротких пунктов) и включи суть в `truth` (2–5 плотных предложений).\n'
            '2. ЭПИСТЕМИЧЕСКАЯ БЕЗОПАСНОСТЬ (КРИТИЧНО!):\n'
            '   - Поле `known_by` — ТОЛЬКО actor_id из `union_knowers`, которые знают ПОЛНУЮ суть объединённого блока! НИКОГДА не добавляй новых NPC.\n'
            '   - Если `mixed_knowers == true` (одни NPC знают все факты группы, а другие — только часть), в `known_by` ставь тех, кто знает полную суть (обычно `common_knowers`), а для остальных ОБЯЗАТЕЛЬНО добавь запись в `versions` (`kind="partial"` или `"half"`, `heard_by=[...]`, `text="что именно знает этот круг"`), чтобы они НЕ забыли то, что реально знают, и НЕ узнали чужой тайны!\n'
            '   - Сохрани ВСЕ реальные искажённые/частичные `versions` (полуправду/ложь) из `source_facts`!\n'
            '3. `public` может быть `true` ТОЛЬКО если `all_public == true`.\n'
            'Верни строго JSON:\n'
            '{"consolidated": [{"group_id": str, "title": str, "truth": str, "anchors": [str], '
            '"public": bool, "known_by": [str], "versions": [{"kind": "half"|"partial"|"lie", "text": str, "heard_by": [str]}]}]}.'
        )
        resp = self.pipeline.dispatch_llm(
            'review',
            {
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': json.dumps({'protagonist': pname, 'groups': batch_input}, ensure_ascii=False)},
                ],
                'temperature': 0.2,
            },
            purpose='Студия фактов — Шаг 2: Синтезатор блоков',
        )
        parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
        by_gid = {
            str(it.get('group_id') or '').strip(): it
            for it in (parsed.get('consolidated') or [])
            if isinstance(it, dict) and str(it.get('group_id') or '').strip()
        }

        consolidated: list[dict] = []
        for g in plan_groups:
            gid = g['group_id']
            fids = [fid for fid in (g.get('fact_ids') or []) if fid in facts_by_id]
            if len(fids) < 2:
                continue
            metrics = self._group_metrics(fids, facts_by_id)
            allowed_kb = set(metrics['union_knowers'])
            allowed_ver = allowed_kb | set(metrics['version_hearers'])
            llm_it = by_gid.get(gid) or {}

            # Fallback if LLM missed a group
            if llm_it.get('truth'):
                title = str(llm_it.get('title') or g['title']).strip()[:160]
                truth = str(llm_it.get('truth') or '').strip()
                anchors = _clean_str_list(llm_it.get('anchors') or [])[:8]
                # Enforce strict epistemic upper bound on known_by
                raw_kb = _clean_str_list(llm_it.get('known_by') or [])
                safe_kb = [a for a in raw_kb if a in allowed_kb]
                if not safe_kb and metrics['common_knowers']:
                    safe_kb = list(metrics['common_knowers'])
                safe_vers = _normalize_versions(llm_it.get('versions') or [], allowed_actors=allowed_ver)
                # Ensure no existing source versions are accidentally dropped
                existing_vers = [v for fid in fids for v in (facts_by_id[fid].get('versions') or [])]
                if existing_vers and not safe_vers:
                    safe_vers = _normalize_versions(existing_vers, allowed_actors=allowed_ver)
                is_pub = bool(llm_it.get('public')) and metrics['all_public']
            else:
                title = g['title']
                truth = ' '.join(facts_by_id[fid]['truth'] for fid in fids)[:1200]
                anchors = [facts_by_id[fid]['title'] for fid in fids][:6]
                safe_kb = list(metrics['common_knowers'])
                existing_vers = [v for fid in fids for v in (facts_by_id[fid].get('versions') or [])]
                safe_vers = _normalize_versions(existing_vers, allowed_actors=allowed_ver)
                is_pub = metrics['all_public']

            # Compute dropped knowers warning (someone in union_knowers neither in known_by nor in versions)
            covered_actors = set(safe_kb) | {a for v in safe_vers for a in (v.get('heard_by') or [])}
            uncovered_knowers = sorted(allowed_kb - covered_actors) if not is_pub else []

            consolidated.append({
                'group_id': gid,
                'selected': True,
                'fact_ids': fids,
                'title': title,
                'truth': truth,
                'anchors': anchors,
                'public': is_pub,
                'known_by': safe_kb,
                'versions': safe_vers,
                'common_knowers': metrics['common_knowers'],
                'union_knowers': metrics['union_knowers'],
                'mixed_knowers': metrics['mixed_knowers'],
                'uncovered_knowers': uncovered_knowers,
                'audit': None,
            })

        draft['consolidated'] = consolidated
        draft['stage'] = 'synthesized'
        return self._save_draft(job_id, draft)

    # -------------------- Step 3: Loss & Epistemics Auditor --------------------

    def run_audit(self, job_id: str) -> dict:
        """Step 3 (Independent Auditor): verify consolidated blocks AND prune candidates for losses and epistemic leaks."""
        _, draft = self._load_draft(job_id, require_draft=True)
        facts_by_id = {it['id']: it for it in (draft.get('pool_items') or [])}
        cons = draft.get('consolidated') or []
        prune = (draft.get('plan') or {}).get('prune') or []
        active_cons = [c for c in cons if c.get('selected', True)]
        active_prune = [p for p in prune if p.get('selected', True)]

        if not active_cons and not active_prune:
            raise ValueError('Нет выбранных блоков или кандидатов в архив для аудита.')

        pname = self.pipeline.campaign.protagonist.name
        audit_payload = {
            'protagonist': pname,
            'consolidated_blocks': [
                {
                    'group_id': c['group_id'],
                    'proposed': {
                        'title': c['title'],
                        'truth': c['truth'],
                        'anchors': c.get('anchors') or [],
                        'public': bool(c.get('public')),
                        'known_by': c.get('known_by') or [],
                        'versions': c.get('versions') or [],
                    },
                    'union_knowers': c.get('union_knowers') or [],
                    'uncovered_knowers': c.get('uncovered_knowers') or [],
                    'source_facts': [facts_by_id[fid] for fid in c.get('fact_ids') or [] if fid in facts_by_id],
                }
                for c in active_cons
            ],
            'prune_candidates': [
                {
                    'fact_id': p['fact_id'],
                    'reason': p.get('reason', ''),
                    'fact': facts_by_id[p['fact_id']],
                }
                for p in active_prune
                if p['fact_id'] in facts_by_id
            ],
        }

        sys_prompt = (
            f'Ты независимый строгий аудитор потерь и эпистемики фактов о протагонисте ({pname}) (Шаг 3 из 3).\n'
            'Проверь два списка:\n'
            'A) `consolidated_blocks` — сравни каждый `proposed` блок со всеми его `source_facts`:\n'
            '   1. Потери (`missing_details`): пропали ли важные имена, числа, прозвища, клятвы, шрамы, убежища, связи?\n'
            '   2. Эпистемика (`epistemic_issues`):\n'
            '      - НЕ попал ли в `known_by` кто-то, кто НЕ знал секретную часть блока?\n'
            '      - НЕ потерялся ли кто-то из `uncovered_knowers` (знал часть фактов, но не попал ни в `known_by`, ни в `versions`)?\n'
            '      - Сохранены ли важные `versions` (полуправда/ложь)?\n'
            '   3. Вердикт: `"ok"` (всё чисто), `"warn"` (мелкие замечания), `"fix_needed"` (есть потеря или утечка знаний — обязательно заполни `suggested_truth`, `suggested_anchors`, `suggested_known_by` строго из `union_knowers`, `suggested_versions`).\n'
            'B) `prune_candidates` — проверь каждый факт, предложенный в архив:\n'
            '   - `"ok"` (действительно шум/дубль, безопасно убрать в архив),\n'
            '   - `"warn"` (спорный, лучше проверить игроку),\n'
            '   - `"keep_recommended"` (ВАЖНЫЙ факт о герое или тайне — НЕ стоит убирать в архив!).\n'
            'Верни строго JSON:\n'
            '{"group_audits": [{"group_id": str, "verdict": "ok"|"warn"|"fix_needed", "note": str, '
            '"missing_details": [str], "epistemic_issues": [str], "suggested_truth": str, '
            '"suggested_anchors": [str], "suggested_known_by": [str], '
            '"suggested_versions": [{"kind": str, "text": str, "heard_by": [str]}]}], '
            '"prune_audits": [{"fact_id": str, "verdict": "ok"|"warn"|"keep_recommended", "note": str}]}.'
        )
        resp = self.pipeline.dispatch_llm(
            'review',
            {
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': json.dumps(audit_payload, ensure_ascii=False)},
                ],
                'temperature': 0.1,
            },
            purpose='Студия фактов — Шаг 3: Аудитор потерь и эпистемики',
        )
        parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
        ga_map = {
            str(a.get('group_id') or '').strip(): a
            for a in (parsed.get('group_audits') or [])
            if isinstance(a, dict) and str(a.get('group_id') or '').strip()
        }
        pa_map = {
            str(a.get('fact_id') or '').strip(): a
            for a in (parsed.get('prune_audits') or [])
            if isinstance(a, dict) and str(a.get('fact_id') or '').strip()
        }

        for c in cons:
            if not c.get('selected', True):
                continue
            raw_a = ga_map.get(c['group_id']) or {}
            verdict = str(raw_a.get('verdict') or 'ok').strip().lower()
            if verdict not in ('ok', 'warn', 'fix_needed'):
                verdict = 'warn'
            allowed_kb = set(c.get('union_knowers') or [])
            fids = c.get('fact_ids') or []
            allowed_ver = allowed_kb | {
                a for fid in fids if fid in facts_by_id
                for v in (facts_by_id[fid].get('versions') or []) for a in (v.get('heard_by') or [])
            }
            sug_kb = [a for a in _clean_str_list(raw_a.get('suggested_known_by') or []) if a in allowed_kb]
            sug_vers = _normalize_versions(raw_a.get('suggested_versions') or [], allowed_actors=allowed_ver)
            c['audit'] = {
                'verdict': verdict,
                'note': str(raw_a.get('note') or '').strip()[:500],
                'missing_details': _clean_str_list(raw_a.get('missing_details') or [])[:8],
                'epistemic_issues': _clean_str_list(raw_a.get('epistemic_issues') or [])[:8],
                'suggested_truth': str(raw_a.get('suggested_truth') or '').strip(),
                'suggested_anchors': _clean_str_list(raw_a.get('suggested_anchors') or [])[:8],
                'suggested_known_by': sug_kb,
                'suggested_versions': sug_vers,
            }

        for p in prune:
            if not p.get('selected', True):
                continue
            raw_p = pa_map.get(p['fact_id']) or {}
            verdict = str(raw_p.get('verdict') or 'ok').strip().lower()
            if verdict not in ('ok', 'warn', 'keep_recommended'):
                verdict = 'warn'
            p['audit'] = {
                'verdict': verdict,
                'note': str(raw_p.get('note') or '').strip()[:400],
            }

        draft['stage'] = 'audited'
        return self._save_draft(job_id, draft)

    # -------------------- Manual Edits & Apply Audit Suggestion --------------------

    def update_group(
        self,
        job_id: str,
        group_id: str,
        *,
        selected: bool | None = None,
        title: str | None = None,
        truth: str | None = None,
        anchors: list[str] | None = None,
        public: bool | None = None,
        known_by: list[str] | None = None,
        versions: list[dict] | None = None,
    ) -> dict:
        _, draft = self._load_draft(job_id, require_draft=True)
        target = next((c for c in (draft.get('consolidated') or []) if c.get('group_id') == group_id), None)
        if target is None:
            raise KeyError(f'Блок {group_id!r} не найден в черновике.')
        if selected is not None:
            target['selected'] = bool(selected)
        if title is not None and str(title).strip():
            target['title'] = str(title).strip()[:160]
        if truth is not None and str(truth).strip():
            target['truth'] = str(truth).strip()
        if anchors is not None:
            target['anchors'] = _clean_str_list(anchors)[:8]
        if public is not None:
            target['public'] = bool(public)
        if known_by is not None:
            target['known_by'] = _clean_str_list(known_by)
        if versions is not None:
            target['versions'] = _normalize_versions(versions)
        covered = set(target.get('known_by') or []) | {
            a for v in (target.get('versions') or []) for a in (v.get('heard_by') or [])
        }
        target['uncovered_knowers'] = (
            [] if target.get('public') else sorted(set(target.get('union_knowers') or []) - covered)
        )
        return self._save_draft(job_id, draft)

    def update_prune(self, job_id: str, fact_id: str, *, selected: bool) -> dict:
        _, draft = self._load_draft(job_id, require_draft=True)
        target = next((p for p in ((draft.get('plan') or {}).get('prune') or []) if p.get('fact_id') == fact_id), None)
        if target is None:
            raise KeyError(f'Кандидат в архив {fact_id!r} не найден.')
        target['selected'] = bool(selected)
        return self._save_draft(job_id, draft)

    def apply_audit_suggestion(self, job_id: str, *, target_type: str, target_id: str) -> dict:
        _, draft = self._load_draft(job_id, require_draft=True)
        if target_type == 'prune':
            target = next((p for p in ((draft.get('plan') or {}).get('prune') or []) if p.get('fact_id') == target_id), None)
            if target is None:
                raise KeyError(f'Кандидат {target_id!r} не найден.')
            audit = target.get('audit') or {}
            if audit.get('verdict') == 'keep_recommended':
                target['selected'] = False
                audit['applied'] = True
            return self._save_draft(job_id, draft)

        target = next((c for c in (draft.get('consolidated') or []) if c.get('group_id') == target_id), None)
        if target is None:
            raise KeyError(f'Блок {target_id!r} не найден.')
        audit = target.get('audit') or {}
        if audit.get('suggested_truth'):
            target['truth'] = audit['suggested_truth']
        if audit.get('suggested_anchors'):
            target['anchors'] = list(audit['suggested_anchors'])
        if audit.get('suggested_known_by'):
            target['known_by'] = list(audit['suggested_known_by'])
        if audit.get('suggested_versions'):
            target['versions'] = deepcopy(audit['suggested_versions'])
        covered = set(target.get('known_by') or []) | {
            a for v in (target.get('versions') or []) for a in (v.get('heard_by') or [])
        }
        target['uncovered_knowers'] = (
            [] if target.get('public') else sorted(set(target.get('union_knowers') or []) - covered)
        )
        audit['verdict'] = 'ok'
        audit['applied'] = True
        return self._save_draft(job_id, draft)

    # -------------------- Step 4: Atomic Apply & Lossless Unfold --------------------

    def apply_job(self, job_id: str, *, expected_commit: int | None = None) -> dict:
        _, draft = self._load_draft(job_id, require_draft=True)
        if draft.get('stage') not in ('synthesized', 'audited'):
            raise RuntimeError('Сначала выполни Шаг 2 (Синтез), прежде чем применять черновик.')

        chosen_cons = [c for c in (draft.get('consolidated') or []) if c.get('selected', True)]
        chosen_prune = [p for p in ((draft.get('plan') or {}).get('prune') or []) if p.get('selected', True)]
        if not chosen_cons and not chosen_prune:
            raise ValueError('Не выбрано ни одного блока или факта для применения.')

        created_ids: list[str] = []
        archived_ids: list[str] = []
        now_ts = utc_now()

        def mutate(state: dict) -> None:
            items = state.setdefault('knowledge', {}).setdefault('items', {})
            touched: set[str] = set()

            for c in chosen_cons:
                fids = [fid for fid in (c.get('fact_ids') or []) if fid in items and _is_active_pc_fact(items[fid])]
                if len(fids) < 2:
                    continue
                if touched & set(fids):
                    raise RuntimeError('CONFLICT: Часть фактов уже обработана другой группой.')
                touched.update(fids)
                new_fid = f'fact:fg_{uuid.uuid4().hex[:8]}'
                backup = {fid: deepcopy(items[fid]) for fid in fids}
                # Preserve told logs from source facts for traceability
                merged_told = []
                for fid in fids:
                    for t in (items[fid].get('told') or []):
                        if isinstance(t, dict):
                            merged_told.append(deepcopy(t))

                is_pub = bool(c.get('public'))
                new_rec = {
                    'id': new_fid,
                    'source_domain': 'protagonist_facts',
                    'title': str(c['title']).strip(),
                    'truth': str(c['truth']).strip(),
                    'anchors': list(c.get('anchors') or []),
                    'public': is_pub,
                    'visibility': 'public' if is_pub else 'restricted',
                    'known_by': _clean_str_list(c.get('known_by') or []),
                    'versions': _normalize_versions(c.get('versions') or []),
                    'told': merged_told,
                    'status': 'active',
                    'retired': False,
                    'origin': 'fact_studio',
                    'is_consolidated': True,
                    'studio_job_id': job_id,
                    'folded_fact_ids': fids,
                    'folded_facts_backup': backup,
                    'created_at': now_ts,
                    'updated_at': now_ts,
                }
                items[new_fid] = new_rec
                created_ids.append(new_fid)
                for fid in fids:
                    orig = dict(items[fid])
                    orig['status'] = 'archived'
                    orig['retired'] = True
                    orig['folded_into'] = new_fid
                    orig['archived_by_job'] = job_id
                    orig['updated_at'] = now_ts
                    items[fid] = orig
                    archived_ids.append(fid)

            for p in chosen_prune:
                fid = p.get('fact_id')
                if not fid or fid in touched or fid not in items or not _is_active_pc_fact(items[fid]):
                    continue
                touched.add(fid)
                orig = dict(items[fid])
                orig['status'] = 'archived'
                orig['retired'] = True
                orig['archived_reason'] = str(p.get('reason') or '').strip()
                orig['archived_by_job'] = job_id
                orig['updated_at'] = now_ts
                items[fid] = orig
                archived_ids.append(fid)

        new_cid = write_commit(
            self.db,
            self.tree,
            mutate,
            origin=f'fact_studio:apply:{job_id}',
            expected=expected_commit,
            lock=self.pipeline.db_lock,
        )
        draft['stage'] = 'applied'
        draft['applied_fact_ids'] = created_ids
        draft['archived_fact_ids'] = archived_ids
        draft['applied_commit_id'] = new_cid
        draft['updated_at'] = utc_now()
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=?, output_node=? "
                "WHERE id=? AND kind='fact_studio'",
                (new_cid, node_text(self.tree.put(draft)), job_id),
            )
        return {
            'commit_id': new_cid,
            'created_fact_ids': created_ids,
            'archived_fact_ids': archived_ids,
        }

    def unfold_fact(self, fact_id: str) -> dict:
        """Losslessly unfold a consolidated fact block OR restore an archived/pruned fact."""
        fid = str(fact_id or '').strip()
        if not fid:
            raise ValueError('fact_id is required.')
        restored: list[str] = []
        now_ts = utc_now()

        def mutate(state: dict) -> None:
            items = state.setdefault('knowledge', {}).setdefault('items', {})
            rec = items.get(fid)
            if not isinstance(rec, dict) or rec.get('source_domain') != 'protagonist_facts':
                raise KeyError(f'Факт {fid!r} не найден.')

            if rec.get('is_consolidated'):
                backup = rec.get('folded_facts_backup') or {}
                fids = list(rec.get('folded_fact_ids') or backup.keys())
                for orig_id in fids:
                    if isinstance(backup.get(orig_id), dict):
                        snap = deepcopy(backup[orig_id])
                        snap['status'] = 'active'
                        snap['retired'] = False
                        snap.pop('folded_into', None)
                        snap['updated_at'] = now_ts
                        items[orig_id] = snap
                        restored.append(orig_id)
                    elif isinstance(items.get(orig_id), dict):
                        orig = dict(items[orig_id])
                        orig['status'] = 'active'
                        orig['retired'] = False
                        orig.pop('folded_into', None)
                        orig['updated_at'] = now_ts
                        items[orig_id] = orig
                        restored.append(orig_id)
                items.pop(fid, None)
            else:
                orig = dict(rec)
                orig['status'] = 'active'
                orig['retired'] = False
                orig.pop('folded_into', None)
                orig.pop('archived_reason', None)
                orig['updated_at'] = now_ts
                items[fid] = orig
                restored.append(fid)

        new_cid = write_commit(
            self.db,
            self.tree,
            mutate,
            origin=f'fact_studio:unfold:{fid}',
            lock=self.pipeline.db_lock,
        )
        return {'commit_id': new_cid, 'unfolded_id': fid, 'restored_ids': restored}
