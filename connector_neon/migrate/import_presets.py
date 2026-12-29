"""Import HTTP API presets from Connector_Evo/data/presets.json (excluding Claude)."""
import base64
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import re


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi_decrypt(b64_text: str) -> str:
    if not b64_text:
        return ''
    try:
        raw = base64.b64decode(b64_text)
        blob_in = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
        blob_out = _DATA_BLOB()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
            return ''
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode('utf-8', errors='replace')
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return ''


def _slug(name: str) -> str:
    s = re.sub(r'[^a-zA-Z0-9а-яА-ЯёЁ_-]+', '_', (name or '').strip()).strip('_')
    return s[:48] or 'preset'


def import_evo_presets(evo_presets_path: str | Path, preset_store) -> dict:
    """Import non-Claude HTTP API profiles from Connector_Evo into Neon's PresetStore."""
    src = Path(evo_presets_path)
    if not src.exists():
        raise FileNotFoundError(f'Evo presets file not found: {src}')
    raw = json.loads(src.read_text(encoding='utf-8'))
    profiles = raw.get('profiles') if isinstance(raw, dict) else {}
    if not isinstance(profiles, dict):
        profiles = {}

    current = preset_store.load()
    target_presets = current.setdefault('presets', {})
    imported_names: list[str] = []
    skipped_claude = 0

    for pid, prof in profiles.items():
        if not isinstance(prof, dict):
            continue
        model = str(prof.get('model') or '').strip()
        label = str(prof.get('name') or prof.get('label') or model or pid).strip()
        base_url = str(prof.get('base_url') or prof.get('url') or '').strip()
        # Exclude Claude profiles per Neon design
        if 'claude' in model.lower() or 'claude' in label.lower() or 'anthropic' in base_url.lower():
            skipped_claude += 1
            continue
        if not base_url:
            continue

        api_key = str(prof.get('api_key') or '').strip()
        if not api_key and prof.get('key_dpapi'):
            api_key = _dpapi_decrypt(str(prof['key_dpapi']))

        key_name = _slug(label)
        if key_name in target_presets and target_presets[key_name].get('model') != model:
            key_name = f'{key_name}_{str(pid)[:6]}'

        entry = {
            'transport': 'http_api',
            'model': model,
            'base_url': base_url,
            'api_key_env': str(prof.get('api_key_env') or 'OPENROUTER_API_KEY'),
            'timeout_seconds': int(prof.get('timeout_seconds', 120) or 120),
        }
        if api_key:
            entry['api_key'] = api_key
        target_presets[key_name] = entry
        imported_names.append(key_name)

    preset_store.save(current)
    return {'imported': len(imported_names), 'skipped_claude': skipped_claude, 'names': imported_names}
