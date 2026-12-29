"""PromptV2: Clean, deduplicated, budget-safe context assembly for Connector Neon.

Fixes over Connector_Evo's 2,506-line `prompt_v1.py`:
- Zero hardcoded protagonist/setting strings (everything comes from CampaignConfig).
- One concise `[NEON-RULES:1]` block instead of 10+ repeated Russian meta-rules.
- `spotlight=True` by default when >= 3 NPCs are present (focuses full dossiers on named/recent
  interlocutors, summarizes background cast cleanly).
- Graceful progressive budget degradation instead of raising ContextBudgetError and crashing turns.
- Zero double-injection (no duplicate `residue` section).
"""
from dataclasses import dataclass, field
from functools import partial
import re
from ..observe.cache import stable_hash

from .preflight import run_preflight
from ..names import _compile_name_patterns
from ..memory.address import address_block
from ..world.lore import select_lore
from ..world.inner_voices import render_inner_voices_for_writer, select_inner_voices
from ..world.keepsakes import actor_names, select_keepsakes
from ..world.wardrobe import format_gear_summary, get_actor_visual
from ..campaign.schema import CampaignConfig
from ..director.ensemble import ScenePacket
from ..world.calendar import (
    agenda_lines,
    clock_summary,
    days_between,
    has_custom_months,
    render_calendar_months_rule,
)
from ..world.clocks import render_clocks_lines, unread_mail_line
from ..world.living_world import render_offscreen_for_scene, render_reputation_lines, render_scene_bonds
from ..world.pacing import normalize_ego, render_pacing_block
from ..world.quests import render_quests_for_writer, sanitize_quests_for_trace, select_scene_quests
from ..world.rumors import render_rumors_for_writer, select_scene_rumors
from .retrieval import is_readable, memory_access
from .selector import episode_excerpt, format_episode_for_prompt, rank_with_selector, recent_context

DEFAULT_MAX_CHARS = 80_000


def smart_clip(text: str, limit: int) -> str:
    """Trim text cleanly at a sentence or word boundary (never mid-word)."""
    s = str(text or '').strip()
    if len(s) <= limit:
        return s
    head = s[:limit].rstrip()
    # Try last sentence terminator (. ! ? …) in the back 45% of the window
    min_pos = int(limit * 0.55)
    best = -1
    for ch in ('.', '!', '?', '…'):
        pos = head.rfind(ch)
        if pos >= min_pos and pos > best:
            best = pos
    if best != -1:
        return head[:best + 1].strip()
    # Otherwise break on last space
    sp = head.rfind(' ')
    if sp >= min_pos:
        return head[:sp].rstrip(' ,;:-—') + '…'
    return head + '…'


@dataclass
class AssembledPrompt:
    stable_block: str
    turn_block: str
    trace: dict = field(default_factory=dict)
    arbiter_block: str = ''
    address_block: str = ''


def _extract_protagonist_rel(sheet: dict, protagonist_id: str, day: str) -> str:
    rels_map = sheet.get('relationships') if isinstance(sheet.get('relationships'), dict) else {}
    raw_p = rels_map.get(protagonist_id)
    if isinstance(raw_p, dict):
        start = raw_p.get('available_from') or ''
        if isinstance(start, dict):
            start = start.get('date') or ''
        if start and str(start)[:10] > day[:10]:
            return ''
        main_rel = str(raw_p.get('text') or raw_p.get('summary') or '').strip()
    elif isinstance(raw_p, str):
        main_rel = raw_p.strip()
    else:
        main_rel = ''
    short_rel = str(sheet.get('relationship') or sheet.get('attitude') or '').strip()
    if main_rel and short_rel and short_rel not in main_rel and main_rel not in short_rel:
        return f'{main_rel} (недавняя заметка: {short_rel})'
    return main_rel or short_rel


def find_mentioned_offscene_actors(
    *,
    cards: dict[str, dict],
    sheets: dict[str, dict],
    baselines: dict[str, dict],
    present_set: set[str],
    protagonist_id: str,
    player_action: str,
    history: list[dict],
    factions: dict[str, str],
    max_actors: int = 6,
) -> tuple[list[str], list[str]]:
    """Find characters mentioned in the current action or last 2 turns who are NOT in the scene.

    Returns (actor_ids, formatted_spoiler_free_lines). Never exposes director_notes or secrets.
    """
    buckets: list[str] = [str(player_action or '')]
    for h in reversed((history or [])[-2:]):
        if isinstance(h, dict):
            chunk = str(h.get('player_input') or '') + '\n' + str(h.get('story') or '')[-1600:]
            buckets.append(chunk)
        elif isinstance(h, str):
            buckets.append(h[-1600:])

    if not any(b.strip() for b in buckets):
        return [], []

    skip = set(present_set) | {protagonist_id}
    all_ids = sorted((set(cards.keys()) | set(sheets.keys())) - skip)
    hits: list[tuple[int, int, str]] = []  # (bucket_idx, match_pos, actor_id)

    for aid in all_ids:
        card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        terms: list[str] = []
        for cand in (card.get('name'), sheet.get('name')):
            if isinstance(cand, str) and cand.strip():
                terms.append(cand.strip())
        for al in (card.get('aliases') or []):
            if isinstance(al, str) and al.strip():
                terms.append(al.strip())
        if not terms and len(aid) >= 4:
            terms.append(aid)
        pats = _compile_name_patterns(terms)
        if not pats:
            continue

        found_bucket = -1
        found_pos = 10**9
        for b_idx, b_txt in enumerate(buckets):
            if not b_txt:
                continue
            for pat in pats:
                m = pat.search(b_txt)
                if m:
                    found_bucket = b_idx
                    found_pos = min(found_pos, m.start())
            if found_bucket != -1:
                break
        if found_bucket != -1:
            hits.append((found_bucket, found_pos, aid))

    hits.sort(key=lambda x: (x[0], x[1], x[2]))
    picked_ids: list[str] = []
    lines: list[str] = []

    for _, _, aid in hits[:max_actors]:
        card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        base = baselines.get(aid) if isinstance(baselines.get(aid), dict) else {}
        name = str(card.get('name') or sheet.get('name') or aid).strip()
        grp_raw = str(card.get('group') or card.get('faction') or sheet.get('faction') or '').strip()
        grp_lbl = factions.get(grp_raw, '') if grp_raw else ''

        # Public first paragraph of card.profile ONLY (never director_notes or development)
        raw_profile = str(card.get('profile') or '').strip()
        first_para = raw_profile.split('\n\n')[0].strip() if raw_profile else ''
        summary = first_para or str(sheet.get('summary') or base.get('character') or '').strip()
        brief = smart_clip(summary, 240)

        header = f'{name} ({grp_lbl})' if grp_lbl else name
        lines.append(f'- {header}: {brief}' if brief else f'- {header}')
        picked_ids.append(aid)

    return picked_ids, lines


def _build_actor_patterns(cards: dict, sheets: dict, protagonist_id: str) -> dict[str, list]:
    """Compile inflected name regexes for all known NPCs (excluding protagonist)."""
    out: dict[str, list] = {}
    all_ids = set(cards.keys()) | set(sheets.keys())
    for aid in all_ids:
        if not aid or aid == protagonist_id:
            continue
        cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        terms = [
            str(x).strip()
            for x in (cd.get('name'), cd.get('short_name'), sh.get('name'), *(cd.get('aliases') or ()))
            if str(x or '').strip()
        ]
        if terms:
            pats = _compile_name_patterns(terms)
            if pats:
                out[aid] = pats
    return out


def _mentioned_npcs(text: str, actor_patterns: dict[str, list]) -> set[str]:
    if not text or not actor_patterns:
        return set()
    return {aid for aid, pats in actor_patterns.items() if any(p.search(text) for p in pats)}


_COMMITMENT_STOPWORDS = frozenset({
    'догов', 'обеща', 'пригл', 'вмест', 'потом', 'завт', 'завтр', 'сегод', 'чтобы',
    'также', 'нужно', 'должн', 'будет', 'может', 'свои', 'своих', 'своег', 'своей',
})


def _player_mentions_commitment(player_action: str, text: str, actor_names_lower: set[str]) -> bool:
    """Require >=2 substantive (non-name) stem overlaps so merely naming an NPC never drags all their secrets."""
    if not player_action:
        return False
    p_toks = {
        m.group(0).lower().replace('ё', 'е')[:5]
        for m in re.finditer(r'[a-zа-яё0-9]{4,}', player_action)
    } - actor_names_lower - _COMMITMENT_STOPWORDS
    t_toks = {
        m.group(0).lower().replace('ё', 'е')[:5]
        for m in re.finditer(r'[a-zа-яё0-9]{4,}', text)
    } - actor_names_lower - _COMMITMENT_STOPWORDS
    return len(p_toks & t_toks) >= 2


class PromptV2:
    def __init__(
        self,
        campaign: CampaignConfig,
        *,
        max_chars: int = DEFAULT_MAX_CHARS,
        spotlight: bool = True,
        prose_mode: bool = False,
    ):
        self.campaign = campaign
        self.max_chars = max_chars
        self.spotlight = spotlight
        self.prose_mode = bool(prose_mode)

    def _rules_block(self) -> str:
        p = self.campaign.protagonist.name
        lines = [
            '[NEON-RULES:1]',
            f'- Не пиши за {p} реплики, мысли, согласие и невысказанные действия; оставь решение игроку.',
            '- Соблюдай границы знаний: NPC знают только то, что есть в их досье, убеждениях и доступных им эпизодах.',
            f'- Никакой телепатии: NPC реагируют ТОЛЬКО на внешние, наблюдаемые проявления {p} (сказанное вслух, тон, взгляд, мимику, позу, действия), а НЕ на его внутренние мысли, скрытые мотивы, оценки или пояснения игрока в player_input. Если {p} подумал о чём-то про себя — NPC этого не слышат и не угадывают дословно.',
            '- Сначала ответь на действие игрока, затем дай миру и NPC отреагировать естественно.',
            '- Поддерживай живой ансамбль: NPC имеют собственные мотивы, помнят недавние конфликты и могут общаться друг с другом.',
            f'- Присутствующие NPC — живые участники со своим голосом и точкой зрения, а не молчаливые статисты; при этом в большой компании (4+ NPC) не устраивай поочерёдный обход всех сразу — пусть с {p} напрямую взаимодействуют 1–3 уместных персонажа, а остальные заняты своими делами или общаются между собой.',
            f'- Не сглаживай углы в «розовый мир»: если между присутствующими NPC есть трение, соперничество, задетое самолюбие или неразрешённое прошлое, они могут сами подкалывать друг друга, спорить и устраивать живые ссоры на глазах {p} — без обязательного примирения в том же ходе.',
            f'- Без культа протагониста и «хора восхищённых комментаторов»: уважение к {p} НЕ равно подобострастию. НЕ превращай его обычные бытовые действия, зевок, паузу или шутку в «гениальный замысел» или «тонкий урок» и НЕ заставляй всех вокруг хором разбирать каждый его шаг.',
            f'- Децентрализация и живой скепсис: NPC имеют право не соглашаться с {p}, иронизировать, закатывать глаза, считать его выходку безрассудной или показушной, ворчать или вообще заниматься своими делами и спорить друг с другом без упоминания {p} — особенно когда {p} молчит, отступил в сторону или просто наблюдает.',
            '- Даты в памяти: слова «завтра/вчера/сегодня» внутри старых записей с датой [YYYY-MM-DD] относятся к дате ТОЙ записи, а НЕ к текущему дню (всегда сверяйся с блоком [ВРЕМЯ И КАЛЕНДАРЬ]).',
        ]
        if has_custom_months(self.campaign.calendar):
            lines.append(
                '- Календарь мира: в репликах персонажей и повествовании используй местные названия месяцев '
                'из блока [ВРЕМЯ И КАЛЕНДАРЬ], а не земные («июнь», «май» и т.п.).'
            )
        if not self.prose_mode:
            lines.append('- Сохраняй точную схему ответа AI Roguelite (`story`, `resolution`, `api`, `meta`).')
        for rule in self.campaign.rules[:5]:
            if self.prose_mode:
                low = str(rule or '').lower()
                if 'ai roguelite' in low and any(k in low for k in ('resolution', 'формат ответа', 'схему ответа')):
                    continue
            lines.append(f'- {rule}')
        return '\n'.join(lines)

    def _choose_spotlight(self, present: list[str], query: str, history: list[dict], cards: dict) -> tuple[list[str], list[str]]:
        if not self.spotlight or len(present) < 5:
            return present, []
        recent_text = (query or '').lower() + ' ' + ' '.join(
            str(h.get('story') or '')[-900:].lower() for h in history[-2:] if isinstance(h, dict)
        )
        focused: list[str] = []
        background: list[str] = []
        for actor_id in present:
            card = cards.get(actor_id) if isinstance(cards.get(actor_id), dict) else {}
            names = [actor_id.lower()]
            if card.get('name'):
                names.append(str(card['name']).lower())
            if any(n[:5] in recent_text for n in names if len(n) >= 3):
                focused.append(actor_id)
            else:
                background.append(actor_id)
        if not focused:
            return present[:4], present[4:]
        return focused, background

    def build(
        self,
        *,
        state: dict,
        cards: dict[str, dict],
        events: list[dict],
        packet: ScenePacket,
        player_action: str,
        history: list[dict],
        current_day: str = '',
        current_clock: str = '',
        turn_minutes: int | None = None,
        baseline_report: dict | None = None,
        semantic_scores: dict[int, float] | None = None,
        selector_mode: str = 'off',
        memory_selector=None,
        epistemic_boundary: str = '',
        lore_semantic=None,
        lore_selector=None,
    ) -> AssembledPrompt:
        protagonist_id = self.campaign.protagonist.id
        protagonist_name = self.campaign.protagonist.name
        present_set = set(packet.present_actors)

        # ---- Stable block (cache-friendly prefix) ----
        stable_parts: list[str] = [self._rules_block()]
        if self.campaign.public_world:
            stable_parts.append(f'[МИР]\n{self.campaign.public_world}')
        if self.campaign.premise:
            stable_parts.append('[РАМКА КАМПАНИИ]\n' + '\n'.join(f'- {x}' for x in self.campaign.premise))

        # Protagonist status (appearance, outfit, wounds/limits)
        psheet = (state.get('characters') or {}).get('protagonist_sheet') or {}
        pc_vis = get_actor_visual(state, protagonist_id, protagonist_id=protagonist_id)
        pc_lines = []
        has_outfit = False
        for fld, lbl in (('appearance', 'Внешность'), ('outfit', 'Одежда'), ('wounds', 'Здоровье и раны')):
            if fld == 'outfit' and pc_vis.get('active_outfit'):
                ao = pc_vis['active_outfit']
                has_outfit = True
                pc_lines.append(f"- Одежда ({ao['name']}): {smart_clip(ao['text'], 500)}")
                continue
            val = psheet.get(fld)
            txt = str(val.get('text') if isinstance(val, dict) else (val or '')).strip()
            if txt:
                vis = ''
                if fld == 'wounds' and isinstance(val, dict) and not val.get('scene_visible', True):
                    vis = ' [скрыто под одеждой]'
                if fld == 'outfit':
                    has_outfit = True
                pc_lines.append(f'- {lbl}{vis}: {txt[:400]}')
        ab_val = psheet.get('abilities')
        ab_txt = str(ab_val.get('text') if isinstance(ab_val, dict) else (ab_val or '')).strip()
        if ab_txt:
            pc_lines.append(f'- Способности, навыки и слабости: {smart_clip(ab_txt, 1600)}')
        pc_gear_str = ''
        if pc_vis['gear']:
            pc_gear_str = format_gear_summary(pc_vis['gear'], include_hidden=True)
            if pc_gear_str:
                pc_lines.append(f'- Снаряжение и оружие при себе: {smart_clip(pc_gear_str, 700)}')
            else:
                pc_lines.append(
                    '- Снаряжение и оружие при себе: сейчас без оружия и дополнительного снаряжения '
                    '(не приписывай снятое оружие, броню или цепь).'
                )
        if pc_lines:
            if has_outfit:
                pc_lines.append(
                    '- ПРИОРИТЕТ ОДЕЖДЫ И АКСЕССУАРОВ: текущая одежда выше главнее статичного описания персонажа; '
                    'если герой раздет, спит, в постели или купается — НЕ приписывай ему дефолтный мундир, доспехи '
                    'или снятые аксессуары (включая цепь на запястье), если он сам не надел их в сцене.'
                )
            stable_parts.append(f'[СОСТОЯНИЕ ПРОТАГОНИСТА ({protagonist_name})]\n' + '\n'.join(pc_lines))

        # Campaign Contract & Storyteller Ego
        ws = state.get('world_state') or {}
        stable_parts.append(render_pacing_block(ws.get('contract'), ws.get('ego')))

        focused, background = self._choose_spotlight(packet.present_actors, player_action, history, cards)
        sheets = (state.get('characters') or {}).get('sheets') or {}
        baselines = (state.get('characters') or {}).get('baselines') or {}
        beliefs_root = state.get('beliefs') or {}

        char_lines: list[str] = []
        for actor_id in focused:
            card = cards.get(actor_id) if isinstance(cards.get(actor_id), dict) else {}
            sheet = sheets.get(actor_id) if isinstance(sheets.get(actor_id), dict) else {}
            base = baselines.get(actor_id) if isinstance(baselines.get(actor_id), dict) else {}
            name = str(card.get('name') or sheet.get('name') or actor_id)
            if base.get('enabled'):
                char_lines.append(f'- **{name}** ({actor_id}) [авторская основа]:')
                if base.get('character'):
                    char_lines.append(f'  * Характер: {smart_clip(str(base["character"]), 2200)}')
                if base.get('speech'):
                    char_lines.append(f'  * Манера речи: {smart_clip(str(base["speech"]), 1800)}')
                if base.get('background'):
                    char_lines.append(f'  * Предыстория: {smart_clip(str(base["background"]), 1800)}')
            else:
                summary = str(sheet.get('summary') or card.get('profile') or card.get('summary') or card.get('description') or '').strip()
                char_lines.append(f'- **{name}** ({actor_id}): {smart_clip(summary, 1800)}')
            vis = get_actor_visual(state, actor_id)
            if vis['enabled']:
                if vis['appearance']:
                    char_lines.append(f"  * Внешность: {smart_clip(vis['appearance'], 900)}")
                if vis['active_outfit']:
                    ao = vis['active_outfit']
                    char_lines.append(f"  * Текущий наряд ({ao['name']}): {smart_clip(ao['text'], 700)}")
            if vis['gear']:
                g_str = format_gear_summary(vis['gear'], include_hidden=True)
                if g_str:
                    char_lines.append(f'  * Снаряжение и оружие: {smart_clip(g_str, 500)}')
                else:
                    char_lines.append('  * Снаряжение и оружие: сейчас без оружия и дополнительного снаряжения.')
            rel = _extract_protagonist_rel(sheet, protagonist_id, current_day)
            if rel:
                char_lines.append(f'  * Отношение к {protagonist_name}: {smart_clip(rel, 2000)}')
            cgoal = str(sheet.get('current_goal') or '').strip()
            if cgoal:
                char_lines.append(f'  * Долгосрочная цель: {smart_clip(cgoal, 420)}')

            # Active beliefs for focused actor (filtered by available_from)
            actor_beliefs = beliefs_root.get(actor_id) or {}
            if isinstance(actor_beliefs, dict):
                active_b = [
                    b for b in actor_beliefs.values()
                    if isinstance(b, dict)
                    and b.get('status') in (None, 'active')
                    and (not b.get('available_from') or not current_day or str(b['available_from'])[:10] <= current_day[:10])
                ]
                active_b.sort(key=lambda b: str(b.get('updated_at') or ''))
                for b in active_b[-12:]:
                    char_lines.append(f'  * Убеждение: {smart_clip(str(b.get("text") or ""), 600)}')

        if background:
            char_lines.append('- На фоне в сцене также присутствуют (компактно):')
            for a in background:
                c_card = cards.get(a) if isinstance(cards.get(a), dict) else {}
                c_sheet = sheets.get(a) if isinstance(sheets.get(a), dict) else {}
                c_base = baselines.get(a) if isinstance(baselines.get(a), dict) else {}
                cname = str(c_card.get('name') or c_sheet.get('name') or a)
                brief_ch = smart_clip(str(c_base.get('character') or c_sheet.get('summary') or c_card.get('profile') or ''), 320)
                brief_rel = smart_clip(_extract_protagonist_rel(c_sheet, protagonist_id, current_day), 280)
                c_vis = get_actor_visual(state, a)
                parts = [f'  * **{cname}** ({a})']
                if brief_ch:
                    parts.append(brief_ch)
                if c_vis['enabled'] and c_vis['active_outfit']:
                    parts.append(f"Наряд: {c_vis['active_outfit']['name']}")
                if c_vis['equipped_gear']:
                    vis_g_names = [g['name'] for g in c_vis['equipped_gear'] if not g['hidden']]
                    if vis_g_names:
                        parts.append(f"Снаряжение: {', '.join(vis_g_names)[:120]}")
                if brief_rel:
                    parts.append(f'К {protagonist_name}: {brief_rel}')
                head = ': '.join(parts[:2])
                extra = ' | '.join(parts[2:])
                char_lines.append(f'{head} | {extra}' if extra else head)

        if char_lines:
            stable_parts.append('[ПРИСУТСТВУЮЩИЕ ПЕРСОНАЖИ]\n' + '\n'.join(char_lines))

        # ---- Turn block (dynamic per-turn memory & ensemble) ----
        sections: list[tuple[str, int, str]] = []  # (name, priority_lower_is_kept, text)

        # Priority 1: Ensemble scene packet + Time/Calendar context (always kept)
        time_lines = []
        schedule = (state.get('commitments') or {}).get('schedule') or {}
        anchor = schedule.get('week') if isinstance(schedule, dict) else None
        clk_info = clock_summary(current_clock or current_day, self.campaign.calendar, anchor=anchor)
        if clk_info.get('human'):
            t_part = f" {clk_info['time']}" if clk_info.get('time') else ''
            tod_part = f" — {clk_info['time_of_day']}" if clk_info.get('time_of_day') else ''
            time_lines.append(
                f"[ВРЕМЯ И КАЛЕНДАРЬ]\nСейчас: {clk_info['human']}{t_part}{tod_part} "
                f"(вчера: {clk_info['yesterday']}, завтра: {clk_info['tomorrow']})."
            )
            cal_rule = render_calendar_months_rule(self.campaign.calendar)
            if cal_rule:
                time_lines.append(cal_rule)
            ag = agenda_lines(schedule, clk_info['date'], self.campaign.calendar, max_lines=6)
            if ag:
                time_lines.append('Ближайшие события календаря:\n' + '\n'.join(ag))
        mail = unread_mail_line(state, self.campaign.protagonist, clk_info['date'])
        if mail:
            time_lines.append(mail)
        if turn_minutes is not None:
            time_lines.append(
                f'[NEON-SCENE-TIME:1]\nУложи события этого хода примерно в {int(turn_minutes)} мин., без скачков времени.'
            )
        if time_lines:
            sections.append(('calendar', 1, '\n'.join(time_lines)))

        sections.append(('ensemble', 1, packet.render_prompt_block(protagonist_name)))
        if epistemic_boundary and epistemic_boundary.strip():
            sections.append(('epistemic_boundary', 1, epistemic_boundary.strip()))

        lore = select_lore(
            state=state, campaign=self.campaign, cards=cards, present_actors=packet.present_actors,
            player_action=player_action, history=history, place_key=packet.place_key,
            scene_tags=packet.scene_tags, semantic=lore_semantic, selector=lore_selector,
        )
        if lore.text:
            sections.append(('lore', 2, lore.text))

        names = actor_names(self.campaign, state, cards)
        keepsakes = select_keepsakes(
            state, present_actors=packet.present_actors, protagonist_id=protagonist_id,
            place_key=packet.place_key, player_action=player_action, history=history,
            name_map=names,
        )
        if keepsakes.text:
            sections.append(('keepsakes', 2, keepsakes.text))

        # Priority 2: Mentioned off-scene characters (compact spoiler-free reference so writer never mixes factions/roles)
        mentioned_offscene_ids, mentioned_lines = find_mentioned_offscene_actors(
            cards=cards,
            sheets=sheets,
            baselines=baselines,
            present_set=present_set,
            protagonist_id=protagonist_id,
            player_action=player_action,
            history=history,
            factions=self.campaign.factions,
            max_actors=6,
        )
        if mentioned_lines:
            sections.append((
                'mentioned_offscene',
                2,
                '[УПОМЯНУТЫ В РАЗГОВОРЕ — НЕ В СЦЕНЕ (только справка, в сцену их не вводить)]\n'
                + '\n'.join(mentioned_lines),
            ))

        # Precompute actor name patterns & stems once for all epistemic gates
        actor_pats = _build_actor_patterns(cards, sheets, protagonist_id)
        actor_name_stems = {
            w.lower().replace('ё', 'е')[:5]
            for nm in names.values()
            for w in re.findall(r'[a-zа-яё0-9]{4,}', str(nm or ''))
        }

        # Priority 2: Epistemically filtered knowledge & protagonist facts (with relevance ranking & version clash detection!)
        k_lines: list[str] = []
        k_pc_only_lines: list[str] = []
        knowledge_hidden = 0
        pc_fact_scored: list[tuple[float, int, str]] = []
        action_stems = {
            w.lower().replace('ё', 'е')[:5]
            for w in re.findall(r'[a-zа-яё0-9]{4,}', str(player_action or ''))
        } - actor_name_stems
        recent_hist_text = ' '.join(
            str(h.get('story') or '')[-700:] for h in (history or [])[-2:] if isinstance(h, dict)
        )
        hist_stems = {
            w.lower().replace('ё', 'е')[:5]
            for w in re.findall(r'[a-zа-яё0-9]{4,}', recent_hist_text)
        } - actor_name_stems
        for idx_item, item in enumerate(((state.get('knowledge') or {}).get('items') or {}).values()):
            if not isinstance(item, dict):
                continue
            if item.get('source_domain') == 'protagonist_facts':
                if item.get('retired') or str(item.get('status') or 'active') in ('off', 'archived', 'retired'):
                    continue
                is_public_fact = bool(item.get('public')) or str(item.get('visibility') or '').lower() == 'public'
                known_present = (
                    list(packet.present_actors)
                    if is_public_fact
                    else [a for a in packet.present_actors if a in (item.get('known_by') or [])]
                )
                version_hits = []
                for v in (item.get('versions') or []):
                    if isinstance(v, dict):
                        who_v = [a for a in packet.present_actors if a in (v.get('heard_by') or [])]
                        if who_v:
                            version_hits.append((who_v, v))
                if known_present or version_hits:
                    has_clash = bool(len(version_hits) >= 2 or (known_present and version_hits))
                    clash = ' [КОНФЛИКТ ВЕРСИЙ В СЦЕНЕ!]' if has_clash else ''
                    title = str(item.get('title') or item.get('id') or '')
                    raw_truth = str(item.get('truth') or item.get('text') or '')
                    truth = smart_clip(raw_truth, 600)
                    parts = [f'- {title}{clash}:']
                    if known_present:
                        who_lbl = 'все' if is_public_fact else ', '.join(known_present)
                        parts.append(f'правду знают ({who_lbl}): {truth}')
                    for who_v, v in version_hits:
                        parts.append(f'версия ({", ".join(who_v)}): {smart_clip(str(v.get("text") or ""), 450)}')
                    line = ' '.join(parts)
                    # Score relevance to current turn so newer/topic-relevant facts aren't starved by dict insertion order
                    f_blob = f'{title} {raw_truth} ' + ' '.join(str(v.get('text') or '') for _, v in version_hits)
                    f_stems = {
                        w.lower().replace('ё', 'е')[:5]
                        for w in re.findall(r'[a-zа-яё0-9]{4,}', f_blob)
                    } - actor_name_stems
                    score = 0.0
                    if action_stems:
                        score += min(6.0, 2.0 * len(action_stems & f_stems))
                    if hist_stems:
                        score += min(3.2, 0.8 * len(hist_stems & f_stems))
                    if has_clash:
                        score += 2.5
                    if packet.present_actors:
                        covered = len(set(known_present) | {a for who_v, _ in version_hits for a in who_v})
                        score += 1.2 * (covered / max(1, len(packet.present_actors)))
                    if item.get('is_consolidated') or item.get('important'):
                        score += 0.6
                    pc_fact_scored.append((score, -idx_item, line))
            elif is_readable(item, present_actors=present_set, protagonist_id=protagonist_id, current_day=current_day):
                txt = str(item.get('text') or item.get('truth') or item.get('summary') or '').strip()
                if not txt:
                    continue
                owner = str(item.get('owner') or '').strip()
                raw_kb = {str(a).strip() for a in (item.get('known_by') or []) if str(a).strip()}
                npc_kb = raw_kb - {protagonist_id}
                vis = str(item.get('visibility') or '').strip().lower()
                is_secret = bool(item.get('secret')) or vis == 'secret' or item.get('source_domain') == 'secrets'
                text_npcs = _mentioned_npcs(txt, actor_pats) if (not owner and not npc_kb and is_secret) else set()
                related_npcs = ({owner} if owner and owner != protagonist_id else set()) | npc_kb | text_npcs

                if not present_set:
                    k_lines.append(f'- {smart_clip(txt, 600)}')
                elif (related_npcs & present_set):
                    known_here = sorted((({owner} if owner and owner != protagonist_id else set()) | npc_kb) & present_set)
                    if known_here:
                        who_lbl = ', '.join(names.get(a, a) for a in known_here)
                        k_lines.append(f'- [в курсе в сцене: {who_lbl}] {smart_clip(txt, 600)}')
                    else:
                        k_lines.append(f'- {smart_clip(txt, 600)}')
                elif vis == 'public' and not related_npcs:
                    k_lines.append(f'- {smart_clip(txt, 600)}')
                elif _player_mentions_commitment(player_action, txt, actor_name_stems):
                    k_pc_only_lines.append(f'- [только {protagonist_name}; присутствующие NPC не знают] {smart_clip(txt, 600)}')
                else:
                    knowledge_hidden += 1
        pc_fact_lines: list[str] = []
        if pc_fact_scored:
            pc_fact_scored.sort(reverse=True)
            pc_fact_lines = [line for _, _, line in pc_fact_scored[:8]]
            sections.append(('protagonist_facts', 2, f'[ФАКТЫ О {protagonist_name.upper()} И ВЕРСИИ]\n' + '\n'.join(pc_fact_lines)))
        k_blocks: list[str] = []
        if k_lines:
            k_blocks.append('[ЗНАНИЯ И СЕКРЕТЫ МИРА В ЭТОЙ СЦЕНЕ]\n' + '\n'.join(k_lines[:10]))
        if k_pc_only_lines:
            k_blocks.append(
                f'[ЛИЧНЫЕ СЕКРЕТЫ, ИЗВЕСТНЫЕ ТОЛЬКО {protagonist_name.upper()} — ПРИСУТСТВУЮЩИЕ NPC НЕ ЗНАЮТ]\n'
                + '\n'.join(k_pc_only_lines[:3])
            )
        if k_blocks:
            sections.append(('knowledge', 2, '\n\n'.join(k_blocks)))

        # Priority 2: World Clocks, NPC-to-NPC Bonds & Reputation
        clk_lines = render_clocks_lines(state)
        if clk_lines:
            sections.append(('world_clocks', 2, '[ЧАСЫ МИРА]\n' + '\n'.join(clk_lines[:6])))
        bond_lines = render_scene_bonds(state, packet.present_actors)
        if bond_lines:
            sections.append(('bonds', 2, '[ОТНОШЕНИЯ МЕЖДУ ПРИСУТСТВУЮЩИМИ NPC]\n' + '\n'.join(bond_lines)))
        inner_voices = select_inner_voices(state, cards, packet.present_actors)
        iv_text = render_inner_voices_for_writer(inner_voices, names, protagonist_name=protagonist_name)
        if iv_text:
            sections.append(('inner_voices', 2, iv_text))
        rep_lines = render_reputation_lines(state, protagonist_name)
        if rep_lines:
            sections.append(('reputation', 3, f'[РЕПУТАЦИЯ {protagonist_name.upper()} ПО КРУГАМ]\n' + '\n'.join(rep_lines)))
        off_lines = render_offscreen_for_scene(state, packet.present_actors, packet.place_key)
        if off_lines:
            sections.append(('offscreen', 2, '[ЗА КАДРОМ И СЛЕДЫ В ЛОКАЦИИ]\n' + '\n'.join(off_lines)))

        # Priority 3: Epistemically filtered scene rumors (dynamic turn_block only — NEVER stable_block or arbiter_block!)
        if isinstance(packet.rumors_diagnostics, dict):
            rumors_diag = packet.rumors_diagnostics
        else:
            ego = normalize_ego(ws.get('ego'))
            rumors_diag = select_scene_rumors(
                state,
                cards,
                present=packet.present_actors,
                player_text=player_action,
                recent_turns=history,
                context_tags=packet.scene_tags,
                current_day=current_day,
                place_key=packet.place_key,
                ego_rumors=ego['rumors'],
                calendar=self.campaign.calendar,
                protagonist_id=protagonist_id,
            )
        rumors_selected = [
            {k: v for k, v in r.items() if k not in ('note', 'truth')}
            for r in (rumors_diag.get('selected') or [])
            if isinstance(r, dict)
        ]
        rumors_skipped = [
            dict(s) for s in (rumors_diag.get('skipped') or []) if isinstance(s, dict)
        ]
        rumors_text = render_rumors_for_writer(rumors_selected, names)
        if rumors_text:
            sections.append(('rumors', 3, rumors_text))

        # Priority 2: Living Quests (dynamic turn_block ONLY — NEVER stable_block, NEVER arbiter_block, NEVER gm_truth!)
        armed_node_id = str((packet.active_node or {}).get('id') or '')
        quests_sel = select_scene_quests(
            state,
            cards,
            present=packet.present_actors,
            place_key=packet.place_key,
            player_text=player_action,
            recent_turns=history,
            armed_node_id=armed_node_id,
            protagonist_id=protagonist_id,
        )
        quests_text = render_quests_for_writer(
            quests_sel['selected'],
            names,
            protagonist_name=protagonist_name,
            armed_node_id=armed_node_id,
        )
        if quests_text:
            sections.append(('quests', 2, quests_text))

        # Priority 2: Epistemically filtered active commitments
        c_scene_lines: list[str] = []
        c_pc_only_lines: list[str] = []
        commitments_hidden = 0
        for item in ((state.get('commitments') or {}).get('items') or {}).values():
            if not isinstance(item, dict):
                continue
            if str(item.get('status') or 'open').lower() in ('completed', 'played', 'cancelled', 'expired', 'done', 'closed', 'fulfilled', 'resolved'):
                continue
            txt = str(item.get('text') or item.get('summary') or '').strip()
            if not txt:
                continue
            cm_date = str(item.get('date') or item.get('game_date') or item.get('created_day') or '').strip()[:10]
            cm_due = str(item.get('due') or item.get('deadline') or item.get('comes') or '').strip()[:10]
            when_parts: list[str] = []
            if cm_date:
                when_parts.append(f'от {cm_date}')
            eff_cm_day = str(current_day or current_clock or '').strip()[:10]
            if cm_due:
                if eff_cm_day and cm_due == eff_cm_day:
                    when_parts.append(f'срок: {cm_due} — СЕГОДНЯ')
                elif eff_cm_day and cm_due < eff_cm_day:
                    when_parts.append(f'срок: {cm_due} — ПРОСРОЧЕНО')
                else:
                    when_parts.append(f'срок: {cm_due}')
            when_lbl = f" ({'; '.join(when_parts)})" if when_parts else ''
            explicit_who = item.get('promised_to') or item.get('known_by')
            if isinstance(explicit_who, list) and explicit_who:
                cm_npcs = {str(a).strip() for a in explicit_who if str(a).strip() and str(a).strip() != protagonist_id}
            else:
                cm_npcs = _mentioned_npcs(txt, actor_pats)

            if not present_set:
                c_scene_lines.append(f'-{when_lbl} {smart_clip(txt, 500)}')
                continue

            known_here = sorted(cm_npcs & present_set)
            if known_here:
                who_lbl = ', '.join(names.get(a, a) for a in known_here)
                c_scene_lines.append(f'- [в курсе в сцене: {who_lbl}]{when_lbl} {smart_clip(txt, 500)}')
            elif not cm_npcs:
                c_pc_only_lines.append(f'- [только {protagonist_name}]{when_lbl} {smart_clip(txt, 500)}')
            elif _player_mentions_commitment(player_action, txt, actor_name_stems):
                c_pc_only_lines.append(f'- [только память {protagonist_name}; присутствующие NPC не знают]{when_lbl} {smart_clip(txt, 500)}')
            else:
                commitments_hidden += 1

        c_blocks: list[str] = []
        if c_scene_lines:
            c_blocks.append('[ОБЯЗАТЕЛЬСТВА И ПОСЛЕДСТВИЯ В ЭТОЙ СЦЕНЕ]\n' + '\n'.join(c_scene_lines[:8]))
        if c_pc_only_lines:
            c_blocks.append(
                f'[ЛИЧНЫЕ ОБЯЗАТЕЛЬСТВА ПРОТАГОНИСТА ({protagonist_name}) — ПРИСУТСТВУЮЩИЕ NPC ОБ ЭТОМ НЕ ЗНАЮТ, НЕ УПОМИНАТЬ ИХ УСТАМИ]\n'
                + '\n'.join(c_pc_only_lines[:4])
            )
        if c_blocks:
            sections.append(('commitments', 2, '\n\n'.join(c_blocks)))

        # Priority 3: Ranked episodes (with Evo 7/3-day half-life, 55% important floor, 20% cold cutoff)
        imp_raw = (state.get('episodes') or {}).get('important_memories') or []
        important_ids = set(imp_raw.keys()) if isinstance(imp_raw, dict) else set(imp_raw)
        addresses = address_block(sheets, packet.present_actors, names, protagonist_id)
        recent = recent_context(history)
        beat = packet.current_beat or {}
        hint = ' '.join([packet.place_key.split('->')[-1], str(beat.get('text') or '')[:400],
                         *[r['story'][-350:] for r in recent[-2:]]])
        selector = None
        if memory_selector and selector_mode in ('live', 'shadow'):
            context = dict(
                place=packet.place_key, clock=current_clock, protagonist=protagonist_name,
                names={aid: names.get(aid, aid) for aid in packet.present_actors},
                recent=recent, knowledge_boundary=epistemic_boundary,
                plan=dict(brief=smart_clip(packet.brief, 1000), current=smart_clip(beat.get('text'), 800),
                          completion=smart_clip(beat.get('completion'), 600)),
                motives=[dict(name=a['name'], goal=smart_clip(a.get('goal'), 350)) for a in packet.npc_agency[:10]],
                relationships=dict(bonds=bond_lines[:8], conflicts=packet.scene_conflicts[:6],
                                   to_player={aid: smart_clip(_extract_protagonist_rel(sheets.get(aid) or {}, protagonist_id, current_day), 600)
                                              for aid in packet.present_actors[:10]}),
            )
            selector = partial(memory_selector, context=context)
        ranked, xray, selector_trace = rank_with_selector(
            events,
            mode=selector_mode, selector=selector, scene_hint=hint,
            undo_calls=set((state.get('review_meta') or {}).get('undo_calls') or []),
            query=player_action,
            present_actors=present_set,
            protagonist_id=protagonist_id,
            current_day=current_day,
            stop_words=self.campaign.stop_words,
            important_ids=important_ids,
            leap_years=self.campaign.calendar.leap_years,
            limit=14 if background else 20,
            semantic_scores=semantic_scores,
        )
        ep_lines: list[str] = []
        ep_shared_lines: list[str] = []
        ep_pc_only_lines: list[str] = []
        pc_only_ep_hidden = 0
        pc_only_chars = 0
        if ranked:
            present_npc_names = ', '.join(names.get(a, a) for a in packet.present_actors)
            xray_by_id = {h.get('id'): h for h in (xray.get('selected') or []) if isinstance(h, dict)}
            for score, ev in ranked:
                d_start = str(ev.get('game_date') or ev.get('date') or '')[:10]
                d_end = str(ev.get('game_date_end') or ev.get('date') or d_start)[:10]
                if d_start and d_end and d_end != d_start:
                    ev_day = f'{d_start}..{d_end}'
                else:
                    ev_day = d_end or d_start
                prefix = f'[{ev_day}] ' if ev_day else ''
                visibility, known = memory_access(ev, present_set | {protagonist_id})
                raw_known = {str(a) for a in (ev.get('known_by') or []) if a}
                npc_known = [a for a in known if a != protagonist_id]
                raw_text = str(ev.get('text') or ev.get('summary') or '')
                text = format_episode_for_prompt(
                    ev, player_action, default_limit=900, arc_limit=1600, chapter_limit=2400,
                )

                if present_set and not npc_known:
                    if visibility == 'public' and not raw_known:
                        line = f'- {prefix}[публично] {text}'
                        ep_shared_lines.append(line)
                    else:
                        # Do NOT flood an NPC scene with 5KB of fresh off-scene protagonist memories
                        # (e.g. Hilda bedroom scenes when talking to Seteth & Jeralt). Only surface a
                        # PC-only memory if pinned, selector-picked, or directly touched by player_action.
                        hit = xray_by_id.get(ev.get('id')) or {}
                        is_relevant_pc = (
                            bool(ev.get('pinned'))
                            or bool(hit.get('selector_boost'))
                            or _player_mentions_commitment(player_action, raw_text, actor_name_stems)
                        )
                        who_absent = f'{present_npc_names} этого не знают' if present_npc_names else 'присутствующие NPC не знают'
                        pc_text = format_episode_for_prompt(
                            ev, player_action, default_limit=420, arc_limit=620, chapter_limit=760,
                        )
                        line = f'- {prefix}[только память {protagonist_name}; {who_absent}] {pc_text}'
                        if is_relevant_pc and len(ep_pc_only_lines) < 3 and (pc_only_chars + len(line) <= 1400):
                            ep_pc_only_lines.append(line)
                            pc_only_chars += len(line)
                        else:
                            pc_only_ep_hidden += 1
                else:
                    if visibility == 'public' and not raw_known:
                        access = 'публично'
                    elif known:
                        access = 'знают в сцене: ' + ', '.join(names.get(a, a) for a in known)
                        if visibility == 'secret':
                            access = 'секрет, ' + access
                    else:
                        access = 'не установлено, кто знает'
                    line = f'- {prefix}[{access}] {text}'
                    ep_shared_lines.append(line)
                ep_lines.append(line)

            ep_blocks: list[str] = []
            if ep_shared_lines:
                ep_blocks.append('[РЕЛЕВАНТНЫЕ ЭПИЗОДЫ ПАМЯТИ]\n' + '\n'.join(ep_shared_lines))
            if ep_pc_only_lines:
                ep_blocks.append(
                    f'[ЛИЧНАЯ ПАМЯТЬ ПРОТАГОНИСТА ({protagonist_name}) — ПРИСУТСТВУЮЩИЕ NPC ЭТОГО НЕ ЗНАЮТ, НЕ ВКЛАДЫВАТЬ В ИХ РЕПЛИКИ]\n'
                    + '\n'.join(ep_pc_only_lines)
                )
            if ep_blocks:
                sections.append(('episodes', 3, '\n\n'.join(ep_blocks)))

        # Priority 4: Recent recaps (strictly within last 3 in-game days, filtered for scene witnesses)
        raw_recaps = ((state.get('episodes') or {}).get('scene_recaps') or [])[-12:]
        recap_lines: list[str] = []
        recaps_hidden = 0
        for r in raw_recaps:
            if not isinstance(r, dict):
                continue
            r_day = str(
                r.get('game_date')
                or r.get('date')
                or ((r.get('chronology') or {}).get('date') if isinstance(r.get('chronology'), dict) else '')
                or ''
            )[:10]
            if current_day:
                if not r_day:
                    continue
                age = days_between(r_day, current_day[:10], leap_years=self.campaign.calendar.leap_years)
                if age is None or age < 0 or age > 3:
                    continue
            summary_txt = str(r.get('summary') or '').strip()
            if not summary_txt:
                continue
            if present_set:
                r_actors = r.get('present_actors')
                if isinstance(r_actors, list) and r_actors:
                    r_npcs = {str(a).strip() for a in r_actors if str(a).strip() and str(a).strip() != protagonist_id}
                    # Hide both unrelated recaps AND mixed multi-room recaps that include absent NPCs
                    # (per-episode memories already carry exact `known_by` for shared beats).
                    if r_npcs and (not (r_npcs & present_set) or bool(r_npcs - present_set)):
                        recaps_hidden += 1
                        continue
                else:
                    # Legacy recap without explicit present_actors: hide if it names any absent NPC
                    # (safer than risking a leak from a scene where a present NPC was merely mentioned)
                    mentioned = _mentioned_npcs(summary_txt, actor_pats)
                    if mentioned:
                        present_m = mentioned & present_set
                        absent_m = mentioned - present_set
                        if not present_m or absent_m:
                            recaps_hidden += 1
                            continue
            prefix = f'[{r_day}] ' if r_day else ''
            recap_lines.append(f'- {prefix}{smart_clip(summary_txt, 600)}')
        if recap_lines:
            sections.append((
                'recaps',
                4,
                '[НЕДАВНИЕ СЦЕНЫ]\n'
                '(Присутствующие NPC знают только о событиях, где они участвовали лично.)\n'
                + '\n'.join(recap_lines[-4:]),
            ))

        # Graceful budget enforcement (never crashes!)
        stable_block = '\n\n'.join(stable_parts)
        trimmed: list[str] = []
        kept_sections = list(sections)

        def total_len(secs: list[tuple[str, int, str]]) -> int:
            return len(stable_block) + sum(len(s[2]) + 2 for s in secs)

        while total_len(kept_sections) > self.max_chars and len(kept_sections) > 1:
            # Drop lowest-priority (highest priority number) section first
            drop_idx = max(range(len(kept_sections)), key=lambda i: (kept_sections[i][1], len(kept_sections[i][2])))
            if kept_sections[drop_idx][1] == 1:
                break
            dropped = kept_sections.pop(drop_idx)
            trimmed.append(dropped[0])

        turn_block = '\n\n'.join(s[2] for s in kept_sections)
        if len(stable_block) + len(turn_block) > self.max_chars:
            # Hard-cap stable_block tail gracefully only in extreme cases
            avail = max(400, self.max_chars - len(turn_block) - 32)
            if len(stable_block) > avail:
                stable_block = stable_block[:avail] + '\n...[усечено по бюджету]'
                trimmed.append('stable_tail')

        if 'episodes' in trimmed:
            xray['budget_dropped'] = xray['selected']
            xray['selected'] = []
            xray['selected_ids'] = []
        section_chars = {}
        for key, _, content in kept_sections:
            section_chars[key] = section_chars.get(key, 0) + len(content)
        trace = {
            'stable_hash': stable_hash(addresses + stable_block),
            'address_block': addresses,
            'section_chars': section_chars,
            'episode_xray': xray,
            'selector': selector_trace,
            'total_chars': len(stable_block) + len(turn_block),
            'stable_chars': len(stable_block),
            'turn_chars': len(turn_block),
            'max_chars': self.max_chars,
            'spotlight_focused': focused,
            'spotlight_background': background,
            'mentioned_offscene': mentioned_offscene_ids,
            'episodes_selected': len(xray['selected_ids']),
            'knowledge_hidden_epistemic': knowledge_hidden,
            'pc_only_episodes_hidden': pc_only_ep_hidden,
            'commitments_hidden_epistemic': commitments_hidden,
            'recaps_hidden_epistemic': recaps_hidden,
            'lore_selected': [] if 'lore' in trimmed else lore.selected,
            'lore_selector': lore.selector,
            'lore_semantic': lore.semantic,
            'lore_budget_skipped': lore.skipped,
            'keepsakes_selected': [] if 'keepsakes' in trimmed else keepsakes.selected,
            'keepsakes_reminder_skipped': keepsakes.reminder_skipped,
            'keepsakes_budget_skipped': keepsakes.skipped + (
                [item['id'] for item in keepsakes.selected] if 'keepsakes' in trimmed else []),
            'rumors': {
                'selected': [] if 'rumors' in trimmed else rumors_selected,
                'skipped': rumors_skipped + (
                    [{'id': str(r.get('id') or ''), 'title': str(r.get('title') or r.get('id') or ''), 'reason': 'budget'}
                     for r in rumors_selected]
                    if 'rumors' in trimmed else []
                ),
                'budget': int(rumors_diag.get('budget', 0) or 0),
                'blocked_reason': str(rumors_diag.get('blocked_reason') or ''),
            },
            'quests': sanitize_quests_for_trace(quests_sel, trimmed='quests' in trimmed),
            'inner_voices': [] if 'inner_voices' in trimmed else [
                {'voice_id': v['voice_id'], 'name': v['name'], 'host_id': v['host_id']} for v in inner_voices
            ],
            'eligible_hooks': [h['id'] for h in packet.eligible_hooks],
            'blocked_hooks': packet.blocked_hooks,
            'baseline_filter': baseline_report or {'replaced_actors': [], 'warnings': []},
            'trimmed_sections': trimmed,
        }
        # Give the blind arbiter grounded facts, not planned beats or the end of the recap list.
        cast = ', '.join(names.get(a, a) for a in packet.present_actors)
        scene = [smart_clip(f'Место: {packet.place_key}\nГерой: {protagonist_name}\nNPC: {cast or "нет"}', 1200)]
        if ab_txt:
            scene.append(f'[ПРОФИЛЬ СПОСОБНОСТЕЙ И СЛАБОСТЕЙ ({protagonist_name})]\n{smart_clip(ab_txt, 1200)}')
        if pc_vis['gear']:
            scene.append(
                f"[СНАРЯЖЕНИЕ И ОРУЖИЕ ({protagonist_name}) СЕЙЧАС]\n"
                f"{smart_clip(pc_gear_str or 'без оружия и дополнительного снаряжения', 600)}"
            )
        if current_clock:
            scene.append('Время: ' + current_clock[:80])
        if epistemic_boundary:
            scene.append(smart_clip(epistemic_boundary, 1000))
        for key, text in [('keepsakes', keepsakes.public_text), ('lore', lore.public_text)]:
            if text and key in section_chars:
                scene.append(smart_clip(text, 1200))
        evidence = []
        if 'episodes' in section_chars:
            for hit, (_, ev), line in zip(xray['selected'], ranked, ep_lines):
                access, _ = memory_access(ev, present_set | {protagonist_id})
                if access in ('secret', 'unspecified'):
                    continue
                if not (hit['tied_to_topic'] or hit['selector_boost'] or hit['status'] == 'pinned'):
                    continue
                evidence.append((hit, line))
        # Reserve two slots for strong local matches the selector may have missed.
        promoted = [row for row in evidence if row[0]['selector_boost']][:6]
        local = [row for row in evidence if not row[0]['selector_boost']]
        chosen = promoted + local[:max(2, 6 - len(promoted))]
        if chosen:
            scene.append('[ПРЕДЫДУЩИЙ ОПЫТ ДЛЯ ОЦЕНКИ ДЕЙСТВИЯ]')
            scene.extend(smart_clip(line, 1050) for _, line in chosen)
        trace['arbiter_episode_ids'] = [hit['id'] for hit, _ in chosen]
        trace['preflight'] = run_preflight(
            state=state,
            present_actors=packet.present_actors,
            names=names,
            turn_block=turn_block,
            brief=packet.brief,
            history=history,
            current_clock=current_clock,
            spotlight_background=background,
            pc_fact_lines=pc_fact_lines if 'protagonist_facts' not in trimmed else [],
            selected_episode_ids=xray['selected_ids'],
            knowledge_hidden=knowledge_hidden,
            commitments_hidden=commitments_hidden,
            recaps_hidden=recaps_hidden,
        )
        arbiter_block = '\n\n'.join(scene)
        return AssembledPrompt(stable_block=stable_block, turn_block=turn_block, trace=trace,
                               arbiter_block=arbiter_block, address_block=addresses)
