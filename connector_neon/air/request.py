"""Typed parser for AI Roguelite HTTP requests (pure functions, zero I/O)."""
from dataclasses import dataclass, field
import json
import re

ADAPTER_MARKER = '[NEON-ADAPTER:1]'
LEGACY_ADAPTER_MARKER = '[CHRONICLE-ADAPTER:1]'
RESUME_MARKER = '[NEON-NATIVE-RESUME:1]'
TURN_MARKER = '[NEON-ADAPTER-TURN:1]'
LEGACY_RESUME_MARKER = '[CHRONICLE-NATIVE-RESUME:1]'
LEGACY_TURN_MARKER = '[CHRONICLE-ADAPTER-TURN:1]'
SUMMARY_MARKER = '[LC-MEMORY-SUMMARY:1]'

UNIFIED_INPUT_KEYS = ('player_input', 'ui_action', 'generation_instruction', 'player_actions')
AIR_ACTION_TAIL = (
    ' (describe the player doing the action, followed by the resulting story; '
    'do not describe the player taking additional actions)'
)
AIR_PLAYER_TAIL = " (Don't describe the player doing or saying additional things beyond this action.)"

LOCATION_RE = re.compile(r'^\[Current location: ([^\r\n]+)\]\s*$', re.M)
CHARACTERS_RE = re.compile(r'^\[Characters in this location: ([^\r\n]*)\]\s*$', re.M)
STAT_SUFFIX_RE = re.compile(r'\s+\((?:[-+\d.,/ ]+ HP|mod [-+]?\d+)\)$')
CONTROLLER_RE = re.compile(r'\s+\(currently controlled by (.+)\)$')
NATIVE_DATETIME_RE = re.compile(
    r'(?m)^Current datetime:\s*(?:[^\r\n,]+,\s*)?(\d{1,4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})(?:\s*(AM|PM))?\s*$'
)


class AirProtocolError(ValueError):
    """Raised when a request claims a known AIR contract but is malformed."""


@dataclass(frozen=True)
class NativeScene:
    location_path: str
    location_leaf: str
    controller: str | None
    names: tuple[str, ...] | None

    @property
    def place_key(self) -> str:
        parts = self.location_path.split(' -> ')
        parts[-1] = self.location_leaf
        return ' -> '.join(parts)


@dataclass(frozen=True)
class GameClock:
    date: str  # YYYY-MM-DD
    time: str  # HH:MM (24h)

    @property
    def iso(self) -> str:
        return f'{self.date} {self.time}'


@dataclass
class AirRequest:
    task: str  # 'unified' | 'summary' | 'general'
    prompt: dict | None = None
    input_kind: str | None = None
    native_context: str | None = None
    scene: NativeScene | None = None
    clock: GameClock | None = None
    history: list[dict] = field(default_factory=list)

    @property
    def is_unified(self) -> bool:
        return self.task == 'unified'

    @property
    def player_action(self) -> str:
        if not self.prompt or not self.input_kind:
            return ''
        val = self.prompt.get(self.input_kind)
        return player_attempt(val) if isinstance(val, str) else ''


def player_attempt(text: str) -> str:
    return text.rstrip().removesuffix(AIR_PLAYER_TAIL).removesuffix(AIR_ACTION_TAIL).strip()


def strip_adapter_blocks(context: str) -> str:
    """Recover AIR's native scenario_context regardless of Neon or legacy Chronicle markers."""
    text = context
    for marker, resume, turn in (
        (ADAPTER_MARKER, RESUME_MARKER, TURN_MARKER),
        (LEGACY_ADAPTER_MARKER, LEGACY_RESUME_MARKER, LEGACY_TURN_MARKER),
    ):
        if marker in text:
            head, rest = text.split(marker, 1)
            if resume in rest:
                _, after_resume = rest.split(resume, 1)
                native_tail = after_resume.split(turn, 1)[0]
                text = head.rstrip() + '\n' + native_tail.strip()
            else:
                text = head.rstrip()
    return text.strip()


def inject_cache_friendly_context(native_context: str, stable_block: str, turn_block: str) -> str:
    """Place stable campaign/character context before AIR's changing datetime, and per-turn context after."""
    dt_match = NATIVE_DATETIME_RE.search(native_context)
    if dt_match is None:
        return (
            native_context.rstrip()
            + f'\n\n{ADAPTER_MARKER}\n{stable_block.strip()}\n\n{TURN_MARKER}\n{turn_block.strip()}'
        )
    before_dt = native_context[:dt_match.start()].rstrip()
    from_dt = native_context[dt_match.start():].strip()
    return (
        f'{before_dt}\n\n{ADAPTER_MARKER}\n{stable_block.strip()}'
        f'\n\n{RESUME_MARKER}\n{from_dt}'
        f'\n\n{TURN_MARKER}\n{turn_block.strip()}'
    )


def parse_native_scene(native_context: str) -> NativeScene | None:
    loc_m = LOCATION_RE.search(native_context)
    if loc_m is None:
        return None
    full_path = loc_m.group(1).strip()
    leaf_raw = full_path.split(' -> ')[-1].strip()
    ctrl_m = CONTROLLER_RE.search(leaf_raw)
    controller = ctrl_m.group(1).strip() if ctrl_m else None
    leaf = CONTROLLER_RE.sub('', leaf_raw).strip()

    names: tuple[str, ...] | None = None
    char_m = CHARACTERS_RE.search(native_context)
    if char_m is not None:
        raw_list = char_m.group(1).strip()
        if not raw_list or raw_list.lower() in ('none', 'нет'):
            names = ()
        else:
            parsed = []
            for part in re.split(r'[;,]', raw_list):
                clean = STAT_SUFFIX_RE.sub('', part.strip()).strip()
                if clean:
                    parsed.append(clean)
            names = tuple(parsed)
    return NativeScene(location_path=full_path, location_leaf=leaf, controller=controller, names=names)


def parse_game_clock(native_context: str) -> GameClock | None:
    m = NATIVE_DATETIME_RE.search(native_context)
    if m is None:
        return None
    date_str, hour_s, minute_s, ampm = m.groups()
    hour = int(hour_s)
    minute = int(minute_s)
    if ampm:
        ampm_u = ampm.upper()
        if ampm_u == 'PM' and hour < 12:
            hour += 12
        elif ampm_u == 'AM' and hour == 12:
            hour = 0
    return GameClock(date=date_str, time=f'{hour:02d}:{minute:02d}')


def is_unified_prompt(prompt) -> bool:
    return (
        isinstance(prompt, dict)
        and isinstance(prompt.get('scenario_context'), str)
        and isinstance(prompt.get('conversation_history'), list)
        and any(key in prompt for key in UNIFIED_INPUT_KEYS)
    )


def last_user_content(body: dict) -> str | None:
    messages = body.get('messages') if isinstance(body, dict) else None
    if not isinstance(messages, list):
        return None
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get('role') == 'user':
            content = msg.get('content')
            return content if isinstance(content, str) else None
    return None


def parse_request(body: dict) -> AirRequest:
    content = last_user_content(body)
    if content is None:
        return AirRequest(task='general')
    if SUMMARY_MARKER in content:
        return AirRequest(task='summary')
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError):
        if '"scenario_context"' in content and '"conversation_history"' in content:
            raise AirProtocolError('Запрос похож на Unified, но содержит некорректный JSON.') from None
        return AirRequest(task='general')

    if not is_unified_prompt(parsed):
        return AirRequest(task='general')

    input_kind = next((k for k in UNIFIED_INPUT_KEYS if k in parsed), None)
    native = strip_adapter_blocks(parsed['scenario_context'])
    return AirRequest(
        task='unified',
        prompt=parsed,
        input_kind=input_kind,
        native_context=native,
        scene=parse_native_scene(native),
        clock=parse_game_clock(native),
        history=list(parsed.get('conversation_history') or []),
    )
