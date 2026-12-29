"""CLI entry point: python -m connector_neon.connector"""
import argparse

from ..campaign import load_campaign
from ..panel import PanelApi
from ..review import TwoStepReview
from ..runtime import DEFAULT_HOST, DEFAULT_PORT, resolve_paths
from ..store import open_store
from .pipeline import TurnPipeline
from .routing import PresetStore
from .server import start_server


def main() -> None:
    parser = argparse.ArgumentParser(description='Connector Neon HTTP server (default port 18735).')
    parser.add_argument('--host', default=DEFAULT_HOST)
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    parser.add_argument('--campaign', default='fodlan-oc-slice-01')
    args = parser.parse_args()

    paths = resolve_paths(campaign_id=args.campaign)
    db = open_store(paths.db_path, create=True, shared=True)
    campaign = load_campaign(paths.campaign_dir)
    presets = PresetStore(paths.presets_path)
    pipeline = TurnPipeline(
        db,
        campaign,
        presets,
        codex_exe=paths.codex_cli_path,
        semantic_model_dir=paths.semantic_model_dir,
        semantic_cache_path=paths.semantic_db_path,
    )
    review = TwoStepReview(pipeline)
    panel = PanelApi(pipeline, review)

    server = start_server(pipeline, panel, host=args.host, port=args.port)
    print(f'Connector Neon listening on http://{args.host}:{args.port} (panel: http://{args.host}:{args.port}/panel)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        db.close()


if __name__ == '__main__':
    main()
