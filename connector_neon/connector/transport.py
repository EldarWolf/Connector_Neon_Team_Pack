"""LLM transports for Connector Neon: HTTP API + Codex CLI (no Claude CLI)."""
import json
import os
from pathlib import Path
import ssl
import subprocess
import time
import urllib.error
import urllib.request

from .routing import RouteConfig

RETRYABLE_HTTP = frozenset({429, 502, 503, 504})
STRIPPED_API_ENV = ('OPENAI_API_KEY', 'OPENROUTER_API_KEY', 'ANTHROPIC_API_KEY')


class TransportError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def extract_assistant_content(response_json: dict) -> str:
    choices = response_json.get('choices') if isinstance(response_json, dict) else None
    if isinstance(choices, list) and choices:
        msg = choices[0].get('message') if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get('content'), str):
            return msg['content']
    return ''


def _normalize_completions_url(base_url: str) -> str:
    url = str(base_url or '').strip().rstrip('/')
    if not url:
        return ''
    if url.endswith('/chat/completions') or url.endswith('/completions'):
        return url
    if url.endswith('/v1') or url.endswith('/api/v1') or url.endswith('/openai/v1'):
        return url + '/chat/completions'
    return url


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if hasattr(ssl, 'OP_IGNORE_UNEXPECTED_EOF'):
        ctx.options |= ssl.OP_IGNORE_UNEXPECTED_EOF
    return ctx


def call_http_api(route: RouteConfig, body: dict, *, auth_header: str = '', max_retries: int = 2) -> dict:
    target_url = _normalize_completions_url(route.base_url)
    if not target_url:
        raise TransportError(f'Route {route.name!r} has no base_url.')
    payload = dict(body)
    if route.model:
        payload['model'] = route.model
    if route.max_tokens and route.max_tokens > 0:
        payload['max_tokens'] = int(route.max_tokens)
    if route.temperature is not None:
        payload['temperature'] = float(route.temperature)
    if 'reasoning' not in payload and route.reasoning and route.reasoning != 'auto':
        if route.reasoning in ('off', 'none', 'disabled'):
            payload['reasoning'] = {'enabled': False}
        elif route.reasoning in ('low', 'medium', 'high'):
            payload['reasoning'] = {'effort': route.reasoning}
    raw_bytes = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'ConnectorNeon/1.0 (OpenAI-Compatible)',
    }
    api_key = route.resolved_api_key()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    elif auth_header:
        headers['Authorization'] = auth_header
    if route.extra_headers:
        headers.update({str(k): str(v) for k, v in route.extra_headers.items()})

    ssl_ctx = _build_ssl_context() if target_url.lower().startswith('https://') else None
    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(target_url, data=raw_bytes, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=route.timeout_seconds, context=ssl_ctx) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in RETRYABLE_HTTP and attempt < max_retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            detail = exc.read().decode('utf-8', errors='replace')[:400]
            raise TransportError(f'HTTP {exc.code}: {detail}', status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise TransportError(f'Network error: {exc}') from exc
    raise TransportError(f'HTTP request failed: {last_err}')


def call_codex_cli(route: RouteConfig, body: dict, *, codex_exe: Path | None) -> dict:
    """Run one-shot Codex CLI call, stripping API-key env vars so subscription CLI never bills APIs."""
    if codex_exe is None or not Path(codex_exe).exists():
        raise TransportError('Codex CLI executable not found in runtime.')
    messages = body.get('messages') or []
    prompt_parts = []
    for m in messages:
        if isinstance(m, dict):
            role = str(m.get('role') or 'user').upper()
            prompt_parts.append(f'[{role}]\n{m.get("content", "")}')
    prompt_text = '\n\n'.join(prompt_parts)

    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_API_ENV}
    cmd = [str(codex_exe), 'exec', '--skip-git-repo-check']
    if route.model:
        cmd.extend(['-m', route.model])
    cmd.append('-')

    try:
        proc = subprocess.run(
            cmd,
            input=prompt_text,
            text=True,
            capture_output=True,
            timeout=route.timeout_seconds,
            env=env,
            encoding='utf-8',
            errors='replace',
        )
    except subprocess.TimeoutExpired as exc:
        raise TransportError(f'Codex CLI timed out after {route.timeout_seconds}s.') from exc

    if proc.returncode != 0:
        raise TransportError(f'Codex CLI exited {proc.returncode}: {proc.stderr[:400]}')

    content = proc.stdout.strip()
    return {
        'id': 'neon-codex',
        'object': 'chat.completion',
        'model': route.model or 'codex-cli',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': 'stop'}],
        'usage': {},
    }
