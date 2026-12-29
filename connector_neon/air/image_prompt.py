"""Intercept AI Roguelite's utility image-prompt generation calls and inject live Neon state.

AIR builds its image-prompt LLM request from static room/character blurbs (often describing
default daytime lighting, battle uniform, corset/boots, and wrist chain) plus the latest Passage.
This helper detects those calls and appends authoritative live overrides (current clock/lighting,
protagonist_sheet appearance/outfit/wounds, and active scene npc_state clothing/items/condition)
so the generated image prompt reflects the actual scene instead of static defaults.
"""
from copy import deepcopy
import re

from ..world.keepsakes import actor_names
from ..world.wardrobe import format_gear_summary, get_actor_visual

_IMAGE_PROMPT_RE = re.compile(
    r'write\s+an?\s+english\s+image\s+prompt|image\s+prompt\s+for\s+an?\s+(?:anime\s+)?illustration',
    re.I,
)
_PASSAGE_RE = re.compile(r'\bPassage\s*:', re.I)
_UNDRESSED_RE = re.compile(
    r'\b(?:гол\w*|обнаж\w*|раздет\w*|без\s+одежд\w*|в\s+простын\w*|купа\w*|парн\w*|ванн\w*|в\s+постел\w*|спит|пижам\w*|ночн\w*\s+(?:рубаш\w*|сорочк\w*)|сорочк\w*)\b',
    re.I,
)
_PC_PASSAGE_UNDRESSED_RE = re.compile(
    r'\b(?:купа\w*|парн\w*|ванн\w*|в\s+постел\w*|раздет\w*|в\s+простын\w*|пижам\w*)\b',
    re.I,
)
_CLOCK_HOUR_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b')


def is_image_prompt_request(body: dict) -> bool:
    """Return True if an OpenAI-compatible request from AIR asks for an illustration prompt."""
    if not isinstance(body, dict):
        return False
    msgs = body.get('messages')
    if not isinstance(msgs, list) or not msgs:
        return False
    last_user = ''
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get('role') == 'user':
            last_user = str(m.get('content') or '')
            break
    if not last_user:
        return False
    return bool(_IMAGE_PROMPT_RE.search(last_user) and _PASSAGE_RE.search(last_user))


def _lighting_hint_from_clock(clock_str: str) -> str:
    m = _CLOCK_HOUR_RE.search(str(clock_str or ''))
    if not m:
        return ''
    hour = int(m.group(1))
    if hour >= 22 or hour < 5:
        return 'nighttime (dim lamplight, candlelight, hearth glow, or moonlight — NOT daytime sunlight)'
    if 5 <= hour < 8:
        return 'early morning / dawn light'
    if 8 <= hour < 17:
        return 'daytime natural light'
    if 17 <= hour < 20:
        return 'late afternoon / warm sunset light'
    return 'evening / dusk (warm lamps or hearth light — NOT bright afternoon sun)'


def _extract_passage(user_content: str) -> str:
    m = _PASSAGE_RE.search(user_content)
    if not m:
        return ''
    tail = user_content[m.end():]
    cut = _IMAGE_PROMPT_RE.search(tail)
    return (tail[:cut.start()] if cut else tail).strip()


def prepare_image_prompt_request(
    original_body: dict,
    *,
    state: dict,
    cards: dict[str, dict],
    campaign,
    npc_states: dict[str, dict] | None = None,
    present_actors: list[str] | None = None,
    clock_info: dict | None = None,
    place_key: str = '',
) -> dict:
    """Return a patched copy of AIR's image-prompt request with live scene & outfit overrides."""
    body = deepcopy(original_body)
    msgs = list(body.get('messages') or [])
    user_idx = None
    for i in range(len(msgs) - 1, -1, -1):
        if isinstance(msgs[i], dict) and msgs[i].get('role') == 'user':
            user_idx = i
            break
    if user_idx is None:
        return body

    content = str(msgs[user_idx].get('content') or '')
    passage = _extract_passage(content)
    passage_low = passage.lower()

    pname = campaign.protagonist.name
    pid = campaign.protagonist.id
    names = actor_names(campaign, state, cards)

    lines: list[str] = [
        '[LIVE SCENE STATE OVERRIDES — STRICTLY HIGHER PRIORITY THAN STATIC SUPPLEMENTAL INFO ABOVE]',
    ]

    # 1. Current place & time/lighting
    clk = clock_info or {}
    cur_date = str(clk.get('date') or '').strip()
    cur_clock = str(clk.get('time') or clk.get('clock') or '').strip()
    light_hint = _lighting_hint_from_clock(cur_clock)
    if cur_clock or place_key:
        loc_parts = []
        if place_key:
            loc_parts.append(f'Location: {place_key.split("->")[-1].strip()}')
        if cur_clock:
            loc_parts.append(f'Current time: {cur_date} {cur_clock}'.strip())
        if light_hint:
            loc_parts.append(f'Lighting: {light_hint}')
        lines.append('- ' + ' | '.join(loc_parts))

    # 2. Protagonist live sheet (appearance, outfit, visible wounds)
    psheet = (state.get('characters') or {}).get('protagonist_sheet') or {}
    pc_vis = get_actor_visual(state, pid, protagonist_id=pid)
    pc_bits: list[str] = []
    pc_outfit = ''
    for fld, lbl in (('appearance', 'Appearance'), ('outfit', 'Current outfit (AUTHORITATIVE)'), ('wounds', 'Visible wounds')):
        if fld == 'outfit' and pc_vis.get('active_outfit'):
            ao = pc_vis['active_outfit']
            pc_outfit = ao['text']
            pc_bits.append(f"{lbl}: {ao['name']} — {ao['text'][:260]}")
            continue
        val = psheet.get(fld)
        txt = str(val.get('text') if isinstance(val, dict) else (val or '')).strip()
        if not txt:
            continue
        if fld == 'wounds' and isinstance(val, dict) and not val.get('scene_visible', False):
            continue
        if fld == 'outfit':
            pc_outfit = txt
        pc_bits.append(f'{lbl}: {txt[:260]}')
    if pc_vis['gear']:
        pc_vis_gear = format_gear_summary(pc_vis['gear'], include_hidden=False)
        if pc_vis_gear:
            pc_bits.append(f'Visible gear/weapons (AUTHORITATIVE): {pc_vis_gear[:240]}')
        else:
            pc_bits.append('Visible gear/weapons (AUTHORITATIVE): NONE (unarmed, no visible weapons, armor, or wrist chain)')
    if pc_bits:
        lines.append(f'- {pname} (protagonist): ' + '; '.join(pc_bits))

    pc_undressed = bool(_UNDRESSED_RE.search(pc_outfit) or _PC_PASSAGE_UNDRESSED_RE.search(passage_low))
    if pc_undressed:
        lines.append(
            f'- IMPORTANT for {pname}: he is currently undressed / resting / bathing. '
            'Do NOT add default static uniform, cloak, armor, weapons, or wrist chain from the static profile '
            'unless the Passage explicitly states he is wearing them right now.'
        )

    # 3. Live NPC states & wardrobe overrides for present or Passage-mentioned NPCs
    nst_map = npc_states if isinstance(npc_states, dict) else {}
    baselines_map = (state.get('characters') or {}).get('baselines') or {}
    visual_enabled_ids = [
        aid for aid, rec in baselines_map.items()
        if isinstance(rec, dict) and (rec.get('visual_override_enabled') or rec.get('gear'))
    ]
    target_actors = list(dict.fromkeys(list(present_actors or []) + list(nst_map.keys()) + visual_enabled_ids))
    npc_undressed_any = False
    for aid in target_actors:
        if not aid or aid == pid:
            continue
        st = nst_map.get(aid) if isinstance(nst_map.get(aid), dict) else {}
        vis = get_actor_visual(state, aid)
        if not st and not (vis['enabled'] and (vis['appearance'] or vis['active_outfit'])) and not vis['gear']:
            continue
        aname = names.get(aid, aid)
        # Include if present in open scene OR mentioned in Passage
        if present_actors and aid not in present_actors and aname.lower()[:4] not in passage_low:
            continue
        bits = []
        if vis['enabled']:
            if vis['appearance']:
                bits.append(f"Appearance (AUTHORITATIVE): {vis['appearance'][:260]}")
            if vis['active_outfit']:
                ao = vis['active_outfit']
                bits.append(f"Wardrobe outfit ({ao['name']}, AUTHORITATIVE): {ao['text'][:260]}")
                if _UNDRESSED_RE.search(ao['text']):
                    npc_undressed_any = True
        if vis['gear']:
            npc_vis_gear = format_gear_summary(vis['gear'], include_hidden=False)
            if npc_vis_gear:
                bits.append(f'Visible gear/weapons (AUTHORITATIVE): {npc_vis_gear[:220]}')
            else:
                bits.append('Visible gear/weapons (AUTHORITATIVE): NONE (unarmed, no visible weapons/armor)')
        cloth = str(st.get('clothing') or '').strip()
        if cloth:
            if vis['enabled'] and vis['active_outfit']:
                bits.append(f'Current scene clothing override: {cloth[:220]}')
            else:
                bits.append(f'Current clothing (AUTHORITATIVE): {cloth[:220]}')
            if _UNDRESSED_RE.search(cloth):
                npc_undressed_any = True
        items = str(st.get('items') or '').strip()
        if items:
            bits.append(f'Held/visible items: {items[:160]}')
        cond = str(st.get('condition') or '').strip()
        if cond:
            bits.append(f'Expression/condition: {cond[:160]}')
        if bits:
            lines.append(f'- {aname}: ' + '; '.join(bits))

    if npc_undressed_any:
        lines.append(
            '- IMPORTANT for undressed NPCs: NEVER add default static outfits (corsets, coats, tights, boots, '
            'uniforms, capes, armor) from the static supplemental info when Current clothing or Passage says they are naked/undressed/in a sheet.'
        )

    lines.append(
        '- PRIORITY RULE: For clothing, accessories (including wrist chains/jewelry), pose, and lighting, '
        'strictly follow (1) Passage and (2) LIVE SCENE STATE OVERRIDES above. '
        'Use the static supplemental info ONLY for permanent physical traits (hair/eye color, build, scars) and room architecture.'
    )

    override_block = '\n'.join(lines)

    # Insert overrides right before the final image-prompt instruction so the model reads them immediately before generating
    m_inst = _IMAGE_PROMPT_RE.search(content)
    if m_inst:
        patched_content = content[:m_inst.start()].rstrip() + '\n\n' + override_block + '\n\n' + content[m_inst.start():]
    else:
        patched_content = content.rstrip() + '\n\n' + override_block

    msgs[user_idx] = {**msgs[user_idx], 'content': patched_content}
    body['messages'] = msgs
    return body
