"""LLM Story Screenwriter with Draft + Dry-Run Graph Validation.

Supports 2-stage authoring (`skeleton` -> `detail`), 1-step `build`, `revise`, and `close`
tasks over a storyline, grounded in live campaign memory (cast dossiers, relationships,
lives, active conflicts, recent events, locations, and campaign premise).

Never mutates live memory directly: every LLM-proposed operation (`add`, `change`, `cancel`,
`outcome`, `chronicle`) is dry-run against a deep copy of memory_state through `validate_graph`,
annotated with `ok`, `error`, and `before` diff, and stored in `storyline_drafts` for selective
checkbox acceptance (`take_draft`) or rejection (`discard_draft`) in `/panel`.
"""
from copy import deepcopy
import json
import re
import uuid

from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import transaction
from ..world.conflicts import list_conflicts
from ..world.day_tick import game_day
from .session import detach_session
from ..world.living_world import list_bonds
from .model import (
    GraphValidationError,
    apply_node_status,
    ensure_story_graph,
    upsert_node,
)

SCREENWRITER_TASKS = frozenset({'skeleton', 'detail', 'build', 'revise', 'close'})


def _fold(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip().lower().replace('ё', 'е'))


def _parse_json(text: str) -> dict:
    raw = (text or '').strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        s, e = raw.find('{'), raw.rfind('}')
        if s != -1 and e > s:
            try:
                parsed = json.loads(raw[s:e + 1])
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                return {}
        return {}


def _resolve_actor_id(
    raw: str,
    cards: dict | None = None,
    sheets: dict | None = None,
    protagonist=None,
) -> str:
    val = str(raw or '').strip()
    if not val:
        return ''
    cards = cards or {}
    sheets = sheets or {}
    if val in cards or val in sheets:
        return val
    folded = _fold(val)
    if protagonist is not None:
        if folded == _fold(getattr(protagonist, 'id', '')):
            return protagonist.id
        for nm in protagonist.all_names():
            if _fold(nm) == folded:
                return protagonist.id
    for cid, cd in cards.items():
        if _fold(cid) == folded:
            return cid
        if not isinstance(cd, dict):
            continue
        if _fold(str(cd.get('name') or '')) == folded:
            return cid
        for al in (cd.get('aliases') or []):
            if _fold(str(al or '')) == folded:
                return cid
    for sid, sh in sheets.items():
        if _fold(sid) == folded:
            return sid
        if isinstance(sh, dict) and _fold(str(sh.get('name') or '')) == folded:
            return sid
    return val


def _normalize_participants(
    raw_list,
    *,
    cards: dict | None = None,
    sheets: dict | None = None,
    protagonist=None,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in (raw_list or []):
        aid = _resolve_actor_id(str(item or ''), cards, sheets, protagonist)
        if aid and aid not in seen:
            seen.add(aid)
            out.append(aid)
    return out


def _first_sentence(text: str, limit: int = 160) -> str:
    clean = re.sub(r'\s+', ' ', (text or '').strip())
    if not clean:
        return ''
    m = re.match(r'^(.+?[.!?])(?:\s|$)', clean)
    sent = m.group(1) if m else clean
    return sent[:limit]


def _extract_life_focus(life_rec) -> str:
    if isinstance(life_rec, str):
        return life_rec.strip()[:240]
    if not isinstance(life_rec, dict):
        return ''
    parts = []
    now_txt = str(life_rec.get('now') or life_rec.get('text') or '').strip()
    next_txt = str(life_rec.get('next') or '').strip()
    if now_txt:
        parts.append(now_txt)
    if next_txt and next_txt != now_txt:
        parts.append(f'Дальше: {next_txt}')
    return ' '.join(parts)[:240]


def _apply_single_op(
    state: dict,
    line_id: str,
    op: dict,
    *,
    clock_date: str = '',
    cards: dict | None = None,
    protagonist=None,
) -> dict:
    """Execute one screenwriter op against `state`; raises GraphValidationError on violation."""
    graph = ensure_story_graph(state)
    sheets = (state.get('characters') or {}).get('sheets') or {}
    kind = str(op.get('op') or '').strip().lower()
    if kind == 'add':
        node_data = dict(op.get('node') or {})
        node_data['line_id'] = line_id
        # Only the operator or an accepted clock effect may arm a launch.
        node_data.update(armed=False, status='prepared', completed_at='', outcome='',
                         activation_id='', snoozed_until_day='')
        if 'participants' in node_data and (cards or sheets or protagonist is not None):
            node_data['participants'] = _normalize_participants(
                node_data.get('participants'),
                cards=cards,
                sheets=sheets,
                protagonist=protagonist,
            )
        nid = str(node_data.get('id') or '').strip()
        if nid and nid in graph['nodes']:
            raise GraphValidationError(f'Node {nid!r} already exists.')
        created = upsert_node(state, node_data)
        return {'op': 'add', 'node_id': created['id'], 'after': created}

    if kind == 'change':
        nid = str(op.get('node_id') or '').strip()
        if nid not in graph['nodes']:
            raise GraphValidationError(f'Node {nid!r} not found.')
        existing = graph['nodes'][nid]
        if existing.get('status') in ('completed', 'cancelled'):
            raise GraphValidationError(f'Cannot edit closed node {nid!r}.')
        before = deepcopy(existing)
        patch = dict(op.get('patch') or {})
        patch.pop('armed', None)
        if 'participants' in patch and (cards or sheets or protagonist is not None):
            patch['participants'] = _normalize_participants(
                patch.get('participants'),
                cards=cards,
                sheets=sheets,
                protagonist=protagonist,
            )
        patch['id'] = nid
        patch['line_id'] = existing.get('line_id') or line_id
        updated = upsert_node(state, patch)
        return {'op': 'change', 'node_id': nid, 'before': before, 'after': updated}

    if kind == 'cancel':
        nid = str(op.get('node_id') or '').strip()
        if nid not in graph['nodes']:
            raise GraphValidationError(f'Node {nid!r} not found.')
        existing = graph['nodes'][nid]
        if existing.get('status') == 'completed':
            raise GraphValidationError(f'Cannot cancel completed node {nid!r}.')
        updated = apply_node_status(state, nid, 'cancelled', progress=str(op.get('reason') or ''))
        return {'op': 'cancel', 'node_id': nid, 'after': updated}

    if kind == 'outcome':
        nid = str(op.get('node_id') or '').strip()
        updated = apply_node_status(
            state,
            nid,
            'completed',
            outcome=str(op.get('outcome') or ''),
            completed_at=clock_date,
            progress=str(op.get('note') or ''),
        )
        return {'op': 'outcome', 'node_id': nid, 'after': updated}

    if kind == 'chronicle':
        text = str(op.get('text') or '').strip()
        if not text:
            raise GraphValidationError('Chronicle text is empty.')
        line = graph['lines'].get(line_id)
        if line is None:
            raise GraphValidationError(f'Line {line_id!r} not found.')
        line.setdefault('chronicle', []).append({'text': text, 'date': clock_date, 'source': 'screenwriter'})
        line['chronicle'] = line['chronicle'][-30:]
        return {'op': 'chronicle', 'line_id': line_id, 'text': text}

    raise GraphValidationError(f'Unsupported screenwriter op {kind!r}.')


def _system_prompt(task: str) -> str:
    common = (
        'Ты сценарист интерактивной ролевой кампании (RPG). Верни строго JSON без пояснений вне JSON:\n'
        '{"summary": str, "ops": [ ... ]}.\n\n'
        'Допустимые операции:\n'
        '- {"op":"add","node":{"id":str,"kind":"scene"|"plot"|"support","title":str,"premise":str,'
        '"beats":[str],"boundaries":str,"participants":[str],'
        '"requires":[{"id":str,"outcome":str}],"outcomes":[{"id":str,"label":str}]}}\n'
        '- {"op":"change","node_id":str,"patch":{...}}\n'
        '- {"op":"cancel","node_id":str,"reason":str}\n'
        '- {"op":"outcome","node_id":str,"outcome":str,"note":str}\n'
        '- {"op":"chronicle","text":str}\n\n'
        'НЕЗЫБЛЕМЫЕ ПРАВИЛА:\n'
        '1. СИТУАЦИИ, А НЕ РЕЛЬСЫ: описывай обстановку, давление мира, мотивы NPC, улики и развилки. '
        'НИКОГДА не предписывай, что решит, скажет, почувствует или выберет протагонист! '
        'Не пиши в premise или beats «Протагонист соглашается / вмешивается / убеждает».\n'
        '2. ГРАНИЦЫ АГЕНТНОСТИ (`boundaries`): для каждой сюжетной сцены обязательно пиши чёткие красные линии '
        '— что ведущему запрещено решать за игрока и какие реакции NPC остаются открытыми.\n'
        '3. КАНОН И ПЕРСОНАЖИ: опирайся на `campaign_premise`, `cast_dossiers`, `cast_directory`, `active_conflicts` и `recent_events`. '
        'В `participants` используй ТОЛЬКО канонические `id` из `cast_dossiers`/`cast_directory` (и `protagonist.id`). '
        'НИКОГДА не выдумывай дубли существующих персонажей по их титулу/роли и не переиначивай имена (строго как в `name`). '
        'Соблюдай пол и статус персонажей из их досье.\n'
        '4. ТИПЫ УЗЛОВ (`kind`): для сюжетных сцен используй `"scene"`. '
        'Тип `"support"` — ТОЛЬКО для личных сцен сближения/поддержки с союзником (НИКОГДА для врагов, злодеев или справочных заметок). '
        'Не создавай пустой обёрточный узел `kind:"plot"`, если сама линейка уже описывает сюжетную ветку.\n'
        '5. РАЗВИЛКИ И ГРАФ: у поворотных узлов задавай 2–3 осмысленных исхода в `outcomes` (`id` в snake_case, понятный `label`). '
        'В `requires` ссылайся на `id` предыдущего узла (с `outcome:""` если узел открывается при любом исходе, или с точным `id` исхода для ветвления). '
        'Никаких циклов и ссылок на несуществующие узлы.\n'
    )

    if task == 'skeleton':
        return common + (
            '\nЗАДАЧА (ШАГ 1 — СКЕЛЕТ СЦЕН И РАЗВИЛОК):\n'
            '- Построй компактный, ветвящийся скелет линейки из 4–6 узлов `kind: "scene"` '
            '(если `existing_nodes` не пуст — учитывай их и не дублируй существующие `id`).\n'
            '- Обязательно заложи минимум одну настоящую развилку (разные `outcomes`, ведущие к разным последствиям или сценам).\n'
            '- В каждом узле заполни: `id`, `kind: "scene"`, `title`, краткий ситуационный `premise` (2–3 предложения, без решений протагониста), '
            '`participants` (реальные ID), `requires`, `outcomes` (2–3 исхода у переломных сцен), `boundaries` (1–2 красные линии агентности).\n'
            '- Поле `beats` на Шаге 1 оставь ПУСТЫМ (`[]`) — детальные биты мы проработаем на Шаге 2 после утверждения скелета пользователем.\n'
        )
    if task == 'detail':
        return common + (
            '\nЗАДАЧА (ШАГ 2 — ПРОРАБОТКА БИТОВ И ГРАНИЦ):\n'
            '- Посмотри на открытые узлы в `existing_nodes` (в первую очередь те, где `beats` пустой или короткий, либо пустые `boundaries`).\n'
            '- Для каждого такого узла верни операцию `{"op":"change","node_id":"...","patch":{...}}`.\n'
            '- В `patch` заполни:\n'
            '  * `premise`: сочная, конкретная постановка ситуации с опорой на отношения, конфликты и прошлые события (БЕЗ решений игрока),\n'
            '  * `beats`: 3–4 конкретных ситуационных бита (внешние стимулы, действия и давление NPC, улики, смена обстановки; '
            'НИКОГДА не прописывай выбор или реплики протагониста!),\n'
            '  * `boundaries`: конкретные границы агентности для ведущего,\n'
            '  * при необходимости уточни `participants` и `outcomes` (не удаляя id исходов, на которые уже ссылаются другие узлы).\n'
            '- НЕ добавляй новых узлов на Шаге 2, если пользователь прямо не попросил об этом в `hint`.\n'
        )
    if task == 'revise':
        return common + (
            '\nЗАДАЧА (ПЕРЕСТРОЙКА ПО СЫГРАННОМУ):\n'
            '- Сверь `existing_nodes` с `recent_events`, `active_conflicts` и `hint`.\n'
            '- Закрытые узлы (`completed`/`cancelled`) не изменяй. '
            'Если какой-то открытый узел уже отыгран — закрой его через `outcome` и/или добавь `chronicle`; '
            'если ветка потеряла актуальность — `cancel`; оставшиеся открытые узлы обнови через `change` или добавь новые (`add`).\n'
        )
    if task == 'close':
        return common + (
            '\nЗАДАЧА (ПОДВЕДЕНИЕ ИТОГА):\n'
            '- Закрой завершённые узлы (`outcome`), отмени несостоявшиеся открытые ветки (`cancel`) '
            'и добавь 1–2 лаконичные записи в хронику (`chronicle`), фиксирующие реальные последствия сыгранного.\n'
        )
    # Default: `build` (1-step full build)
    return common + (
        '\nЗАДАЧА (ПОЛНАЯ СБОРКА ЗА 1 ШАГ):\n'
        '- Построй 4–6 узлов `kind: "scene"` с ветвлением (`outcomes` + `requires`), '
        'заполнив в каждом ситуационный `premise`, 3–4 ситуационных `beats` (без предписания выбора протагониста), '
        'чёткие `boundaries` и канонических `participants`.\n'
    )


class StoryScreenwriter:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view

    def _build_world_context(
        self,
        state: dict,
        cards: dict,
        line: dict,
        line_nodes: list[dict],
        *,
        clock_date: str,
        recent_events: list[dict],
    ) -> dict:
        camp = self.pipeline.campaign
        pid = camp.protagonist.id
        sheets = (state.get('characters') or {}).get('sheets') or {}
        beliefs = state.get('beliefs') or {}
        ws = state.get('world_state') or {}
        lives = ws.get('lives') or {}
        present = list((state.get('scene') or {}).get('present') or [])

        # Collect focus actors: line.people + participants already on existing nodes
        focus_ids: list[str] = []
        raw_focus = list(line.get('people') or [])
        for n in line_nodes:
            raw_focus.extend(n.get('participants') or [])
        for raw_a in raw_focus:
            aid = _resolve_actor_id(str(raw_a or ''), cards, sheets, camp.protagonist)
            if aid and aid != pid and aid not in focus_ids:
                focus_ids.append(aid)

        # Build detailed dossiers for focus actors
        cast_dossiers: list[dict] = []
        for aid in focus_ids[:16]:
            cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
            sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
            raw_profile = str(cd.get('profile') or '').strip()
            paras = [p.strip() for p in raw_profile.split('\n\n') if p.strip()]
            profile_excerpt = '\n'.join(paras[:2])[:460] if paras else str(sh.get('summary') or '')[:260]
            grp_key = str(cd.get('group') or '').strip()
            grp_label = camp.factions.get(grp_key, grp_key) if grp_key else ''
            rels_map = sh.get('relationships') if isinstance(sh.get('relationships'), dict) else {}
            r_ent = rels_map.get(pid)
            rel_from_map = str(r_ent.get('text') if isinstance(r_ent, dict) else r_ent or '').strip()
            rel_txt = (rel_from_map or str(sh.get('relationship') or '').strip())[:360]
            goal_txt = str(sh.get('current_goal') or sh.get('goal') or sh.get('goals') or '').strip()[:220]
            life_txt = _extract_life_focus(lives.get(aid))
            entry = {
                'id': aid,
                'name': str(cd.get('name') or sh.get('name') or aid),
                'group': grp_label,
                'profile': profile_excerpt,
            }
            if rel_txt:
                entry['relationship_to_protagonist'] = rel_txt
            if goal_txt:
                entry['current_goal'] = goal_txt
            if life_txt:
                entry['life_focus'] = life_txt
            cast_dossiers.append(entry)

        # Compact directory of other known campaign characters so LLM never invents fake IDs/aliases
        other_candidates = [
            aid for aid in (set(cards.keys()) | set(sheets.keys()))
            if aid and aid != pid and aid not in focus_ids
        ]
        present_set = set(present)
        other_candidates.sort(
            key=lambda a: (
                0 if a in present_set else 1,
                -(len(beliefs.get(a) or {}) if isinstance(beliefs.get(a), dict) else 0),
                a,
            )
        )
        cast_directory: dict[str, str] = {}
        for aid in other_candidates[:50]:
            cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
            sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
            name = str(cd.get('name') or sh.get('name') or aid)
            grp_key = str(cd.get('group') or '').strip()
            grp_label = camp.factions.get(grp_key, grp_key) if grp_key else ''
            brief = _first_sentence(str(cd.get('profile') or sh.get('summary') or ''), limit=130)
            parts = [name]
            if grp_label:
                parts.append(f'({grp_label})')
            desc = ' '.join(parts)
            if brief:
                desc = f'{desc} — {brief}'
            cast_directory[aid] = desc

        # Active/cooling pairwise conflicts relevant to the line's people (or top active overall)
        all_conflicts = [
            c for c in list_conflicts(state, current_day=clock_date, leap_years=camp.calendar.leap_years)
            if c.get('effective_status') in ('active', 'cooling')
        ]
        focus_set = set(focus_ids) | {pid}
        rel_conflicts = [
            c for c in all_conflicts
            if (c.get('actor_a') in focus_set and c.get('actor_b') in focus_set)
            or (c.get('actor_a') in set(focus_ids) or c.get('actor_b') in set(focus_ids))
        ]
        if not rel_conflicts:
            rel_conflicts = all_conflicts[:6]
        active_conflicts = [
            {
                'actor_a': c.get('actor_a'),
                'actor_b': c.get('actor_b'),
                'severity': c.get('severity'),
                'status': c.get('effective_status'),
                'summary': str(c.get('summary') or '')[:200],
            }
            for c in rel_conflicts[:10]
        ]

        # Relevant NPC<->NPC bonds
        bonds_raw = list_bonds(state)
        fset_npc = set(focus_ids)
        rel_bonds = [
            b for b in bonds_raw
            if b.get('actor_a') in fset_npc and b.get('actor_b') in fset_npc
        ]
        if len(rel_bonds) < 6 and fset_npc:
            for b in bonds_raw:
                if b not in rel_bonds and (b.get('actor_a') in fset_npc or b.get('actor_b') in fset_npc):
                    rel_bonds.append(b)
                if len(rel_bonds) >= 8:
                    break
        relevant_bonds = [
            {
                'actor_a': b.get('actor_a'),
                'actor_b': b.get('actor_b'),
                'tone': b.get('tone'),
                'note': str(b.get('note') or '')[:180],
            }
            for b in rel_bonds[:8]
        ]

        # Known locations
        loc_cat = ws.get('location_catalog')
        known_locations: list[str] = []
        if isinstance(loc_cat, dict):
            for k, v in list(loc_cat.items())[:30]:
                if isinstance(v, dict) and v.get('name'):
                    known_locations.append(str(v['name']))
                elif isinstance(k, str) and k.strip():
                    known_locations.append(k.strip())
        elif isinstance(loc_cat, list):
            for item in loc_cat[:30]:
                if isinstance(item, dict) and item.get('name'):
                    known_locations.append(str(item['name']))
                elif isinstance(item, str) and item.strip():
                    known_locations.append(item.strip())

        # Protagonist compact block
        pc_status = ws.get('pc_status') if isinstance(ws.get('pc_status'), dict) else {}
        pc_block: dict = {
            'id': pid,
            'name': camp.protagonist.name,
        }
        if camp.protagonist.role_title:
            pc_block['role'] = camp.protagonist.role_title
        clean_pc_status = {k: str(v)[:160] for k, v in pc_status.items() if str(v or '').strip()}
        if clean_pc_status:
            pc_block['status'] = clean_pc_status

        # Other storylines (to avoid overlap)
        graph = ensure_story_graph(state)
        other_lines = [
            {'id': lid, 'title': l.get('title', ''), 'status': l.get('status', '')}
            for lid, l in (graph.get('lines') or {}).items()
            if lid != line.get('id') and l.get('status') != 'done'
        ][:12]

        formatted_events = [
            {
                'date': str(e.get('date') or e.get('game_date') or e.get('game_date_end') or '')[:10],
                'text': str(e.get('text') or '')[:260],
                'witnesses': list(e.get('witnesses') or e.get('known_by') or [])[:6],
            }
            for e in recent_events[-15:]
            if str(e.get('text') or '').strip()
        ]

        return {
            'campaign_premise': list(camp.premise),
            'public_world': str(camp.public_world or '')[:900],
            'current_date': clock_date or camp.calendar.default_date,
            'protagonist': pc_block,
            'cast_dossiers': cast_dossiers,
            'cast_directory': cast_directory,
            'active_conflicts': active_conflicts,
            'relevant_bonds': relevant_bonds,
            'recent_events': formatted_events,
            'known_locations': known_locations,
            'other_lines': other_lines,
        }

    def dry_run_draft(
        self,
        state: dict,
        line_id: str,
        raw_reply: dict,
        *,
        clock_date: str = '',
        cards: dict | None = None,
    ) -> dict:
        """Dry-run every LLM-proposed op on a deep copy of state and annotate ok/error + diffs."""
        trial = deepcopy(state)
        summary = str(raw_reply.get('summary') or '').strip()
        ops = list(raw_reply.get('ops') or raw_reply.get('nodes') or [])[:16]
        evaluated = []
        protagonist = getattr(self.pipeline, 'campaign', None)
        prot_cfg = protagonist.protagonist if protagonist is not None else None
        for idx, op in enumerate(ops):
            if not isinstance(op, dict):
                evaluated.append({'index': idx, 'op': op, 'ok': False, 'error': 'Operation must be an object.'})
                continue
            snap = deepcopy(trial)
            try:
                res = _apply_single_op(
                    trial,
                    line_id,
                    op,
                    clock_date=clock_date,
                    cards=cards,
                    protagonist=prot_cfg,
                )
                evaluated.append({'index': idx, 'raw': op, 'ok': True, 'error': '', 'result': res})
            except Exception as exc:
                trial = snap
                evaluated.append({'index': idx, 'raw': op, 'ok': False, 'error': str(exc)})
        return {'summary': summary, 'ops': evaluated}

    def generate_draft(
        self,
        *,
        line_id: str,
        task: str = 'skeleton',
        hint: str = '',
        scene_context: dict | None = None,
    ) -> dict:
        """Run the LLM screenwriter for `skeleton` | `detail` | `build` | `revise` | `close`."""
        clean_task = str(task or 'skeleton').strip().lower()
        if clean_task not in SCREENWRITER_TASKS:
            clean_task = 'build'

        with self.pipeline.db_lock:
            base_commit = active_commit(self.db)
            state = self.view.state(base_commit)
            state_cards = (state.get('characters') or {}).get('cards')
            cards = {**(state_cards if isinstance(state_cards, dict) else {}), **self.view.cards(base_commit)}
            mem_events = [e for e in self.view.events(base_commit) if isinstance(e, dict) and e.get('kind') != 'commitment']
            ep_map = state.get('episodes')
            state_eps = [e for e in (ep_map.values() if isinstance(ep_map, dict) else []) if isinstance(e, dict) and not e.get('retired')]
            recent_events = (mem_events + state_eps)[-15:]
            graph = ensure_story_graph(state)
            if line_id not in graph['lines']:
                raise KeyError(f'Storyline {line_id!r} not found.')
            line = graph['lines'][line_id]
            line_nodes = [n for n in graph['nodes'].values() if n.get('line_id') == line_id]
            clock_date = game_day(self.pipeline, base_commit, state)

        draft_id = f'sw_{uuid.uuid4().hex[:10]}'
        now = utc_now()
        route = self.pipeline.presets.route_for('screenwriter')
        with transaction(self.db, lock=self.pipeline.db_lock):
            self.db.execute(
                'INSERT INTO storyline_drafts(id, line_id, task, status, route, base_commit, started_at) '
                "VALUES(?, ?, ?, 'running', ?, ?, ?)",
                (draft_id, line_id, clean_task, route.name, base_commit, now),
            )

        try:
            world_ctx = self._build_world_context(
                state,
                cards,
                line,
                line_nodes,
                clock_date=clock_date,
                recent_events=recent_events,
            )
            prompt_payload = {
                'task': clean_task,
                'hint': str(hint or '').strip(),
                'line': line,
                'existing_nodes': line_nodes,
                'scene_context': scene_context or {},
                **world_ctx,
            }
            body = {
                'messages': [
                    {'role': 'system', 'content': _system_prompt(clean_task)},
                    {'role': 'user', 'content': json.dumps(prompt_payload, ensure_ascii=False)},
                ],
                'temperature': 0.35,
            }
            from ..connector.transport import extract_assistant_content
            resp = self.pipeline.dispatch_llm('screenwriter', body, purpose=f'Сценарист графа ({clean_task})')
            raw_reply = _parse_json(extract_assistant_content(resp))
            evaluated = self.dry_run_draft(state, line_id, raw_reply, clock_date=clock_date, cards=cards)

            with transaction(self.db, lock=self.pipeline.db_lock):
                self.db.execute(
                    "UPDATE storyline_drafts SET status='ready', finished_at=?, draft=? WHERE id=?",
                    (utc_now(), json.dumps(evaluated, ensure_ascii=False), draft_id),
                )
            return {'id': draft_id, 'line_id': line_id, 'task': clean_task, 'status': 'ready', 'draft': evaluated}
        except Exception as exc:
            with transaction(self.db, lock=self.pipeline.db_lock):
                self.db.execute(
                    "UPDATE storyline_drafts SET status='failed', finished_at=?, error=? WHERE id=?",
                    (utc_now(), str(exc)[:500], draft_id),
                )
            raise

    def take_draft(self, draft_id: str, *, picks: list[int] | None = None) -> int:
        """Apply chosen op indices from a ready draft in one atomic memory commit."""
        with self.pipeline.db_lock:
            row = self.db.execute(
                'SELECT line_id, status, draft FROM storyline_drafts WHERE id=?',
                (draft_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f'Draft {draft_id!r} not found.')
            line_id, status, draft_json = row
            if status != 'ready':
                raise RuntimeError(f'Draft {draft_id!r} is {status!r}, expected ready.')
            draft = json.loads(draft_json or '{}')
            cid = active_commit(self.db)
            st_cur = self.view.state(cid) if cid is not None else {}
            st_cards = (st_cur.get('characters') or {}).get('cards')
            cards = {**(st_cards if isinstance(st_cards, dict) else {}), **(self.view.cards(cid) if cid is not None else {})}

        ops = draft.get('ops') or []
        chosen_indices = picks if picks is not None else [o['index'] for o in ops if o.get('ok')]
        chosen_set = set(int(i) for i in chosen_indices)
        prot_cfg = self.pipeline.campaign.protagonist
        closed = set()

        def mutate(state: dict):
            clock_date = game_day(self.pipeline, active_commit(self.db), state)
            for item in ops:
                if item.get('index') in chosen_set and item.get('raw'):
                    result = _apply_single_op(
                        state,
                        line_id,
                        item['raw'],
                        clock_date=clock_date,
                        cards=cards,
                        protagonist=prot_cfg,
                    )
                    if result['op'] in ('outcome', 'cancel'):
                        closed.add(result['node_id'])

        def after(new_cid: int):
            if closed:
                detach_session(self.db, closed)
            self.db.execute(
                "UPDATE storyline_drafts SET status='taken', taken=? WHERE id=?",
                (json.dumps(sorted(chosen_set)), draft_id),
            )

        return write_commit(self.db, self.tree, mutate, origin=f'screenwriter:{draft_id}', after=after, lock=self.pipeline.db_lock)

    def discard_draft(self, draft_id: str) -> bool:
        """Mark a draft as discarded so it no longer appears in active drafts."""
        with transaction(self.db, lock=self.pipeline.db_lock):
            cur = self.db.execute(
                "UPDATE storyline_drafts SET status='discarded', finished_at=COALESCE(finished_at, ?) WHERE id=?",
                (utc_now(), draft_id),
            )
            return cur.rowcount > 0

    def list_drafts(self, *, line_id: str | None = None, limit: int = 15, include_discarded: bool = False) -> list[dict]:
        with self.pipeline.db_lock:
            conds = []
            params: list = []
            if line_id:
                conds.append('line_id=?')
                params.append(line_id)
            if not include_discarded:
                conds.append("status != 'discarded'")
            where = f"WHERE {' AND '.join(conds)}" if conds else ''
            params.append(limit)
            rows = self.db.execute(
                'SELECT id, line_id, task, status, route, started_at, finished_at, draft, error '
                f'FROM storyline_drafts {where} ORDER BY started_at DESC LIMIT ?',
                tuple(params),
            ).fetchall()
            return [
                {
                    'id': r[0],
                    'line_id': r[1],
                    'task': r[2],
                    'status': r[3],
                    'route': r[4],
                    'started_at': r[5],
                    'finished_at': r[6],
                    'draft': json.loads(r[7]) if r[7] else None,
                    'error': r[8],
                }
                for r in rows
            ]
