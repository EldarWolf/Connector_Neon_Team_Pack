"""Zero-cost, zero-latency deterministic preflight linter run at the end of PromptV2.build().

Never mutates `stable_block` (preserving Writer prompt-cache stability). Emits a structured
report stored in `trace['preflight']` and surfaced in X-Ray / Context Auditor.
"""
import re

ANTAGONIST_IDS = frozenset({'solon', 'arundel', 'kronya', 'cornelia', 'nemesis'})

_SPOILER_PATTERNS: list[tuple[str, re.Pattern]] = [
    ('Солон', re.compile(r'\bсолон\w*', re.I)),
    ('Талес', re.compile(r'\bталес\w*', re.I)),
    ('Агарта / агартянцы', re.compile(r'\bагарт\w*', re.I)),
    ('Шамбала', re.compile(r'\bшамбал\w*', re.I)),
    ('Рыцарь Смерти', re.compile(r'рыцар\w+\s+смерт\w*', re.I)),
    ('Пламенный Император', re.compile(r'пламенн\w+\s+император\w*', re.I)),
    ('Те, кто прячется в тени / скрывается во тьме', re.compile(r'(?:пряч\w+\s+в\s+тен|скрыва\w+\s+во\s+тьм)', re.I)),
    ('Чаша Начал', re.compile(r'чаш\w+\s+начал', re.I)),
]

_STALE_LIFE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ('сиюминутная поза/комната', re.compile(r'\b(?:лежит\s+в\s+покоях|сейчас\s+лежит|сейчас\s+сидит|прижимает\s+к\s+груди|ноги\s+трясутся)\b', re.I)),
    ('разовый план на конкретный час', re.compile(r'\b(?:в\s+семь|к\s+семи|в\s+восемь|к\s+восьми|в\s+девять|через\s+час|сегодня\s+вечером|идти\s+в\s+парную|в\s+парную\s+к)\b', re.I)),
]

_CLOCK_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b')
_MORNING_RE = re.compile(r'\b(?:утром|к\s+завтраку|на\s+завтрак|к\s+обеду|на\s+обед)\b', re.I)


def _parse_hour(clock_str: str) -> int | None:
    m = _CLOCK_RE.search(str(clock_str or ''))
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def run_preflight(
    *,
    state: dict,
    present_actors: list[str],
    names: dict[str, str],
    turn_block: str,
    brief: str = '',
    history: list[dict] | None = None,
    current_clock: str = '',
    spotlight_background: list[str] | None = None,
    pc_fact_lines: list[str] | None = None,
    selected_episode_ids: list[int] | None = None,
    knowledge_hidden: int = 0,
    commitments_hidden: int = 0,
    recaps_hidden: int = 0,
) -> dict:
    """Run fast deterministic checks over the assembled Writer context."""
    warnings: list[dict] = []
    present_set = set(present_actors or [])
    hour = _parse_hour(current_clock)
    tb_low = str(turn_block or '')

    # 1. Antagonist spoiler check in peaceful scenes (no hidden antagonist present)
    if not (present_set & ANTAGONIST_IDS):
        hits = [label for label, pat in _SPOILER_PATTERNS if pat.search(tb_low)]
        if hits:
            warnings.append({
                'code': 'antagonist_spoiler',
                'severity': 'high',
                'title': 'В мирной сцене обнаружены спойлерные термины',
                'detail': 'Найдено в turn_block без присутствия антагонистов: ' + ', '.join(hits),
            })

    # 2. Stale/short-term `world_state.lives` check for present NPCs
    lives = (state.get('world_state') or {}).get('lives') or {}
    for aid in present_actors or []:
        lv = lives.get(aid)
        if not isinstance(lv, dict):
            continue
        blob = ' '.join(
            str(lv.get(k) or '').strip()
            for k in ('current_focus', 'now', 'next', 'notes')
        ).strip()
        if not blob:
            continue
        reasons = [lbl for lbl, pat in _STALE_LIFE_PATTERNS if pat.search(blob)]
        if hour is not None and hour >= 16 and _MORNING_RE.search(blob):
            reasons.append(f'утренний/обеденный план при часах {current_clock}')
        if reasons:
            aname = names.get(aid, aid)
            warnings.append({
                'code': 'stale_life',
                'severity': 'medium',
                'actor_id': aid,
                'title': f'«Чем живёт {aname}» выглядит как протухший сиюминутный план',
                'detail': f'Признаки: {", ".join(reasons)}. Текст: «{blob[:180]}»',
            })

    # 3. Stale `scene.brief` vs recent history check (e.g. brief plans "парную", history already says "после/с парной")
    brief_txt = str(brief or '').strip()
    if brief_txt and history:
        recent = ' '.join(str(h.get('story') or '')[-900:] for h in history[-3:] if isinstance(h, dict)).lower()
        b_low = brief_txt.lower()
        if ('парн' in b_low and any(p in b_low for p in ('план', 'завтра', 'предсто', 'идти в парн', 'пойти в парн'))) and (
            any(done in recent for done in ('из парной', 'с парной', 'после парной', 'вышли из парной'))
        ):
            warnings.append({
                'code': 'stale_brief',
                'severity': 'medium',
                'title': 'Бриф сцены противоречит недавней истории (парная уже прошла)',
                'detail': f'В брифе всё ещё упоминаются планы на парную: «{brief_txt[:180]}»',
            })

    # 4. Spotlight background / protagonist-fact coverage check for present NPCs
    bg = list(spotlight_background or [])
    if bg:
        bg_names = ', '.join(names.get(a, a) for a in bg)
        warnings.append({
            'code': 'spotlight_background',
            'severity': 'low',
            'title': f'В фоновом режиме (без убеждений): {bg_names}',
            'detail': 'Этим NPC срезаны убеждения и часть досье отношений из-за лимита Spotlight.',
        })

    # Check if a present NPC has active PC facts in DB but NONE made it into the prompt
    know_items = (state.get('knowledge') or {}).get('items') or {}
    db_fact_counts: dict[str, int] = {}
    for item in know_items.values():
        if not isinstance(item, dict) or item.get('source_domain') != 'protagonist_facts':
            continue
        if item.get('retired') or str(item.get('status') or 'active').lower() in ('off', 'archived', 'retired'):
            continue
        for a in (item.get('known_by') or []):
            if a in present_set:
                db_fact_counts[a] = db_fact_counts.get(a, 0) + 1
    sent_facts_blob = '\n'.join(pc_fact_lines or []).lower()
    starved = [
        f'{names.get(a, a)} (в базе {cnt})'
        for a, cnt in sorted(db_fact_counts.items())
        if cnt >= 4 and a.lower() not in sent_facts_blob
    ]
    if starved:
        warnings.append({
            'code': 'pc_facts_starved',
            'severity': 'low',
            'title': 'Часть присутствующих NPC не получила ни одного факта о герое в топ-8',
            'detail': 'Не попали в выбранные факты протагониста: ' + ', '.join(starved),
        })

    has_high = any(w['severity'] == 'high' for w in warnings)
    status = 'alert' if has_high else ('warn' if warnings else 'ok')
    return {
        'status': status,
        'warning_count': len(warnings),
        'warnings': warnings,
        'epistemic_filtered': {
            'knowledge': int(knowledge_hidden),
            'commitments': int(commitments_hidden),
            'recaps': int(recaps_hidden),
        },
        'pc_facts_sent': len(pc_fact_lines or []),
        'episodes_sent': len(selected_episode_ids or []),
    }
