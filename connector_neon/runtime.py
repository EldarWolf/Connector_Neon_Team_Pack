"""Runtime paths for Connector Neon (port 18735, isolated data/, shared read-only runtime fallback)."""
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 18735


@dataclass(frozen=True)
class RuntimePaths:
    root: Path
    data_dir: Path
    db_path: Path
    semantic_db_path: Path
    backups_dir: Path
    logs_dir: Path
    presets_path: Path
    campaign_dir: Path
    semantic_model_dir: Path | None
    codex_cli_path: Path | None


def _find_first(candidates: list[Path]) -> Path | None:
    for path in candidates:
        if path and path.exists():
            return path
    return None


def resolve_paths(root: Path | str | None = None, *, campaign_id: str = 'fodlan-oc-slice-01') -> RuntimePaths:
    base = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get('NEON_DATA_DIR') or (base / 'data'))
    evo_runtime = base.parent / 'Connector_Evo' / 'runtime'

    semantic_model_dir = _find_first([
        base / 'runtime' / 'semantic-model',
        evo_runtime / 'semantic-model',
    ])
    codex_cli_path = _find_first([
        base / 'runtime' / 'codex-cli-0.166.0' / 'codex.exe',
        evo_runtime / 'codex-cli-0.166.0' / 'codex.exe',
    ])
    if codex_cli_path is None:
        # Check any codex-cli-* directory in local or Evo runtime
        for parent in (base / 'runtime', evo_runtime):
            if parent.exists():
                for child in sorted(parent.glob('codex-cli-*'), reverse=True):
                    exe = child / 'codex.exe'
                    if exe.exists():
                        codex_cli_path = exe
                        break
            if codex_cli_path is not None:
                break

    return RuntimePaths(
        root=base,
        data_dir=data_dir,
        db_path=data_dir / 'neon.sqlite3',
        semantic_db_path=data_dir / 'neon.semantic.sqlite3',
        backups_dir=data_dir / 'backups',
        logs_dir=data_dir / 'logs',
        presets_path=data_dir / 'presets.json',
        campaign_dir=base / 'campaign' / campaign_id,
        semantic_model_dir=semantic_model_dir,
        codex_cli_path=codex_cli_path,
    )
