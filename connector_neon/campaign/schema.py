"""Declarative, setting-agnostic campaign configuration.

All protagonist names/IDs, calendar month names, factions, stop-words, and narrator rules
live in campaign data files (`campaign.json` + optional `neon_config.json`), never hardcoded
in Connector Neon's Python modules.
"""
from dataclasses import dataclass, field
import json
from pathlib import Path


@dataclass(frozen=True)
class ProtagonistConfig:
    id: str = 'player'
    name: str = 'Игрок'
    aliases: tuple[str, ...] = ()
    role_title: str = ''

    def all_names(self) -> tuple[str, ...]:
        seen: list[str] = []
        for item in (self.id, self.name, *self.aliases):
            clean = str(item or '').strip()
            if clean and clean.lower() not in {x.lower() for x in seen}:
                seen.append(clean)
        return tuple(seen)


@dataclass(frozen=True)
class CalendarConfig:
    epoch_year: int = 1
    leap_years: bool = True
    month_names: tuple[str, ...] = (
        'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
        'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь',
    )
    default_date: str = '0001-01-01'

    def month_label(self, month: int) -> str:
        if 1 <= month <= len(self.month_names):
            return self.month_names[month - 1]
        return f'Месяц {month}'


@dataclass(frozen=True)
class CampaignConfig:
    id: str
    title: str
    root: Path
    raw: dict
    protagonist: ProtagonistConfig = field(default_factory=ProtagonistConfig)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    factions: dict[str, str] = field(default_factory=dict)
    stop_words: frozenset[str] = field(default_factory=frozenset)
    narrator_charter: str = ''
    cast_catalog: dict[str, dict] = field(default_factory=dict)
    public_world: str = ''
    premise: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    stages: dict[str, dict] = field(default_factory=dict)
    initial_stage: str = ''
    episode_digests: dict[str, dict] = field(default_factory=dict)
    audit_watch_rules: tuple[dict, ...] = ()
    air_save_slot: str = ''


def _load_json(path: Path) -> dict | list | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def load_campaign(campaign_dir: str | Path) -> CampaignConfig:
    root = Path(campaign_dir)
    raw = _load_json(root / 'campaign.json') or {}
    if not isinstance(raw, dict):
        raw = {}
    neon = _load_json(root / 'neon_config.json') or {}
    if not isinstance(neon, dict):
        neon = {}

    prot_raw = neon.get('protagonist') or raw.get('protagonist') or {}
    protagonist = ProtagonistConfig(
        id=str(prot_raw.get('id') or 'player').strip(),
        name=str(prot_raw.get('name') or 'Игрок').strip(),
        aliases=tuple(str(x).strip() for x in (prot_raw.get('aliases') or ()) if str(x).strip()),
        role_title=str(prot_raw.get('role_title') or '').strip(),
    )

    cal_raw = neon.get('calendar') or raw.get('calendar') or {}
    months = cal_raw.get('month_names')
    calendar = CalendarConfig(
        epoch_year=int(cal_raw.get('epoch_year', 1)),
        leap_years=bool(cal_raw.get('leap_years', True)),
        month_names=tuple(months) if isinstance(months, list) and len(months) == 12 else CalendarConfig.month_names,
        default_date=str(cal_raw.get('default_date') or '0001-01-01'),
    )

    factions_raw = neon.get('factions') or raw.get('factions') or {}
    factions = {str(k): str(v) for k, v in factions_raw.items()} if isinstance(factions_raw, dict) else {}

    stop_raw = neon.get('stop_words') or raw.get('stop_words') or []
    stop_words = frozenset(str(w).strip().lower() for w in stop_raw if str(w).strip())

    charter_path = root / 'narrator-charter.md'
    narrator_charter = charter_path.read_text(encoding='utf-8').strip() if charter_path.exists() else ''

    cast_catalog: dict[str, dict] = {}
    cast_files = neon.get('cast_files') or ['characters.json']
    for rel in cast_files:
        data = _load_json(root / rel)
        if isinstance(data, dict):
            entries = data.get('characters') if isinstance(data.get('characters'), dict) else data
            for cid, entry in entries.items():
                if isinstance(entry, dict):
                    cast_catalog[str(cid)] = entry
        elif isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and entry.get('id'):
                    cast_catalog[str(entry['id'])] = entry

    return CampaignConfig(
        id=str(raw.get('id') or root.name),
        title=str(raw.get('title') or root.name),
        root=root,
        raw=raw,
        protagonist=protagonist,
        calendar=calendar,
        factions=factions,
        stop_words=stop_words,
        narrator_charter=narrator_charter,
        cast_catalog=cast_catalog,
        public_world=str(raw.get('public_world') or ''),
        premise=tuple(str(x) for x in (raw.get('premise') or ())),
        rules=tuple(str(x) for x in (raw.get('rules') or ())),
        stages=dict(raw.get('stages') or {}),
        initial_stage=str(raw.get('initial_stage') or ''),
        episode_digests=dict(raw.get('episode_digests') or {}),
        audit_watch_rules=tuple(neon.get('audit_watch_rules') or ()),
        air_save_slot=str(neon.get('air_save_slot') or '').strip(),
    )
