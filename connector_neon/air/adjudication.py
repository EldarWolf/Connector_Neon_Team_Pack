"""Blind Arbiter + deterministic AIR roll_info arithmetic for Connector Neon.

The arbiter evaluates situational plausibility & modifiers WITHOUT ever seeing AIR's RNG seed,
breakpoints, or coin_flip_direction. Python code computes the exact AIR roll formula:
  final_roll = clamp(0..100, seed + target_modifier + ability_mod + physical_plausibility + likelihood_of_success + free_form)
and locks `resolution` (with all modifiers and Russian reasons) so neither writer nor clerk can fudge dice.
"""
from dataclasses import dataclass, field
import hashlib
import json
import re

AIR_OUTCOMES = (
    'critical_failure',
    'major_failure',
    'minor_failure',
    'neutral',
    'minor_success',
    'major_success',
    'critical_success',
)

_ABILITY_LIST_RE = re.compile(r'(?mi)^[ \t]*Your available abilities:[ \t]*([^\r\n]*)')
_ABILITY_ENTRY_RE = re.compile(r',\s+(?=[^,\r\n]+? - )')
_ABILITY_BONUS_RE = re.compile(r'\(mod[ \t]+([+-]?\d+)\)[.\s]*$')
_PASSIVE_GEN_RE = re.compile(
    r'(?:^\s*\[?\s*Generate the next\b|remain passive or continue your current action)',
    re.I,
)


def is_passive_generation_instruction(player_action: str, prompt: dict | None = None) -> bool:
    """Detect AI Roguelite's passive 'Continue' turn (where the player simply observes)."""
    if isinstance(prompt, dict) and prompt.get('generation_instruction') and not prompt.get('player_input'):
        return True
    return bool(_PASSIVE_GEN_RE.search(str(player_action or '')))


def passive_turn_adjudication() -> 'FrozenAdjudication':
    """Zero-cost deterministic adjudication for passive observation turns (never OOC)."""
    return FrozenAdjudication(
        needs_roll=False,
        difficulty=0,
        roll_value=0,
        outcome='narrative',
        plausibility='trivial',
        summary='Пассивный ход: протагонист наблюдает со стороны и не вмешивается; сцена и присутствующие NPC развиваются естественно.',
        resolution_fields={
            'plausibility': 'trivial',
            'reason': 'Пассивный ход: игрок наблюдает со стороны, сцена и NPC развиваются дальше.',
        },
    )


_OOC_BLOCK_RE = re.compile(
    r'(?:\(\s*ooc\s*:\s*(.*?)\s*\)|\[\s*ooc\s*:\s*(.*?)\s*\]|\(\(\s*(.*?)\s*\)\))',
    re.I | re.S,
)
_ONGOING_OOC_RE = re.compile(
    r'(?:не\s+прерыва\w*|не\s+заканчива\w*|не\s+обрыва\w*|не\s+заверша\w*|'
    r'длит(?:ь)?ся|несколько\s+ходов|пока\s+(?:я\s+)?(?:сам\s+)?не\s+законч\w*|'
    r'продолжа(?:е|й)\w*\s+(?:петь|играть|песн|речь|действ)|'
    r'don\'t\s+interrupt|do\s+not\s+interrupt|keep\s+(?:singing|playing)|multi[-\s]*turn)',
    re.I,
)


def extract_ooc_directives(text: str) -> tuple[str, list[str]]:
    """Extract `(ooc: ...)`, `[ooc: ...]`, or `((...))` directives from player text."""
    raw = str(text or '')
    if not raw:
        return '', []
    directives: list[str] = []

    def _collect(match: re.Match) -> str:
        val = next((g for g in match.groups() if g is not None), '').strip()
        if val:
            directives.append(val)
        return ' '

    cleaned = _OOC_BLOCK_RE.sub(_collect, raw)
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned).strip()
    return cleaned, directives


def is_ongoing_performance_ooc(directives: list[str]) -> bool:
    """Return True if any OOC directive asks not to interrupt an ongoing song/action."""
    return any(_ONGOING_OOC_RE.search(str(d or '')) for d in (directives or ()))


def _clamp(val, lo: int, hi: int, default: int = 0) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _lookup_target_mod(name: str, native_context: str) -> int:
    if not name or not native_context:
        return 0
    pat = re.escape(name) + r'(?:\s*\([^()\r\n]*HP\))?\s*\(mod\s+([+-]?\d+)\)'
    m = re.search(pat, native_context)
    return int(m.group(1)) if m else 0


def _lookup_ability_mod(name: str, native_context: str) -> int:
    if not name or not native_context:
        return 0
    for listing in _ABILITY_LIST_RE.findall(native_context):
        for entry in _ABILITY_ENTRY_RE.split(listing):
            title, sep, desc = entry.partition(' - ')
            if sep and title.strip().lower() == name.strip().lower():
                m = _ABILITY_BONUS_RE.search(desc)
                return int(m.group(1)) if m else 0
    return 0


def _compute_air_roll(roll_info: dict, *, total_mod: int) -> dict:
    seed = int(round(float(roll_info['seed'])))
    final_roll = max(0, min(100, seed + total_mod))
    attr_bps = [float(x) for x in (roll_info.get('attr_breakpoints') or [3, 9, 20, 34, 55, 77])]
    skill_bps = [float(x) for x in (roll_info.get('skill_breakpoints') or [2, 7, 16, 29, 50, 73])]
    coin = str(roll_info.get('coin_flip_direction') or 'up').strip().lower()

    attr_idx = sum(1 for bp in attr_bps if final_roll >= bp)
    skill_idx = sum(1 for bp in skill_bps if final_roll >= bp)
    attr_idx = max(0, min(6, attr_idx))
    skill_idx = max(0, min(6, skill_idx))

    total_idx = attr_idx + skill_idx
    if total_idx % 2 == 0:
        final_idx = total_idx // 2
    else:
        final_idx = (total_idx + 1) // 2 if coin == 'up' else total_idx // 2
    final_idx = max(0, min(6, final_idx))

    return {
        'seed': seed,
        'final_roll': final_roll,
        'attr_index': attr_idx,
        'attr_roll_outcome': AIR_OUTCOMES[attr_idx],
        'skill_index': skill_idx,
        'skill_roll_outcome': AIR_OUTCOMES[skill_idx],
        'final_roll_outcome': AIR_OUTCOMES[final_idx],
    }


@dataclass(frozen=True)
class FrozenAdjudication:
    needs_roll: bool
    difficulty: int
    roll_value: int
    outcome: str  # 'success' | 'partial' | 'failure' | 'narrative'
    summary: str
    plausibility: str = 'trivial'  # 'trivial' | 'allowed' | 'roll_check' | 'implausible' | 'blocked' | 'OOC' | 'N/A'
    required_api: dict = field(default_factory=dict)
    protected_api: list = field(default_factory=list)
    # Full AIR roll_check breakdown
    resolution_fields: dict = field(default_factory=dict)
    selected_stake: str = ''

    def air_resolution(self) -> dict:
        """Return a complete AI Roguelite-compatible `resolution` object with all modifiers and reasons."""
        if self.resolution_fields:
            return dict(self.resolution_fields)
        if not self.needs_roll:
            res = {'plausibility': self.plausibility or 'trivial'}
            if self.summary:
                res['reason'] = self.summary
            return res
        outcome_map = {
            'success': 'major_success',
            'partial': 'minor_success',
            'failure': 'minor_failure',
        }
        return {
            'plausibility': 'roll_check',
            'reason': self.summary,
            'final_roll': self.roll_value,
            'final_roll_outcome': outcome_map.get(self.outcome, self.outcome or 'neutral'),
        }

    def to_dict(self) -> dict:
        out = {
            'needs_roll': self.needs_roll,
            'difficulty': self.difficulty,
            'roll_value': self.roll_value,
            'outcome': self.outcome,
            'plausibility': self.plausibility,
            'summary': self.summary,
            'required_api': dict(self.required_api),
            'protected_api': list(self.protected_api),
        }
        if self.resolution_fields:
            out['air_resolution'] = dict(self.resolution_fields)
        if self.selected_stake:
            out['selected_stake'] = self.selected_stake
        return out


def _mechanical_state(native_context: str) -> str:
    """Keep AIR's current state fields, never its tail of old dialogue and lore."""
    fields = (
        'Player name:', 'Current datetime:', '[Current location:', 'Danger level:',
        '[Characters in this location:', 'Your currently equipped items:', 'Your available abilities:',
        'Your attributes:', 'Your skills:', 'Player class:', 'Your current inventory:',
        '[Static objects in this location:',
    )
    lines = [line.strip() for line in (native_context or '').splitlines()]
    selected = [line[:6000] for field in fields for line in lines if line.startswith(field)]
    return '\n'.join(selected)[:18000] if selected else (native_context or '')[:4500]


def arbiter_request_body(
    player_action: str,
    scene_context: str,
    *,
    model: str = '',
    native_context: str = '',
    roll_info: dict | None = None,
) -> dict:
    """Build a blind-arbiter JSON request (NEVER exposes seed, breakpoints, or coin_flip_direction)."""
    roll_available = isinstance(roll_info, dict) and roll_info.get('seed') is not None
    seed_includes = str(roll_info.get('seed_includes') or '') if isinstance(roll_info, dict) else ''

    system = (
        'Ты слепой арбитр механики AI Roguelite. Ты НЕ знаешь результат броска — оцени условия ЧЕСТНО до броска. '
        'Верни строго ОДИН JSON-объект без художественного текста.\n'
        'Выбери plausibility: "roll_check" (если действие оспариваемое, рискованное, боевое, социальное давление или испытание навыка и roll_available=true), '
        '"trivial" (простое действие без сопротивления или обычный разговор), "implausible" (нереалистично), "OOC" (внеигровое), "N/A".\n'
        'Если plausibility != "roll_check", верни короткий JSON: '
        '{"plausibility": "trivial"|"implausible"|"OOC"|"N/A", "reason": "краткое пояснение на русском"}.\n'
        'Если plausibility == "roll_check", верни ПОЛНУЮ схему модификаторов AIR (все причины — кратко и по делу НА РУССКОМ):\n'
        '{\n'
        '  "plausibility": "roll_check",\n'
        '  "reason": "почему нужен бросок (на русском)",\n'
        '  "item": "точное имя предмета из экипировки или пустая строка",\n'
        '  "ability": "точное имя способности из Your available abilities или пустая строка",\n'
        '  "target_entity": "имя цели из контекста или пустая строка",\n'
        '  "target_modifier": 0,\n'
        '  "ability_mod": 0,\n'
        '  "physical_plausibility": int (-15..9),\n'
        '  "physical_plausibility_reason": "физическая выполнимость (на русском)",\n'
        '  "likelihood_of_success": int (-15..15),\n'
        '  "likelihood_of_success_reason": "шанс успеха по ситуации, позиции, подготовке (на русском)",\n'
        '  "free_form_name": "короткий ярлык ситуационного фактора (на русском)",\n'
        '  "free_form": int (-15..15),\n'
        '  "free_form_reason": "почему этот фактор помогает или мешает (на русском)",\n'
        '  "stakes": {"success": "что даёт успех", "partial": "частичный результат/цена", "failure": "что случается при провале"},\n'
        '  "required_api": {},\n'
        '  "protected_api": []\n'
        '}\n'
        'ВАЖНО: seed_includes УЖЕ учтён в базовом броске игры — НЕ дублируй этот бонус в модификаторах! '
        'Не выдумывай final_roll и итог — их посчитает код. '
        'Эпизоды объясняют предшествующий опыт. Учитывай только применимые к действию обстоятельства. '
        'Соблюдай указанные границы знаний. В обосновании называй действующих лиц по имени.\n'
        'Если игрок указал в player_ooc_directives или в тексте, что действие/песня/речь НЕ закончены и будут длиться ещё несколько ходов '
        '(либо это мирное исполнение песни/музыки без враждебного сопротивления) — выбирай "trivial" (НЕ "roll_check") '
        'и НИКОГДА не формулируй stakes так, будто песня или действие уже завершились!'
    )
    clean_action, ooc_dirs = extract_ooc_directives(player_action)
    payload = {
        'player_action': clean_action or player_action,
        'roll_available': roll_available,
        'seed_includes': seed_includes,
        'native_state_excerpt': _mechanical_state(native_context),
        'scene_excerpt': (scene_context or '')[:14000],
    }
    if ooc_dirs:
        payload['player_ooc_directives'] = ooc_dirs
    body = {
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'temperature': 0.1,
        'response_format': {'type': 'json_object'},
    }
    if model:
        body['model'] = model
    return body


def freeze_adjudication(
    arbiter_json: dict | None,
    *,
    seed_key: str,
    roll_info: dict | None = None,
    native_context: str = '',
) -> FrozenAdjudication:
    """Deterministically compute the AIR roll from `roll_info` (or fallback seed_key) and lock all modifiers."""
    data = arbiter_json if isinstance(arbiter_json, dict) else {}
    raw_plaus = str(data.get('plausibility') or '').strip()
    if raw_plaus in ('allowed', 'trivial', 'roll_check', 'implausible', 'blocked', 'OOC', 'N/A'):
        plaus = raw_plaus
        needs_roll = plaus == 'roll_check'
    else:
        needs_roll = bool(data.get('needs_roll', False))
        plaus = 'roll_check' if needs_roll else 'trivial'

    summary = str(data.get('reason') or data.get('summary') or '').strip()
    raw_req = data.get('required_api')
    required_api = dict(raw_req) if isinstance(raw_req, dict) else {}
    protected_api = list(data.get('protected_api') or [])

    has_air_roll = isinstance(roll_info, dict) and roll_info.get('seed') is not None
    if needs_roll and roll_info is not None and not has_air_roll:
        needs_roll = False
        plaus = 'trivial'

    if not needs_roll:
        res_fields: dict = {'plausibility': plaus}
        for opt in ('item', 'ability', 'target_entity'):
            if str(data.get(opt) or '').strip():
                res_fields[opt] = str(data[opt]).strip()
        if summary:
            res_fields['reason'] = summary
        return FrozenAdjudication(
            needs_roll=False,
            difficulty=0,
            roll_value=0,
            outcome='narrative',
            plausibility=plaus,
            summary=summary or 'Свободное повествовательное действие без броска.',
            required_api=required_api,
            protected_api=protected_api,
            resolution_fields=res_fields,
        )

    # Full AIR roll_check calculation when AIR provided `roll_info`
    if has_air_roll:
        item = str(data.get('item') or '').strip()
        ability = str(data.get('ability') or '').strip()
        target_entity = str(data.get('target_entity') or '').strip()

        target_mod = _lookup_target_mod(target_entity, native_context)
        if target_mod == 0 and data.get('target_modifier') not in (None, ''):
            target_mod = _clamp(data.get('target_modifier'), -30, 30, 0)

        ability_mod = _lookup_ability_mod(ability, native_context)
        if ability_mod == 0 and data.get('ability_mod') not in (None, ''):
            ability_mod = _clamp(data.get('ability_mod'), -30, 30, 0)

        phys = _clamp(data.get('physical_plausibility'), -15, 9, 0)
        phys_reason = str(data.get('physical_plausibility_reason') or 'Оценка физической выполнимости действия.').strip()
        like = _clamp(data.get('likelihood_of_success'), -15, 15, 0)
        like_reason = str(data.get('likelihood_of_success_reason') or 'Оценка шансов успеха по ситуации и позиции.').strip()
        ff_name = str(data.get('free_form_name') or 'Обстановка сцены').strip()
        ff = _clamp(data.get('free_form'), -15, 15, 0)
        ff_reason = str(data.get('free_form_reason') or 'Влияние сопутствующих факторов сцены.').strip()

        total_mod = target_mod + ability_mod + phys + like + ff
        computed = _compute_air_roll(roll_info, total_mod=total_mod)
        air_outcome = computed['final_roll_outcome']

        if air_outcome in ('critical_success', 'major_success'):
            bucket = 'success'
        elif air_outcome in ('minor_success', 'neutral'):
            bucket = 'partial'
        else:
            bucket = 'failure'

        stakes = data.get('stakes') if isinstance(data.get('stakes'), dict) else {}
        selected_stake = str(stakes.get(bucket) or '').strip()

        res_fields = {}
        if item:
            res_fields['item'] = item
        if ability:
            res_fields['ability'] = ability
        if target_entity:
            res_fields['target_entity'] = target_entity
        res_fields['target_modifier'] = target_mod
        res_fields['plausibility'] = 'roll_check'
        res_fields['ability_mod'] = ability_mod
        res_fields['physical_plausibility'] = phys
        res_fields['physical_plausibility_reason'] = phys_reason
        res_fields['likelihood_of_success'] = like
        res_fields['likelihood_of_success_reason'] = like_reason
        res_fields['free_form_name'] = ff_name
        res_fields['free_form'] = ff
        res_fields['free_form_reason'] = ff_reason
        res_fields['final_roll'] = computed['final_roll']
        res_fields['attr_index'] = computed['attr_index']
        res_fields['attr_roll_outcome'] = computed['attr_roll_outcome']
        res_fields['skill_index'] = computed['skill_index']
        res_fields['skill_roll_outcome'] = computed['skill_roll_outcome']
        res_fields['final_roll_outcome'] = air_outcome

        return FrozenAdjudication(
            needs_roll=True,
            difficulty=0,
            roll_value=computed['final_roll'],
            outcome=bucket,
            plausibility='roll_check',
            summary=summary or f'Итог броска: {computed["final_roll"]} ({air_outcome}).',
            required_api=required_api,
            protected_api=protected_api,
            resolution_fields=res_fields,
            selected_stake=selected_stake,
        )

    # Fallback when called in synthetic tests without AIR `roll_info`
    difficulty = _clamp(data.get('difficulty'), 1, 20, 10)
    digest = hashlib.sha256(seed_key.encode('utf-8')).digest()
    roll_value = (int.from_bytes(digest[:4], 'big') % 20) + 1
    if roll_value >= difficulty:
        outcome = 'success'
    elif roll_value >= max(1, difficulty - 3):
        outcome = 'partial'
    else:
        outcome = 'failure'

    return FrozenAdjudication(
        needs_roll=True,
        difficulty=difficulty,
        roll_value=roll_value,
        outcome=outcome,
        plausibility='roll_check',
        summary=summary or f'Проверка сложности {difficulty}: выпало {roll_value} ({outcome}).',
        required_api=required_api,
        protected_api=protected_api,
    )
