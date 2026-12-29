"""Routing & preset management for Connector Neon (HTTP API + Codex CLI only; no Claude CLI)."""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path

ALLOWED_TRANSPORTS = frozenset({'http_api', 'codex_cli'})


@dataclass(frozen=True)
class RouteConfig:
    name: str
    transport: str  # 'http_api' | 'codex_cli'
    model: str
    base_url: str = ''
    api_key_env: str = ''
    api_key: str = ''
    timeout_seconds: int = 120
    max_tokens: int | None = None
    reasoning: str = 'auto'
    temperature: float | None = None
    extra_headers: dict | None = None

    def resolved_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env, '')
        return ''

    def redacted(self) -> dict:
        return {
            'name': self.name,
            'transport': self.transport,
            'model': self.model,
            'base_url': self.base_url,
            'api_key_env': self.api_key_env,
            'has_api_key': bool(self.resolved_api_key()),
            'timeout_seconds': self.timeout_seconds,
            'max_tokens': self.max_tokens,
            'reasoning': self.reasoning,
            'temperature': self.temperature,
        }


DEFAULT_PRESETS = {
    'active': {
        'writer': 'codex_default',
        'fallback': '',
        'arbiter': 'codex_default',
        'clerk': 'codex_default',
        'director': 'codex_default',
        'corrector': 'codex_default',
        'screenwriter': 'codex_default',
        'review': 'codex_default',
        'selector': 'codex_default',
        'utility': 'codex_default',
    },
    'turn_timeout': 180,
    'max_context_chars': 80000,
    'corrector_enabled': True,
    'corrector_every_n_turns': 1,
    'auto_director_enabled': True,
    'selector_mode': 'off',    # 'off' | 'shadow' | 'live'
    'post_audit_mode': 'off',  # 'off' | 'background' | 'repair'
    'prose_mode': True,
    'spotlight': True,
    'story_length_mode': 'standard',  # 'compact' | 'standard' | 'rich' | 'air'
    'history_isolation': 'auto',      # 'auto' | 'tag_only' | 'off'
    'presets': {
        'codex_default': {
            'transport': 'codex_cli',
            'model': 'gpt-6.2-sol',
            'timeout_seconds': 180,
        },
        'openrouter_default': {
            'transport': 'http_api',
            'base_url': 'https://openrouter.ai/api/v1/chat/completions',
            'model': 'deepseek/deepseek-v3.2',
            'api_key_env': 'OPENROUTER_API_KEY',
            'timeout_seconds': 120,
        },
    },
}


class PresetStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return deepcopy(DEFAULT_PRESETS)
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
        except ValueError:
            return deepcopy(DEFAULT_PRESETS)
        merged = deepcopy(DEFAULT_PRESETS)
        if isinstance(raw, dict):
            if isinstance(raw.get('active'), dict):
                merged['active'].update(raw['active'])
            if isinstance(raw.get('presets'), dict):
                for name, cfg in raw['presets'].items():
                    if isinstance(cfg, dict) and cfg.get('transport') in ALLOWED_TRANSPORTS:
                        merged['presets'][name] = cfg
            for key in ('post_audit_mode', 'prose_mode', 'spotlight', 'story_length_mode', 'history_isolation', 'turn_timeout', 'max_context_chars', 'corrector_enabled', 'corrector_every_n_turns', 'auto_director_enabled', 'selector_mode'):
                if key in raw:
                    merged[key] = raw[key]
        return merged

    def save(self, data: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        clean = deepcopy(data)
        presets = clean.get('presets') or {}
        for name, cfg in list(presets.items()):
            if not isinstance(cfg, dict) or cfg.get('transport') not in ALLOWED_TRANSPORTS:
                raise ValueError(f'Unsupported transport for preset {name!r}; allowed: {sorted(ALLOWED_TRANSPORTS)}')
        self.path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding='utf-8')
        return clean

    def route_for(self, role: str) -> RouteConfig:
        data = self.load()
        preset_name = (data.get('active') or {}).get(role) or (data.get('active') or {}).get('writer') or 'codex_default'
        presets_map = data.get('presets') or {}
        cfg = presets_map.get(preset_name) or DEFAULT_PRESETS['presets']['codex_default']
        transport = str(cfg.get('transport') or 'http_api')
        if transport not in ALLOWED_TRANSPORTS:
            raise ValueError(f'Unsupported transport {transport!r}.')
        timeout = int(cfg.get('timeout_seconds', 120) or 120)
        if role in ('writer', 'fallback') and data.get('turn_timeout'):
            timeout = max(30, min(600, int(data['turn_timeout'])))
        raw_mt = cfg.get('max_tokens')
        max_tokens = int(raw_mt) if raw_mt not in (None, '', 0, '0') else None
        raw_temp = cfg.get('temperature')
        temperature = float(raw_temp) if raw_temp not in (None, '') else None
        reasoning = str(cfg.get('reasoning') or 'auto').strip().lower() or 'auto'
        return RouteConfig(
            name=preset_name,
            transport=transport,
            model=str(cfg.get('model') or ''),
            base_url=str(cfg.get('base_url') or ''),
            api_key_env=str(cfg.get('api_key_env') or ''),
            api_key=str(cfg.get('api_key') or ''),
            timeout_seconds=timeout,
            max_tokens=max_tokens,
            reasoning=reasoning,
            temperature=temperature,
            extra_headers=cfg.get('extra_headers') if isinstance(cfg.get('extra_headers'), dict) else None,
        )

    def has_fallback(self) -> bool:
        data = self.load()
        fb = str((data.get('active') or {}).get('fallback') or '').strip()
        return bool(fb and fb in (data.get('presets') or {}))
