"""Linked inner voices (e.g. Sothis <-> Byleth, Arval <-> Shez).

Inner voices are NEVER placed in `present_actors`, image prompts, or the Blind Arbiter:
they live strictly in the dynamic Writer `turn_block` (and Director context) whenever
their host actor is present in the scene.
"""
from __future__ import annotations


def select_inner_voices(
    state: dict,
    cards: dict | None,
    present_actors: list[str] | set[str] | tuple[str, ...],
) -> list[dict]:
    """Return enabled inner voice records whose `inner_voice_host` is currently present."""
    present_set = {str(a).strip() for a in (present_actors or ()) if str(a).strip()}
    if not present_set:
        return []
    chars = state.get('characters') or {}
    sheets = chars.get('sheets') or {}
    baselines = chars.get('baselines') or {}
    cards_map = cards if isinstance(cards, dict) else {}
    voices: list[dict] = []
    for vid, sh in sheets.items():
        if not isinstance(sh, dict):
            continue
        host_id = str(sh.get('inner_voice_host') or '').strip()
        if not host_id or host_id not in present_set:
            continue
        if sh.get('inner_voice_enabled', True) is False:
            continue
        card = cards_map.get(vid) if isinstance(cards_map.get(vid), dict) else {}
        base = baselines.get(vid) if isinstance(baselines.get(vid), dict) else {}
        voices.append({
            'voice_id': str(vid),
            'name': str(sh.get('name') or card.get('name') or vid).strip(),
            'host_id': host_id,
            'persona': str(base.get('character') or sh.get('inner_voice_persona') or card.get('profile') or '').strip(),
            'speech_style': str(base.get('speech') or sh.get('inner_voice_speech_style') or '').strip(),
            'triggers': str(sh.get('inner_voice_triggers') or '').strip(),
            'taboo': str(sh.get('inner_voice_taboo') or '').strip(),
            'dynamics': str(sh.get('summary') or sh.get('inner_voice_dynamics') or '').strip(),
            'frequency_hint': str(
                sh.get('inner_voice_frequency') or 'раз в 2–4 хода или при срабатывании триггера'
            ).strip(),
        })
    voices.sort(key=lambda v: (v['host_id'], v['voice_id']))
    return voices


def render_inner_voices_for_writer(
    voices: list[dict],
    names: dict[str, str],
    *,
    protagonist_name: str = '',
) -> str:
    """Render a compact, epistemically strict Writer block for linked inner voices."""
    if not voices:
        return ''
    protag_lbl = protagonist_name or 'протагонист'
    lines = [
        '[ВНУТРЕННИЕ ГОЛОСА — СЛЫШИТ ТОЛЬКО НОСИТЕЛЬ]',
        '(Эпистемика: внутренний голос слышит и ощущает ТОЛЬКО его носитель. '
        f'{protag_lbl} и остальные NPC НЕ слышат ни слова и не читают мысли — снаружи видны лишь '
        'едва заметные микро-реакции носителя: секундная пауза, лёгкий прищур, поворот подбородка, короткий вдох. '
        'Голос НЕ присутствует физически в комнате.',
        'Ритм (анти-спам): НЕ вставляй внутренний голос в каждый ход подряд — проявляй его эпизодически '
        '(примерно раз в 2–4 хода или когда в сцене прямо задет его триггер), короткими 1–2 хлёсткими фразами курсивом.',
        'Характер: НЕ сглаживай голос до мягкой умилённой феечки — строго держи указанную манеру речи и табу.)',
    ]
    for v in voices:
        host_name = names.get(v['host_id'], v['host_id'])
        lines.append(f"\n— {v['name']} (в сознании {host_name}; частота: {v['frequency_hint']}):")
        if v.get('persona'):
            lines.append(f"  Характер: {v['persona']}")
        if v.get('speech_style'):
            lines.append(f"  Манера речи: {v['speech_style']}")
        if v.get('triggers'):
            lines.append(f"  Триггеры: {v['triggers']}")
        if v.get('dynamics'):
            lines.append(f"  Динамика/отношение: {v['dynamics']}")
        if v.get('taboo'):
            lines.append(f"  Запреты/табу: {v['taboo']}")
    return '\n'.join(lines)


def render_inner_voices_for_director(voices: list[dict], names: dict[str, str]) -> list[dict]:
    """Compact structured representation of active inner voices for the Scene Director."""
    return [
        {
            'voice_id': v['voice_id'],
            'name': v['name'],
            'host_id': v['host_id'],
            'host_name': names.get(v['host_id'], v['host_id']),
            'persona': v['persona'],
            'triggers': v['triggers'],
            'taboo': v['taboo'],
        }
        for v in voices
    ]
