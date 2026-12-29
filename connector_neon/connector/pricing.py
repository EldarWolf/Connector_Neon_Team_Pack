"""OpenRouter pricing loader and USD cost calculator for the Neon Dispatcher."""
import json
from pathlib import Path
import urllib.request

OPENROUTER_MODELS_URL = 'https://openrouter.ai/api/v1/models'


class PriceCatalog:
    def __init__(self, path: Path | str, *, evo_fallback: Path | str | None = None):
        self.path = Path(path)
        self.evo_fallback = Path(evo_fallback) if evo_fallback else None

    def load_map(self) -> dict[str, dict]:
        src = self.path if self.path.exists() else (self.evo_fallback if (self.evo_fallback and self.evo_fallback.exists()) else None)
        if src is None:
            return {}
        try:
            raw = json.loads(src.read_text(encoding='utf-8'))
        except ValueError:
            return {}
        out: dict[str, dict] = {}
        # Support both OpenRouter raw `{data: [...]}` and Evo `{models: {id: {prompt, completion}}}` formats
        if isinstance(raw, dict) and isinstance(raw.get('models'), dict):
            for mid, p in raw['models'].items():
                if isinstance(p, dict):
                    out[str(mid)] = {
                        'prompt': float(p.get('prompt', 0) or 0),
                        'completion': float(p.get('completion', 0) or 0),
                    }
        elif isinstance(raw, dict) and isinstance(raw.get('data'), list):
            for item in raw['data']:
                if isinstance(item, dict) and item.get('id'):
                    pr = item.get('pricing') if isinstance(item.get('pricing'), dict) else {}
                    out[str(item['id'])] = {
                        'prompt': float(pr.get('prompt', 0) or 0),
                        'completion': float(pr.get('completion', 0) or 0),
                    }
        return out

    def refresh_from_openrouter(self, *, timeout: int = 15) -> int:
        req = urllib.request.Request(OPENROUTER_MODELS_URL, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode('utf-8'))
        models = {}
        for item in (raw.get('data') or []):
            if isinstance(item, dict) and item.get('id'):
                pr = item.get('pricing') if isinstance(item.get('pricing'), dict) else {}
                models[str(item['id'])] = {
                    'prompt': float(pr.get('prompt', 0) or 0),
                    'completion': float(pr.get('completion', 0) or 0),
                }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({'models': models}, ensure_ascii=False), encoding='utf-8')
        return len(models)

    def estimate_usd(self, model: str, usage: dict | None, *, price_map: dict | None = None) -> float:
        if not model or not isinstance(usage, dict):
            return 0.0
        pm = price_map if price_map is not None else self.load_map()
        pr = pm.get(model)
        if not pr:
            return 0.0
        pt = int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0)
        ct = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
        return round(pt * pr['prompt'] + ct * pr['completion'], 6)
