"""PanelApi: full /panel UI & human-friendly CRUD REST API over Connector Neon's 9-entity model."""
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import parse_qs
import uuid

from ..air.save_scene import SnapshotUnavailable
from ..assemble import event_warmth
from ..connector.pricing import PriceCatalog
from ..director import DEFAULT_BREATHING_TURNS, replay_npc_states, resolve_present_actors
from ..director.road_event import ROAD_EVENT_KINDS, apply_road_event_to_live_scene, generate_road_event
from ..director.scene_director import is_auto_director_running, run_corrector_for_turn, run_scene_director
from ..memory import (
    active_commit,
    apply_belief_update,
    normalize_hook,
    resolve_hook,
    suppress_hook,
    write_commit,
)
from ..memory.address import normalize_address, read_address, set_address
from ..memory.model import utc_now
from ..migrate.import_presets import import_evo_presets
from ..observe import clear_scene_corrections, resolve_scene_roster, set_scene_corrections
from ..director.scene_context import scene_turns
from ..observe.cache import cache_stats, recent_writer_cache
from ..review.arc_studio import ArcStudio, format_arc_event_text
from ..review.context_auditor import apply_context_audit_fix, audit_live_scene_context
from ..review.fact_studio import FactStudio
from ..review.maintenance import MemoryMaintenance, cluster_episodes_by_scene
from ..review.memory_audit import audit_tainted_memory, retire_tainted_episode
from ..review.suggesters import SuggesterEngine, audit_npc_beliefs
from ..store import backup_database, node_text, text_node, transaction
from ..story import (
    StoryScreenwriter,
    delete_line,
    delete_node,
    ensure_story_graph,
    upsert_line,
    upsert_node,
)
from ..world import LocationCatalog, WEEKDAYS_RU, agenda_lines, clock_summary
from ..world.clocks import extract_clocks
from ..world.day_tick import commitments_due, game_day, remember_day, valid_day
from ..story.matcher import launch_mode, readiness
from ..story.session import compatible_brief, detach_session
from ..world.conflicts import delete_conflict, list_conflicts, save_conflict
from ..world.living_world import (
    list_bonds,
    list_contacts_for_actor,
    list_lives,
    list_offscreen_bundle,
    list_reputation_circles,
    save_bond,
    save_reputation,
    toggle_secret_clue,
)
from ..world.pacing import normalize_contract, normalize_ego
from ..world.quests import list_quests as list_quests_items
from ..world.wardrobe import (
    GEAR_TAGS,
    OUTFIT_TAGS,
    extract_visual_and_outfit_via_llm,
    find_latest_native_details,
    get_actor_visual,
    normalize_gear,
    normalize_wardrobe,
)
from .air_scene import apply_air_scene, compare_air_scene
from .arc_studio import get_studio_job, handle_arc_studio, list_studio_jobs
from .fact_studio import get_fact_studio_job, handle_fact_studio, list_fact_studio_jobs
from .day_tick import day_status, handle_day_tick
from .lore import catalog as lore_catalog, handle_lore
from .keepsakes import catalog as keepsake_catalog, handle_keepsakes
from .quests import catalog as quests_catalog, handle_quests
from .rumors import catalog as rumors_catalog, handle_rumors, offscreen_to_rumor
from .trace_diff import trace_diff
from .story_bridge import matches, story_action, story_context
from .ui import render_panel_html

MEMORY_DOMAINS = (
    'characters',
    'beliefs',
    'episodes',
    'knowledge',
    'commitments',
    'hooks',
    'rumors',
    'letters',
    'world_state',
)


class PanelApi:
    def __init__(self, pipeline, review, *, backups_dir: Path | None = None):
        self.pipeline = pipeline
        self.review = review
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view
        self.screenwriter = StoryScreenwriter(pipeline)
        self.maintenance = MemoryMaintenance(pipeline)
        self.arc_studio = ArcStudio(pipeline)
        self.fact_studio = FactStudio(pipeline)
        self.suggesters = SuggesterEngine(pipeline)
        data_root = Path(self.pipeline.presets.path).parent
        evo_prices = Path(__file__).resolve().parent.parent.parent.parent / 'Connector_Evo' / 'data' / 'openrouter-prices.json'
        self.prices = PriceCatalog(data_root / 'openrouter-prices.json', evo_fallback=evo_prices)
        self.backups_dir = backups_dir or (data_root / 'backups')
        self._legacy_usage = lru_cache(maxsize=256)(self._read_legacy_usage)

    def handle_get(self, path: str, query: str) -> tuple[int, str, bytes]:
        if path in ('/', '/panel', '/panel/evo', '/panel/memory', '/panel/review', '/panel/routes', '/panel/trace'):
            html = render_panel_html(
                campaign_title=self.pipeline.campaign.title,
                protagonist_name=self.pipeline.campaign.protagonist.name,
                protagonist_id=self.pipeline.campaign.protagonist.id,
            )
            return 200, 'text/html; charset=utf-8', html.encode('utf-8')

        qs = parse_qs(query or '')
        if path == '/panel/api/lore':
            return self._json(200, lore_catalog(self.pipeline))
        if path == '/panel/api/keepsakes':
            return self._json(200, keepsake_catalog(self.pipeline))
        if path == '/panel/api/rumors':
            return self._json(200, rumors_catalog(self.pipeline))
        if path == '/panel/api/quests':
            return self._json(200, quests_catalog(self.pipeline))
        if path in ('/panel/api/state', '/panel/api/today'):
            return self._json(200, self._get_overview())
        if path == '/panel/api/presets':
            return self._json(200, self._get_presets_redacted())
        if path == '/panel/api/trace/diff':
            return self._json(*trace_diff(self.pipeline, qs.get('a', [''])[0], qs.get('b', [''])[0]))
        if path == '/panel/api/trace':
            limit = int((qs.get('limit') or ['20'])[0])
            return self._json(200, self._get_traces(limit=limit))
        if path == '/panel/api/review/jobs':
            return self._json(200, {'jobs': self.review.list_jobs(limit=25)})
        if path == '/panel/api/review/turns':
            limit = int((qs.get('limit') or ['80'])[0])
            return self._json(200, self._get_review_turns(limit=limit))
        if path == '/panel/api/chronicle':
            try:
                before = int(qs['before'][0]) if 'before' in qs else None
            except ValueError:
                return self._json(400, {'error': 'Нужен номер хода.'})
            page = self._get_review_turns(limit=61, before_seq=before)['turns']
            return self._json(200, {
                'turns': [{k: t[k] for k in ('seq', 'game_clock', 'place_key', 'story', 'edited')}
                          for t in page[:60] if t['status'] in ('applied', 'applied_reviewed')
                          and t['story'].strip() and not t['story'].lstrip().startswith(('{', '```json'))],
                'before': page[59]['seq'] if len(page) > 60 else None,
            })
        if path == '/panel/api/review/audit':
            return self._json(200, audit_tainted_memory(self.pipeline))
        if path == '/panel/api/call/detail':
            cid = (qs.get('id') or [''])[0]
            return self._get_call_detail(cid)
        if path == '/panel/api/dispatch/detail':
            did = int((qs.get('id') or ['0'])[0] or 0)
            return self._get_dispatch_detail(did)
        if path == '/panel/api/dispatcher':
            limit = int((qs.get('limit') or ['100'])[0])
            return self._json(200, self._get_dispatcher(limit=limit))
        if path == '/panel/api/living-world':
            return self._json(200, self._get_living_world())
        if path == '/panel/api/conflicts':
            return self._json(200, self._get_conflicts())
        if path == '/panel/api/suggest/jobs':
            return self._json(200, self._get_suggest_jobs())
        if path == '/panel/api/review/source':
            return self._json(200, self.review.build_source_snapshot(max_turns=15))
        if path == '/panel/api/review/job':
            jid = (qs.get('id') or [''])[0]
            return self._get_job_detail(jid)
        if path == '/panel/api/characters/catalog':
            return self._json(200, self._get_characters_catalog())
        if path == '/panel/api/story/matches':
            with self.pipeline.db_lock:
                return self._json(200, story_context(self)[1])
        if path == '/panel/api/story/graph':
            return self._json(200, self._get_story_graph())
        if path == '/panel/api/live-scene':
            return self._json(200, self._get_live_scene())
        if path == '/panel/api/live-scene/air-snapshot':
            try:
                return self._json(200, compare_air_scene(self))
            except SnapshotUnavailable as exc:
                return self._json(409, {'error': str(exc)})
        if path == '/panel/api/calendar':
            return self._json(200, self._get_calendar())
        if path == '/panel/api/locations':
            return self._json(200, self._get_locations())
        if path == '/panel/api/protagonist':
            return self._json(200, self._get_protagonist())
        if path == '/panel/api/world-clocks':
            return self._json(200, self._get_world_clocks())
        if path == '/panel/api/day-tick/status':
            return self._json(200, day_status(self.pipeline, banner=qs.get('banner') == ['1']))
        if path == '/panel/api/pacing':
            return self._json(200, self._get_pacing())
        if path == '/panel/api/maintenance':
            return self._json(200, self._get_maintenance())
        if path == '/panel/api/arc-studio/jobs':
            limit = int((qs.get('limit') or ['20'])[0])
            return self._json(200, list_studio_jobs(self.arc_studio, limit=limit))
        if path == '/panel/api/arc-studio/job':
            jid = (qs.get('id') or [''])[0]
            code, payload = get_studio_job(self.arc_studio, jid)
            return self._json(code, payload)
        if path == '/panel/api/fact-studio/jobs':
            limit = int((qs.get('limit') or ['20'])[0])
            return self._json(200, list_fact_studio_jobs(self.fact_studio, limit=limit))
        if path == '/panel/api/fact-studio/job':
            jid = (qs.get('id') or [''])[0]
            code, payload = get_fact_studio_job(self.fact_studio, jid)
            return self._json(code, payload)
        if path.startswith('/panel/api/memory/'):
            domain = path.removeprefix('/panel/api/memory/').strip('/')
            return self._get_memory_domain(domain)

        return self._json(404, {'error': f'Unknown panel path: {path}'})

    def handle_post(self, path: str, body: dict) -> tuple[int, dict]:
        if path.startswith(('/panel/api/day-tick/', '/panel/api/world-clocks/', '/panel/api/memory/clock/')):
            return handle_day_tick(self.pipeline, path, body)
        if path.startswith('/panel/api/keepsakes/'):
            return handle_keepsakes(self.pipeline, path.removeprefix('/panel/api/keepsakes/'), body)
        if path.startswith('/panel/api/lore/'):
            return handle_lore(self.pipeline, path.removeprefix('/panel/api/lore/'), body)
        if path.startswith('/panel/api/rumors/'):
            return handle_rumors(self.pipeline, path.removeprefix('/panel/api/rumors/'), body)
        if path.startswith('/panel/api/quests/'):
            return handle_quests(self.pipeline, path.removeprefix('/panel/api/quests/'), body)
        if path.startswith('/panel/api/arc-studio/'):
            return handle_arc_studio(self.arc_studio, path.removeprefix('/panel/api/arc-studio/'), body)
        if path.startswith('/panel/api/fact-studio/'):
            return handle_fact_studio(self.fact_studio, path.removeprefix('/panel/api/fact-studio/'), body)
        if path in ('/panel/api/presets', '/panel/api/presets/save'):
            return self._save_presets(body)
        if path == '/panel/api/presets/upsert':
            return self._upsert_preset(body)
        if path == '/panel/api/presets/delete':
            return self._delete_preset(body)
        if path == '/panel/api/settings/story-length':
            return self._save_story_length(body)
        if path == '/panel/api/scene/update':
            return self._update_scene(body)
        if path == '/panel/api/scene/audit-context':
            try:
                res = audit_live_scene_context(self.pipeline, focus_hint=str(body.get('focus_hint') or ''))
                return 200, res
            except Exception as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/scene/audit-context/apply-fix':
            try:
                res = apply_context_audit_fix(self.pipeline, body.get('fix') or {})
                return 200, res
            except ValueError as exc:
                return 400, {'error': str(exc)}
            except Exception as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/live-scene/air-snapshot/apply':
            return apply_air_scene(self, body)
        if path == '/panel/api/scene/corrections':
            return self._save_scene_corrections(body)
        if path == '/panel/api/scene/reset':
            return self._reset_scene_corrections()
        if path == '/panel/api/character/save':
            return self._save_character(body)
        if path == '/panel/api/belief/save':
            return self._save_belief(body)
        if path == '/panel/api/belief/delete':
            return self._delete_belief(body)
        if path == '/panel/api/hook/save':
            return self._save_hook(body)
        if path == '/panel/api/hook/delete':
            return self._delete_hook(body)
        if path == '/panel/api/hooks/action':
            return self._hook_quick_action(body)
        if path == '/panel/api/episode/add':
            return self._add_episode(body)
        if path == '/panel/api/episode/edit':
            return self._edit_episode(body)
        if path == '/panel/api/knowledge/save':
            return self._save_knowledge(body)
        if path == '/panel/api/commitment/save':
            return self._save_commitment(body)
        if path == '/panel/api/rumor/save':
            return self._save_rumor(body)
        if path == '/panel/api/letter/save':
            return self._save_letter(body)
        if path == '/panel/api/review/run':
            cids = body.get('call_ids')
            hint = str(body.get('operator_hint') or '')
            draft = self.review.run_review(
                call_ids=cids if isinstance(cids, list) and cids else None,
                operator_hint=hint,
            )
            return 200, {'status': 'draft', 'job': draft}
        if path == '/panel/api/review/regenerate':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            try:
                draft = self.review.regenerate_job(jid, operator_hint=str(body.get('operator_hint') or ''))
                return 200, {'status': 'draft', 'job': draft}
            except KeyError as exc:
                return 404, {'error': str(exc)}
            except (ValueError, RuntimeError) as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/review/revert':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            raw_exp = body.get('expected_commit')
            exp = int(raw_exp) if raw_exp is not None else None
            try:
                res = self.review.revert_accepted_job(jid, expected_commit=exp)
                return 200, res
            except KeyError as exc:
                return 404, {'error': str(exc)}
            except RuntimeError as exc:
                msg = str(exc)
                if msg.startswith('CONFLICT:'):
                    return 409, {'error': 'Точка памяти изменилась. Обнови страницу.', 'active_commit': int(msg.split(':', 1)[1])}
                return 400, {'error': msg}
            except ValueError as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/review/confirm-turn':
            cid = str(body.get('call_id') or '').strip()
            story = str(body.get('story') or '')
            if not cid:
                return 400, {'error': 'call_id is required.'}
            self.pipeline.ledger.manual_confirm(cid, story)
            return 200, {'status': 'confirmed'}
        if path == '/panel/api/review/draft-edit':
            jid = str(body.get('job_id') or '')
            draft = body.get('draft')
            if not jid or not isinstance(draft, dict):
                return 400, {'error': 'job_id and draft are required.'}
            self.review.update_draft(jid, draft)
            return 200, {'status': 'saved'}
        if path == '/panel/api/review/audit-losses':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            try:
                draft = self.review.run_loss_audit(jid)
                return 200, {'status': 'audited', 'job': draft}
            except KeyError as exc:
                return 404, {'error': str(exc)}
            except (ValueError, RuntimeError) as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/review/audit-losses/apply':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            try:
                draft, added = self.review.apply_loss_audit(
                    jid,
                    finding_id=str(body.get('finding_id') or '').strip(),
                    apply_all=bool(body.get('apply_all', False)),
                )
                return 200, {'status': 'applied', 'job': draft, 'added': added}
            except KeyError as exc:
                return 404, {'error': str(exc)}
            except (ValueError, RuntimeError) as exc:
                return 400, {'error': str(exc)}
        if path == '/panel/api/review/audit/retire':
            ev_id = int(body.get('event_id'))
            cid = retire_tainted_episode(self.pipeline, ev_id)
            return 200, {'status': 'retired', 'commit_id': cid}
        if path == '/panel/api/review/accept':
            jid = str(body.get('job_id') or '')
            expected = body.get('expected_commit')
            selected = body.get('selected')
            try:
                unlocked = []
                cid = self.review.accept_job(jid, expected_commit=int(expected) if expected is not None else None,
                                             selected=selected, unlocked=unlocked)
            except (ValueError, RuntimeError) as exc:
                return 409, {'error': str(exc)}
            return 200, {'status': 'accepted', 'commit_id': cid, 'unlocked': unlocked}
        if path == '/panel/api/review/discard':
            jid = str(body.get('job_id') or '')
            ok = self.review.discard_job(jid)
            return 200, {'status': 'discarded' if ok else 'unchanged'}
        if path == '/panel/api/backup':
            return self._run_backup()
        if path == '/panel/api/story/line/save':
            return self._story_save_line(body)
        if path == '/panel/api/story/line/delete':
            return self._story_delete_line(body)
        if path == '/panel/api/story/node/save':
            return self._story_save_node(body)
        if path == '/panel/api/story/node/delete':
            return self._story_delete_node(body)
        if path in ('/panel/api/story/node/status', '/panel/api/story/node/activate-live',
                    '/panel/api/story/node/snooze', '/panel/api/story/node/arm', '/panel/api/story/settings'):
            return story_action(self, path, body)
        if path == '/panel/api/story/board':
            return self._story_save_board(body)
        if path == '/panel/api/story/screenwriter/run':
            return self._story_screenwriter_run(body)
        if path == '/panel/api/story/screenwriter/take':
            return self._story_screenwriter_take(body)
        if path == '/panel/api/story/screenwriter/discard':
            return self._story_screenwriter_discard(body)
        if path == '/panel/api/live-scene/beats':
            return self._live_scene_save_beats(body)
        if path == '/panel/api/live-scene/npc-state':
            return self._live_scene_save_npc_state(body)
        if path == '/panel/api/live-scene/turn-minutes':
            return self._live_scene_turn_minutes(body)
        if path == '/panel/api/live-scene/meta':
            return self._live_scene_save_meta(body)
        if path == '/panel/api/live-scene/director':
            return self._live_scene_run_director(body)
        if path == '/panel/api/live-scene/road-event':
            return self._live_scene_road_event(body)
        if path == '/panel/api/live-scene/corrector':
            return self._live_scene_run_corrector(body)
        if path == '/panel/api/live-scene/close':
            return self._live_scene_close(body)
        if path == '/panel/api/bond/save':
            return self._bond_save(body)
        if path == '/panel/api/bond/delete':
            return self._bond_delete(body)
        if path == '/panel/api/reputation/save':
            return self._reputation_save(body)
        if path == '/panel/api/life/save':
            return self._life_save(body)
        if path == '/panel/api/life/delete':
            return self._life_delete(body)
        if path == '/panel/api/conflict/save':
            return self._conflict_save(body)
        if path == '/panel/api/conflict/delete':
            return self._conflict_delete(body)
        if path == '/panel/api/secret/clue':
            return self._secret_clue_toggle(body)
        if path == '/panel/api/find/toggle':
            return self._find_toggle(body)
        if path == '/panel/api/offscreen/save':
            return self._offscreen_save(body)
        if path == '/panel/api/offscreen/delete':
            return self._offscreen_delete(body)
        if path == '/panel/api/offscreen/to-rumor':
            return self._offscreen_to_rumor(body)
        if path == '/panel/api/suggest/run':
            return self._suggest_run(body)
        if path == '/panel/api/suggest/accept':
            return self._suggest_accept(body)
        if path == '/panel/api/suggest/discard':
            return self._suggest_discard(body)
        if path == '/panel/api/belief/compress':
            return self._belief_compress(body)
        if path == '/panel/api/belief/compress-accept':
            return self._belief_compress_accept(body)
        if path == '/panel/api/prices/refresh':
            count = self.prices.refresh_from_openrouter()
            return 200, {'status': 'ok', 'models': count}
        if path == '/panel/api/calendar/anchor':
            return self._calendar_save_anchor(body)
        if path == '/panel/api/calendar/entry':
            return self._calendar_save_entry(body)
        if path == '/panel/api/locations/save':
            return self._locations_save_node(body)
        if path == '/panel/api/episode/flag':
            return self._episode_toggle_flag(body)
        if path == '/panel/api/protagonist/status':
            return self._protagonist_save_status(body)
        if path == '/panel/api/protagonist/wardrobe':
            return self._protagonist_save_wardrobe(body)
        if path == '/panel/api/protagonist/gear':
            return self._protagonist_save_gear(body)
        if path == '/panel/api/protagonist/fact':
            return self._protagonist_save_fact(body)
        if path == '/panel/api/character/baseline':
            return self._character_save_baseline(body)
        if path == '/panel/api/character/visual':
            return self._character_save_visual(body)
        if path == '/panel/api/character/gear':
            return self._character_save_gear(body)
        if path == '/panel/api/character/visual/extract-air':
            return self._character_extract_air_visual(body)
        if path == '/panel/api/wardrobe/switch':
            return self._wardrobe_switch(body)
        if path == '/panel/api/wardrobe/batch-tag':
            return self._wardrobe_batch_tag(body)
        if path == '/panel/api/gear/toggle':
            return self._gear_toggle(body)
        if path == '/panel/api/gear/batch-preset':
            return self._gear_batch_preset(body)
        if path == '/panel/api/pacing/save':
            return self._pacing_save(body)
        if path == '/panel/api/maintenance/arc':
            return self._maint_arc(body)
        if path == '/panel/api/maintenance/arc/update':
            return self._maint_arc_update(body)
        if path == '/panel/api/maintenance/arc/unfold':
            return self._maint_arc_unfold(body)
        if path == '/panel/api/maintenance/condense':
            return self._maint_condense(body)
        if path == '/panel/api/maintenance/accept':
            return self._maint_accept(body)
        if path == '/panel/api/maintenance/discard':
            return self._maint_discard(body)
        if path == '/panel/api/presets/import-evo':
            return self._import_evo_presets(body)
        if path.startswith('/panel/api/memory/'):
            domain = path.removeprefix('/panel/api/memory/').strip('/')
            return self._update_memory_domain(domain, body)
        return 404, {'error': f'Unknown panel POST path: {path}'}

    def _json(self, status: int, payload) -> tuple[int, str, bytes]:
        return status, 'application/json; charset=utf-8', json.dumps(payload, ensure_ascii=False).encode('utf-8')

    def _get_presets_redacted(self) -> dict:
        data = self.pipeline.presets.load()
        out_presets = {}
        for name, cfg in (data.get('presets') or {}).items():
            if isinstance(cfg, dict):
                copy = dict(cfg)
                has_key = bool(copy.get('api_key'))
                copy['has_api_key'] = has_key
                copy['api_key'] = ''
                out_presets[name] = copy
        return {
            'active': data.get('active') or {},
            'turn_timeout': int(data.get('turn_timeout', 180) or 180),
            'max_context_chars': int(data.get('max_context_chars', 80000) or 80000),
            'corrector_enabled': bool(data.get('corrector_enabled', True)),
            'corrector_every_n_turns': int(data.get('corrector_every_n_turns', 1) or 1),
            'auto_director_enabled': bool(data.get('auto_director_enabled', True)),
            'selector_mode': str(data.get('selector_mode') or 'off'),
            'post_audit_mode': data.get('post_audit_mode', 'off'),
            'prose_mode': bool(data.get('prose_mode', True)),
            'spotlight': bool(data.get('spotlight', True)),
            'story_length_mode': str(data.get('story_length_mode') or 'standard'),
            'history_isolation': str(data.get('history_isolation') or 'auto'),
            'presets': out_presets,
        }

    def _scene_source(self):
        """Return the last AIR request on this branch and whether a later edit replaced its roster."""
        row = self.db.execute(
            "WITH RECURSIVE branch(id,parent_id,origin) AS ("
            " SELECT id,parent_id,origin FROM commits WHERE id=? UNION ALL "
            " SELECT c.id,c.parent_id,c.origin FROM commits c JOIN branch b ON c.id=b.parent_id), "
            "edit AS (SELECT MAX(id) AS last_edit FROM branch WHERE origin IN ('panel:scene','panel:air_scene')) "
            "SELECT request_node,id,seq,created_at,status,commit_id,last_edit FROM edit "
            "LEFT JOIN calls ON adapted=1 AND commit_id IN (SELECT id FROM branch) "
            "ORDER BY seq DESC LIMIT 1", (active_commit(self.db),)
        ).fetchone()
        # A turn made AT the edited commit already has a newer AIR header.
        return (row[:5] if row[1] else None), (row[6] or 0) > (row[5] or 0)

    def _compute_live_roster(self, state: dict, cards: dict, scene_row=None):
        request, edited = self._scene_source()
        scene = state.get('scene') or {}
        # An open session can outlive a rollback or a change of place and roster.
        if edited or (not request and self.db.execute('SELECT 1 FROM calls WHERE adapted=1 LIMIT 1').fetchone()):
            scene_row = None
        place_key = str((scene_row and scene_row[1]) or scene.get('location') or '')
        in_game = json.loads(scene_row[2] or '[]') if scene_row else list(scene.get('present') or [])
        if not edited and request and request[0]:
            try:
                from ..air.request import parse_request
                rb = self.tree.get(text_node(request[0]))
                if isinstance(rb, str):
                    rb = json.loads(rb)
                pr = parse_request(rb) if isinstance(rb, dict) else None
                if pr and pr.scene:
                    in_game = resolve_present_actors(pr.scene.names, state, self.pipeline.campaign, cards)
                    place_key = pr.scene.place_key or place_key
            except Exception:
                pass
        roster_info = resolve_scene_roster(place_key=place_key, observed_actors=in_game, state=state)
        return place_key, roster_info, request

    def _get_overview(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            events_count = len(self.view.events(cid)) if cid is not None else 0
            cards_count = len(cards)
            scene_row = self.db.execute(
                "SELECT id, place_key, roster_json, brief_json FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            calls_count = self.db.execute('SELECT COUNT(*) FROM calls').fetchone()[0]
            hooks = state.get('hooks') or {}
            active_hooks = sum(1 for h in hooks.values() if isinstance(h, dict) and h.get('status') in ('active', 'touched'))
            rmeta = state.get('review_meta') or {}
            st_map = self.pipeline.ledger.statuses(
                accepted_calls=set(rmeta.get('accepted_calls') or []),
                undo_calls=set(rmeta.get('undo_calls') or []),
            )
            unreviewed_count = sum(1 for v in st_map.values() if v == 'applied')
            jobs = self.review.list_jobs(limit=5)
            place_key, roster_info, _ = self._compute_live_roster(state, cards, scene_row)
            story = matches(self.pipeline, cid, state, cards, place_key, roster_info.effective)
            return {
                'matching_story_nodes': story['matching_nodes'],
                'active_story_nodes': story['active_nodes'],
                'story_mode': story['mode'],
                'story_day': story['current_day'],
                'service': 'connector_neon',
                'campaign': {
                    'id': self.pipeline.campaign.id,
                    'title': self.pipeline.campaign.title,
                    'factions': self.pipeline.campaign.factions,
                },
                'protagonist': {
                    'id': self.pipeline.campaign.protagonist.id,
                    'name': self.pipeline.campaign.protagonist.name,
                },
                'active_commit': cid,
                'scene': state.get('scene') or {},
                'place_key': place_key,
                'roster_info': roster_info.to_dict(),
                'story_length_mode': str(self.pipeline.presets.load().get('story_length_mode') or 'standard'),
                'unreviewed_turns': unreviewed_count,
                'recent_jobs': jobs,
                'counts': {
                    'characters': len((state.get('characters') or {}).get('sheets') or {}),
                    'cards': cards_count,
                    'beliefs': sum(len(v) for v in (state.get('beliefs') or {}).values() if isinstance(v, dict)),
                    'episodes': events_count,
                    'knowledge': len((state.get('knowledge') or {}).get('items') or {}),
                    'commitments': len((state.get('commitments') or {}).get('items') or {}),
                    'hooks_active': active_hooks,
                    'hooks_total': len(hooks),
                    'rumors': len((state.get('rumors') or {}).get('items') or {}),
                    'quests_active': len([
                        q for q in (((state.get('world_state') or {}).get('quests') or {}).get('items') or {}).values()
                        if isinstance(q, dict) and q.get('status', 'active') == 'active'
                    ]),
                    'letters': len(state.get('letters') or {}),
                    'calls': calls_count,
                },
                'open_scene': {
                    'id': scene_row[0],
                    'place_key': place_key,
                    'roster': roster_info.effective,
                    'brief': json.loads(scene_row[3]),
                } if scene_row else None,
            }

    def _get_characters_catalog(self) -> dict:
        """Unified character view: sheets + cards + beliefs + hooks per actor for the Master-Detail UI."""
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            sheets = (state.get('characters') or {}).get('sheets') or {}
            baselines = (state.get('characters') or {}).get('baselines') or {}
            beliefs_root = state.get('beliefs') or {}
            hooks_root = state.get('hooks') or {}
            factions = self.pipeline.campaign.factions

            all_ids = sorted(set(sheets.keys()) | set(cards.keys()) | set(beliefs_root.keys()))
            items = []
            for aid in all_ids:
                sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
                card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                name = str(card.get('name') or sheet.get('name') or aid)
                group = str(card.get('group') or card.get('faction') or sheet.get('faction') or 'other')
                group_label = factions.get(group, group if group != 'other' else 'Прочие')
                actor_beliefs = beliefs_root.get(aid) if isinstance(beliefs_root.get(aid), dict) else {}
                actor_hooks = [
                    {**h, 'id': hid}
                    for hid, h in hooks_root.items()
                    if isinstance(h, dict) and h.get('actor_id') == aid
                ]
                # Extract summary from Neon or migrated Evo fields (`card.profile`, `sheet.fields`)
                fields_map = sheet.get('fields') if isinstance(sheet.get('fields'), dict) else {}
                fields_text = '\n'.join(
                    f'{fk}: {fv}' for fk, fv in fields_map.items() if isinstance(fv, str) and fv.strip()
                )
                summary = str(
                    sheet.get('summary')
                    or card.get('profile')
                    or card.get('summary')
                    or card.get('description')
                    or fields_text
                    or ''
                )
                rels_map = sheet.get('relationships') if isinstance(sheet.get('relationships'), dict) else {}
                prot_rel = rels_map.get(self.pipeline.campaign.protagonist.id)
                if isinstance(prot_rel, dict):
                    prot_rel = str(prot_rel.get('text') or prot_rel.get('summary') or '').strip()
                elif isinstance(prot_rel, str):
                    prot_rel = prot_rel.strip()
                else:
                    prot_rel = ''
                short_rel = str(sheet.get('relationship') or sheet.get('attitude') or '').strip()
                if prot_rel and short_rel and short_rel not in prot_rel and prot_rel not in short_rel:
                    relationship = f'{prot_rel}\n\n[Недавняя заметка]: {short_rel}'
                else:
                    relationship = prot_rel or short_rel
                current_goal = str(
                    sheet.get('current_goal')
                    or sheet.get('motivation')
                    or fields_map.get('goal')
                    or fields_map.get('focus')
                    or fields_map.get('цель')
                    or ''
                )
                items.append({
                    'id': aid,
                    'name': name,
                    'group': group,
                    'group_label': group_label,
                    'has_sheet': aid in sheets,
                    'has_card': aid in cards,
                    'summary': summary,
                    'relationship': relationship,
                    'protagonist_address': (read_address(sheet) if aid != self.pipeline.campaign.protagonist.id else None),
                    'current_goal': current_goal,
                    'baseline': baselines.get(aid) if isinstance(baselines.get(aid), dict) else {},
                    'contacts': list_contacts_for_actor(state, aid),
                    'beliefs': actor_beliefs,
                    'hooks': actor_hooks,
                })
            return {'commit_id': cid, 'characters': items, 'outfit_tags': OUTFIT_TAGS, 'gear_tags': GEAR_TAGS}

    def _get_traces(self, *, limit: int = 20) -> dict:
        with self.pipeline.db_lock:
            rows = self.db.execute(
                'SELECT c.id, c.seq, c.status, c.created_at, t.trace_node, d.place_key, d.roster_json, d.hooks_offered_json, c.usage_node '
                'FROM calls c '
                'LEFT JOIN call_context_traces t ON t.call_id = c.id '
                'LEFT JOIN director_log d ON d.call_id = c.id '
                'ORDER BY c.seq DESC LIMIT ?',
                (limit,),
            ).fetchall()
            items = []
            for cid, seq, status, created_at, tnode, place_key, roster_j, hooks_j, usage in rows:
                items.append({
                    'call_id': cid,
                    'seq': seq,
                    'status': status,
                    'created_at': created_at,
                    'place_key': place_key or '',
                    'roster': json.loads(roster_j) if roster_j else [],
                    'hooks_offered': json.loads(hooks_j) if hooks_j else [],
                    'trace': self._trace_with_usage(tnode, usage),
                })
            return {'traces': items}

    def _trace_with_usage(self, node, usage):
        trace = self.tree.get(text_node(node)) if node else None
        if isinstance(trace, dict) and 'cache_stats' not in trace and usage:
            return {**trace, 'cache_stats': cache_stats(self.tree.get(text_node(usage)))}
        return trace

    def _get_job_detail(self, job_id: str) -> tuple[int, str, bytes]:
        with self.pipeline.db_lock:
            row = self.db.execute(
                'SELECT id, commit_id, kind, status, output_node, error, created_at, accepted_commit_id '
                'FROM assistant_jobs WHERE id=?',
                (job_id,),
            ).fetchone()
            if row is None:
                return self._json(404, {'error': 'job_not_found'})
            return self._json(200, {
                'id': row[0],
                'commit_id': row[1],
                'kind': row[2],
                'status': row[3],
                'output': self.tree.get(text_node(row[4])) if row[4] else None,
                'error': row[5],
                'created_at': row[6],
                'accepted_commit_id': row[7],
            })

    def _get_memory_domain(self, domain: str) -> tuple[int, str, bytes]:
        if domain not in MEMORY_DOMAINS:
            return self._json(404, {'error': f'Unknown memory domain {domain!r}', 'domains': MEMORY_DOMAINS})
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            if domain == 'episodes':
                events = self.view.events(cid) if cid is not None else []
                cur_day = str((state.get('scene') or {}).get('clock') or '')[:10]
                if not cur_day:
                    last_req = self.db.execute('SELECT request_node FROM calls WHERE adapted=1 ORDER BY seq DESC LIMIT 1').fetchone()
                    if last_req and last_req[0]:
                        try:
                            from ..air.request import parse_request
                            rb = self.tree.get(text_node(last_req[0]))
                            if isinstance(rb, str):
                                rb = json.loads(rb)
                            pr = parse_request(rb) if isinstance(rb, dict) else None
                            if pr and pr.clock and pr.clock.date:
                                cur_day = pr.clock.date
                        except Exception:
                            pass
                cur_day = cur_day or self.pipeline.campaign.calendar.default_date
                imp_raw = (state.get('episodes') or {}).get('important_memories') or []
                imp_set = set(imp_raw.keys()) if isinstance(imp_raw, dict) else set(imp_raw)
                enriched = []
                for ev in events:
                    w = event_warmth(ev, cur_day, important_ids=imp_set, leap_years=self.pipeline.campaign.calendar.leap_years)
                    is_imp = bool(ev.get('important')) or (ev.get('id') in imp_set) or (str(ev.get('id')) in imp_set)
                    enriched.append({**ev, 'important': is_imp, 'warmth_pct': round(w * 100) if w is not None else None})
                return self._json(200, {
                    'commit_id': cid,
                    'current_day': cur_day,
                    'events': enriched,
                    'links': self.view.links(cid) if cid is not None else {},
                    'meta': state.get('episodes') or {},
                })
            if domain == 'characters':
                return self._json(200, {
                    'commit_id': cid,
                    'characters': state.get('characters') or {},
                    'cards': self.view.cards(cid) if cid is not None else {},
                })
            if domain == 'commitments':
                raw_c = state.get('commitments') or {}
                items = dict(raw_c.get('items') or {})
                events_by_id = {int(e['id']): e for e in self.view.events(cid, include_retired=True) if e.get('id') is not None}
                enriched = {}
                for k, v in items.items():
                    if not isinstance(v, dict):
                        enriched[k] = v
                        continue
                    copy_v = dict(v)
                    if not (copy_v.get('text') or copy_v.get('summary') or copy_v.get('reminder') or copy_v.get('what') or copy_v.get('deed')):
                        # Resolve text from linked memory_event for Evo `promise:<event_id>` entries
                        suffix = k.split(':', 1)[1] if ':' in k else k
                        if suffix.isdigit() and int(suffix) in events_by_id:
                            ev = events_by_id[int(suffix)]
                            copy_v['text'] = str(ev.get('text') or ev.get('summary') or '')
                            copy_v['linked_event_id'] = int(suffix)
                    enriched[k] = copy_v
                return self._json(200, {'commit_id': cid, 'commitments': {**raw_c, 'items': enriched}})
            if domain == 'knowledge':
                raw_k = state.get('knowledge') or {}
                world_items = {
                    k: v for k, v in (raw_k.get('items') or {}).items()
                    if not (isinstance(v, dict) and v.get('source_domain') == 'protagonist_facts')
                }
                return self._json(200, {'commit_id': cid, 'knowledge': {**raw_k, 'items': world_items}})
            return self._json(200, {'commit_id': cid, domain: state.get(domain)})

    # ---- Granular human-friendly CRUD POST handlers ----

    def _update_scene(self, body: dict) -> tuple[int, dict]:
        location = str(body.get('location') or '').strip()
        clock = str(body.get('clock') or '').strip()
        present = [str(x).strip() for x in (body.get('present') or []) if str(x).strip()]
        tags = [str(x).strip().lower() for x in (body.get('context_tags') or []) if str(x).strip()]

        def mutate(state: dict):
            scene = state.setdefault('scene', {})
            if location:
                scene['location'] = location
            if clock:
                remember_day(state, scene.get('clock'), clock, self.pipeline.campaign.calendar)
                scene['clock'] = clock
            scene['present'] = present
            scene['context_tags'] = tags

        cid = write_commit(self.db, self.tree, mutate, origin='panel:scene', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _save_scene_corrections(self, body: dict) -> tuple[int, dict]:
        place_key = str(body.get('place_key') or '').strip()
        added = [str(x).strip() for x in (body.get('added') or []) if str(x).strip()]
        removed = [str(x).strip() for x in (body.get('removed') or []) if str(x).strip()]
        loc_path = str(body.get('location_path') or '').strip()

        def mutate(state: dict):
            set_scene_corrections(state, place_key=place_key, added=added, removed=removed, location_path=loc_path)

        cid = write_commit(self.db, self.tree, mutate, origin='panel:scene_corrections', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _reset_scene_corrections(self) -> tuple[int, dict]:
        cid = write_commit(self.db, self.tree, clear_scene_corrections, origin='panel:scene_reset', lock=self.pipeline.db_lock)
        return 200, {'status': 'reset', 'commit_id': cid}

    def _save_character(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('id') or '').strip()
        if not aid:
            return 400, {'error': 'Missing character id.'}

        pid = self.pipeline.campaign.protagonist.id
        address = None
        if 'protagonist_address' in body:
            if aid == pid:
                return 400, {'error': 'Обращения к герою настраиваются только у NPC.'}
            try:
                address = normalize_address(body['protagonist_address'])
            except ValueError as exc:
                return 400, {'error': str(exc)}
        expected = body.get('expected_commit')
        if expected is not None and (type(expected) is not int or expected < 1):
            return 400, {'error': 'Некорректный номер точки памяти.'}

        def mutate(state: dict):
            sheets = state.setdefault('characters', {}).setdefault('sheets', {})
            sheet = sheets.setdefault(aid, {'name': aid})
            if address is not None:
                set_address(sheet, address)
            for field in ('name', 'summary', 'relationship', 'current_goal'):
                if field in body:
                    sheet[field] = str(body[field] or '').strip()
            if 'relationship' in body:
                rels = sheet.setdefault('relationships', {})
                if isinstance(rels, dict):
                    cur_entry = rels.get(pid)
                    val = str(body['relationship'] or '').strip()
                    if isinstance(cur_entry, dict):
                        cur_entry['text'] = val
                        cur_entry['updated_at'] = utc_now()
                    else:
                        rels[pid] = {'text': val, 'updated_at': utc_now()}

        try:
            cid = write_commit(self.db, self.tree, mutate, origin=f'panel:character:{aid}',
                               expected=expected, lock=self.pipeline.db_lock)
        except RuntimeError as exc:
            if not str(exc).startswith('Head commit mismatch:'):
                raise
            return 409, {'error': 'Память изменилась. Сверь изменения и открой досье заново.'}
        return 200, {'status': 'saved', 'commit_id': cid}

    def _save_belief(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        text = str(body.get('text') or '').strip()
        if not aid or not text:
            return 400, {'error': 'actor_id and text are required.'}
        bid = str(body.get('belief_id') or f'bel_{uuid.uuid4().hex[:8]}').strip()

        def mutate(state: dict):
            apply_belief_update(
                state,
                aid,
                bid,
                {
                    'text': text,
                    'belief_kind': str(body.get('belief_kind') or 'fact').strip(),
                    'status': str(body.get('status') or 'active').strip(),
                },
                provenance={
                    'available_from': str(body.get('available_from') or '').strip(),
                    'origin': 'panel_editor',
                    'evidence': str(body.get('evidence') or '').strip(),
                    'change_reason': str(body.get('change_reason') or 'Ручная правка в панели').strip(),
                },
            )

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:belief:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'belief_id': bid, 'commit_id': cid}

    def _delete_belief(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        bid = str(body.get('belief_id') or '').strip()
        if not aid or not bid:
            return 400, {'error': 'actor_id and belief_id are required.'}

        def mutate(state: dict):
            actor_b = (state.get('beliefs') or {}).get(aid)
            if isinstance(actor_b, dict):
                actor_b.pop(bid, None)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:belief_del:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _save_hook(self, body: dict) -> tuple[int, dict]:
        actor_id = str(body.get('actor_id') or '').strip()
        title = str(body.get('title') or '').strip()
        text = str(body.get('text') or '').strip()
        if not actor_id or not (title or text):
            return 400, {'error': 'actor_id and title/text are required.'}
        hid = str(body.get('id') or f'hk_{uuid.uuid4().hex[:8]}').strip()

        def mutate(state: dict):
            hooks = state.setdefault('hooks', {})
            cur_day = str((state.get('scene') or {}).get('clock') or '').strip()[:10]
            merged = {**(hooks.get(hid) or {}), **body, 'id': hid, 'actor_id': actor_id, 'title': title or text[:40], 'text': text or title}
            hooks[hid] = normalize_hook(hid, merged, current_day=cur_day)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:hook_save:{hid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'hook_id': hid, 'commit_id': cid}

    def _delete_hook(self, body: dict) -> tuple[int, dict]:
        hid = str(body.get('id') or body.get('hook_id') or '').strip()
        if not hid:
            return 400, {'error': 'hook id is required.'}

        def mutate(state: dict):
            (state.get('hooks') or {}).pop(hid, None)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:hook_del:{hid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _add_episode(self, body: dict) -> tuple[int, dict]:
        text = str(body.get('text') or '').strip()
        if not text:
            return 400, {'error': 'text is required.'}
        ev_date_in = str(body.get('date') or '').strip()[:10]
        ev = {
            'text': text,
            'date': ev_date_in,
            'game_date': ev_date_in,
            'visibility': str(body.get('visibility') or 'public').strip(),
            'secret': str(body.get('visibility') or '') == 'secret',
            'important': bool(body.get('important', False)),
            'known_by': [str(x).strip() for x in (body.get('known_by') or []) if str(x).strip()],
            'created_at': utc_now(),
        }

        def mutate_ep(state: dict):
            if not ev['date']:
                cur_day = str((state.get('scene') or {}).get('clock') or '').strip()[:10]
                ev['date'] = cur_day
                ev['game_date'] = cur_day
            return state

        def after(new_cid: int):
            self.db.execute(
                'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                (new_cid, node_text(self.tree.put(ev))),
            )

        cid = write_commit(self.db, self.tree, mutate_ep, origin='panel:episode_add', after=after, lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _edit_episode(self, body: dict) -> tuple[int, dict]:
        ev_id = int(body.get('id') or body.get('event_id'))
        text = str(body.get('text') or '').strip()
        if not text:
            return 400, {'error': 'text is required.'}
        with self.pipeline.db_lock:
            head = active_commit(self.db)
            evs = self.view.events(head) if head is not None else []
            target = next((e for e in evs if int(e.get('id', -1)) == ev_id), None)
            if target is None:
                return 404, {'error': f'Episode {ev_id} not found.'}

        def after(new_cid: int):
            updated = dict(target)
            updated['text'] = text
            if 'date' in body:
                updated['date'] = str(body.get('date') or '').strip()
            if 'visibility' in body:
                vis = str(body.get('visibility') or 'public').strip()
                updated['visibility'] = vis
                updated['secret'] = vis == 'secret'
            if isinstance(body.get('known_by'), list):
                updated['known_by'] = [str(x).strip() for x in body['known_by'] if str(x).strip()]
            updated['updated_at'] = utc_now()
            self.db.execute(
                'INSERT INTO memory_event_revisions(event_id, commit_id, payload_node) VALUES(?, ?, ?)',
                (ev_id, new_cid, node_text(self.tree.put(updated))),
            )

        cid = write_commit(self.db, self.tree, lambda s: s, origin=f'panel:episode_edit:{ev_id}', after=after, lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _save_knowledge(self, body: dict) -> tuple[int, dict]:
        text = str(body.get('text') or body.get('truth') or '').strip()
        if not text:
            return 400, {'error': 'text is required.'}
        kid = str(body.get('id') or f'know_{uuid.uuid4().hex[:8]}').strip()

        def mutate(state: dict):
            items = state.setdefault('knowledge', {}).setdefault('items', {})
            cur = dict(items.get(kid) or {'id': kid})
            if 'title' in body:
                cur['title'] = str(body.get('title') or '').strip()
            cur['text'] = text
            cur['truth'] = text
            if 'stakes' in body:
                cur['stakes'] = str(body.get('stakes') or '').strip()
            cur['visibility'] = str(body.get('visibility') or cur.get('visibility') or 'restricted').strip()
            if isinstance(body.get('known_by'), list):
                cur['known_by'] = [str(x).strip() for x in body['known_by'] if str(x).strip()]
            cur['updated_at'] = utc_now()
            items[kid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:knowledge:{kid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': kid, 'commit_id': cid}

    def _save_commitment(self, body: dict) -> tuple[int, dict]:
        text = str(body.get('text') or '').strip()
        cmid = str(body.get('id') or f'cm_{uuid.uuid4().hex[:8]}').strip()
        if not text and not body.get('status') and not body.get('title'):
            return 400, {'error': 'text or status is required.'}

        def mutate(state: dict):
            items = state.setdefault('commitments', {}).setdefault('items', {})
            cur_day = str((state.get('scene') or {}).get('clock') or '').strip()[:10]
            cur = dict(items.get(cmid) or {'id': cmid, 'kind': 'promise', 'status': 'open'})
            if 'title' in body:
                cur['title'] = str(body.get('title') or '').strip()
            if 'kind' in body and body.get('kind'):
                cur['kind'] = str(body['kind']).strip()
            if text:
                cur['text'] = text
            if body.get('status'):
                cur['status'] = str(body['status']).strip()
            if 'date' in body or 'game_date' in body:
                d_val = str(body.get('date') if 'date' in body else body.get('game_date') or '').strip()[:10]
                cur['date'] = d_val
                cur['game_date'] = d_val
                if not cur.get('created_day'):
                    cur['created_day'] = d_val
            elif not (cur.get('date') or cur.get('game_date') or cur.get('created_day')) and cur_day:
                cur['date'] = cur_day
                cur['game_date'] = cur_day
                cur['created_day'] = cur_day
            if 'deadline' in body or 'due' in body:
                due_val = str(body.get('due') if 'due' in body else body.get('deadline') or '').strip()[:10]
                cur['deadline'] = due_val
                cur['due'] = due_val
            if isinstance(body.get('promised_to'), list):
                cur['promised_to'] = [str(x).strip() for x in body['promised_to'] if str(x).strip()]
            if str(cur.get('status') or '').lower() in ('completed', 'played', 'cancelled', 'expired') and cur_day:
                cur['completed_day'] = str(cur.get('completed_day') or cur_day)
            if cur_day:
                cur['updated_day'] = cur_day
            cur['updated_at'] = utc_now()
            items[cmid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:commitment:{cmid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': cmid, 'commit_id': cid}

    def _save_rumor(self, body: dict) -> tuple[int, dict]:
        return handle_rumors(self.pipeline, 'save', body)

    def _save_letter(self, body: dict) -> tuple[int, dict]:
        text = str(body.get('text') or '').strip()
        lid = str(body.get('id') or f'lt_{uuid.uuid4().hex[:8]}').strip()
        if not text:
            return 400, {'error': 'text is required.'}

        def mutate(state: dict):
            letters = state.setdefault('letters', {})
            cur_day = str((state.get('scene') or {}).get('clock') or '').strip()[:10]
            cur = dict(letters.get(lid) or {'id': lid})
            cur['from'] = str(body.get('from') or cur.get('from') or cur.get('sender') or '').strip()
            cur['sender'] = cur['from']
            cur['to'] = str(body.get('to') or cur.get('to') or cur.get('to_name') or '').strip()
            cur['to_name'] = cur['to']
            cur['text'] = text
            if 'date' in body:
                d_val = str(body.get('date') or '').strip()[:10]
                cur['date'] = d_val or cur_day
            elif not cur.get('date') and cur_day:
                cur['date'] = cur_day
            cur['status'] = str(body.get('status') or cur.get('status') or 'delivered').strip()
            cur['updated_at'] = utc_now()
            letters[lid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:letter:{lid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': lid, 'commit_id': cid}

    def _save_presets(self, body: dict) -> tuple[int, dict]:
        current = self.pipeline.presets.load()
        if isinstance(body.get('active'), dict):
            current['active'].update(body['active'])
        for k in ('post_audit_mode', 'prose_mode', 'spotlight', 'story_length_mode', 'history_isolation', 'turn_timeout', 'max_context_chars', 'corrector_enabled', 'corrector_every_n_turns', 'auto_director_enabled', 'selector_mode'):
            if k in body:
                current[k] = body[k]
        if isinstance(body.get('presets'), dict):
            # Merge preserving existing API keys when UI sends blank api_key
            merged = {}
            old_presets = current.get('presets') or {}
            for name, cfg in body['presets'].items():
                if not isinstance(cfg, dict):
                    continue
                new_cfg = dict(cfg)
                if not new_cfg.get('api_key') and isinstance(old_presets.get(name), dict) and old_presets[name].get('api_key'):
                    new_cfg['api_key'] = old_presets[name]['api_key']
                merged[name] = new_cfg
            current['presets'] = merged
        saved = self.pipeline.presets.save(current)
        return 200, {'status': 'saved', 'active': saved.get('active')}

    def _upsert_preset(self, body: dict) -> tuple[int, dict]:
        name = str(body.get('name') or '').strip()
        if not name:
            return 400, {'error': 'Preset name is required.'}
        current = self.pipeline.presets.load()
        old = (current.get('presets') or {}).get(name) or {}
        cfg = {
            'transport': str(body.get('transport') or 'http_api').strip(),
            'model': str(body.get('model') or '').strip(),
            'base_url': str(body.get('base_url') or '').strip(),
            'api_key_env': str(body.get('api_key_env') or '').strip(),
            'timeout_seconds': int(body.get('timeout_seconds', 120) or 120),
            'reasoning': str(body.get('reasoning') or 'auto').strip().lower() or 'auto',
        }
        raw_mt = body.get('max_tokens')
        if raw_mt not in (None, '', 0, '0'):
            cfg['max_tokens'] = max(256, int(raw_mt))
        raw_temp = body.get('temperature')
        if raw_temp not in (None, ''):
            cfg['temperature'] = float(raw_temp)
        api_key = str(body.get('api_key') or '').strip()
        if api_key:
            cfg['api_key'] = api_key
        elif old.get('api_key'):
            cfg['api_key'] = old['api_key']
        current.setdefault('presets', {})[name] = cfg
        self.pipeline.presets.save(current)
        return 200, {'status': 'saved', 'name': name}

    def _delete_preset(self, body: dict) -> tuple[int, dict]:
        name = str(body.get('name') or '').strip()
        current = self.pipeline.presets.load()
        if name in (current.get('presets') or {}):
            del current['presets'][name]
            self.pipeline.presets.save(current)
        return 200, {'status': 'deleted', 'name': name}

    def _save_story_length(self, body: dict) -> tuple[int, dict]:
        mode = str(body.get('mode') or body.get('story_length_mode') or 'standard').strip().lower()
        if mode not in ('compact', 'standard', 'rich', 'air'):
            return 400, {'error': f'Invalid story_length_mode: {mode!r}'}
        current = self.pipeline.presets.load()
        current['story_length_mode'] = mode
        self.pipeline.presets.save(current)
        return 200, {'status': 'saved', 'story_length_mode': mode}

    def _update_memory_domain(self, domain: str, body: dict) -> tuple[int, dict]:
        if domain not in MEMORY_DOMAINS:
            return 404, {'error': f'Unknown memory domain {domain!r}'}
        payload = body.get('data')
        if payload is None:
            return 400, {'error': 'Missing data field.'}

        def mutate(state: dict):
            if domain == 'hooks' and isinstance(payload, dict):
                state['hooks'] = {k: normalize_hook(k, v) for k, v in payload.items()}
            else:
                state[domain] = payload

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:{domain}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _hook_quick_action(self, body: dict) -> tuple[int, dict]:
        hook_id = str(body.get('hook_id') or '').strip()
        action = str(body.get('action') or '').strip().lower()
        reason = str(body.get('reason') or 'operator')
        if not hook_id or action not in ('resolve', 'suppress', 'activate'):
            return 400, {'error': 'Expected hook_id and action in (resolve, suppress, activate).'}

        def mutate(state: dict):
            hooks = state.setdefault('hooks', {})
            if hook_id not in hooks:
                raise KeyError(f'Hook {hook_id!r} not found.')
            if action == 'resolve':
                hooks[hook_id] = resolve_hook(hooks[hook_id], reason=reason)
            elif action == 'suppress':
                hooks[hook_id] = suppress_hook(hooks[hook_id], reason=reason)
            elif action == 'activate':
                h = normalize_hook(hook_id, hooks[hook_id])
                h['status'] = 'active'
                h['touch_count'] = 0
                h['last_touched_day'] = ''
                h['suppressed_reason'] = ''
                hooks[hook_id] = h

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:hook:{action}', lock=self.pipeline.db_lock)
        return 200, {'status': 'ok', 'commit_id': cid}

    def _run_backup(self) -> tuple[int, dict]:
        db_file = self.db.execute('PRAGMA database_list').fetchone()[2]
        if not db_file:
            return 400, {'error': 'In-memory database cannot be backed up.'}
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        out_path = backup_database(db_file, self.backups_dir / f'neon-{stamp}.sqlite3')
        return 200, {'status': 'ok', 'path': str(out_path)}

    # ---- Storylines, Graph & Screenwriter APIs ----

    def _get_story_graph(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            graph = ensure_story_graph(state)
            current_day = game_day(self.pipeline, cid, state)
            available = readiness(state, current_day, self.pipeline.campaign.calendar.leap_years)
            nodes_out = {}
            active_node_id = ''
            for nid, node in graph['nodes'].items():
                ready, reason = available[nid]
                nodes_out[nid] = {**node, 'ready': ready, 'ready_reason': reason}
                if node.get('status') == 'active':
                    active_node_id = nid
            board_row = self.db.execute("SELECT payload_node FROM memory_board WHERE board_id='story_graph'").fetchone()
            board = self.tree.get(text_node(board_row[0])) if board_row else {}
            return {
                'commit_id': cid,
                'active_node_id': active_node_id,
                'mode': launch_mode(state),
                'current_day': current_day,
                'lines': graph['lines'],
                'nodes': nodes_out,
                'board': board if isinstance(board, dict) else {},
                'drafts': self.screenwriter.list_drafts(limit=15),
            }

    def _story_save_line(self, body: dict) -> tuple[int, dict]:
        created_id = {'id': ''}

        def mutate(state: dict):
            line = upsert_line(state, body)
            created_id['id'] = line['id']

        cid = write_commit(self.db, self.tree, mutate, origin='panel:story_line', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'line_id': created_id['id'], 'commit_id': cid}

    def _story_delete_line(self, body: dict) -> tuple[int, dict]:
        lid = str(body.get('line_id') or body.get('id') or '').strip()
        if not lid:
            return 400, {'error': 'line_id is required.'}
        removed = {'nodes': 0}
        removed_ids = set()

        def mutate(state: dict):
            nodes = ensure_story_graph(state)['nodes']
            removed_ids.update(k for k, n in nodes.items() if n.get('line_id') == lid)
            removed['nodes'] = delete_line(state, lid)

        def after(_cid: int):
            detach_session(self.db, removed_ids)
            self.db.execute('DELETE FROM storyline_drafts WHERE line_id=?', (lid,))

        cid = write_commit(
            self.db,
            self.tree,
            mutate,
            origin=f'panel:story_line_delete:{lid}',
            after=after,
            lock=self.pipeline.db_lock,
        )
        return 200, {'status': 'deleted', 'line_id': lid, 'removed_nodes': removed['nodes'], 'commit_id': cid}

    def _story_save_node(self, body: dict) -> tuple[int, dict]:
        created_id = {'id': ''}
        for field in ('starts_at', 'ends_at'):
            if body.get(field) and not valid_day(body[field], self.pipeline.campaign.calendar):
                return 400, {'error': 'Проверь игровую дату. Используй формат ГГГГ-ММ-ДД.'}
        if body.get('starts_at') and body.get('ends_at') and body['starts_at'][:10] > body['ends_at'][:10]:
            return 400, {'error': 'Конец окна запуска раньше начала.'}
        if 'cooldown_days' in body and not str(body['cooldown_days'] or 0).isdecimal():
            return 400, {'error': 'Срок ожидания задаётся целым числом дней от нуля.'}

        def mutate(state: dict):
            node = upsert_node(state, body)
            created_id['id'] = node['id']

        cid = write_commit(self.db, self.tree, mutate, origin='panel:story_node', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'node_id': created_id['id'], 'commit_id': cid}

    def _story_delete_node(self, body: dict) -> tuple[int, dict]:
        nid = str(body.get('node_id') or body.get('id') or '').strip()
        if not nid:
            return 400, {'error': 'node_id is required.'}
        found = {'ok': False}

        def mutate(state: dict):
            found['ok'] = delete_node(state, nid)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:story_node_delete:{nid}',
                           after=lambda _: detach_session(self.db, {nid}), lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted' if found['ok'] else 'not_found', 'node_id': nid, 'commit_id': cid}


    def _story_save_board(self, body: dict) -> tuple[int, dict]:
        """Persist graph node (x, y) positions in memory_board without creating a memory commit."""
        positions = body.get('positions') if isinstance(body.get('positions'), dict) else {}
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT OR REPLACE INTO memory_board(board_id, payload_node, updated_at) VALUES('story_graph', ?, ?)",
                (node_text(self.tree.put({'positions': positions})), utc_now()),
            )
        return 200, {'status': 'saved'}

    def _story_screenwriter_run(self, body: dict) -> tuple[int, dict]:
        line_id = str(body.get('line_id') or '').strip()
        task = str(body.get('task') or 'skeleton').strip()
        hint = str(body.get('hint') or '').strip()
        if not line_id:
            return 400, {'error': 'line_id is required.'}
        res = self.screenwriter.generate_draft(line_id=line_id, task=task, hint=hint)
        return 200, res

    def _story_screenwriter_take(self, body: dict) -> tuple[int, dict]:
        draft_id = str(body.get('draft_id') or '').strip()
        picks = body.get('picks')
        if not draft_id:
            return 400, {'error': 'draft_id is required.'}
        cid = self.screenwriter.take_draft(draft_id, picks=picks)
        return 200, {'status': 'taken', 'commit_id': cid}

    def _story_screenwriter_discard(self, body: dict) -> tuple[int, dict]:
        draft_id = str(body.get('draft_id') or '').strip()
        if not draft_id:
            return 400, {'error': 'draft_id is required.'}
        ok = self.screenwriter.discard_draft(draft_id)
        return 200, {'status': 'discarded' if ok else 'unchanged'}

    # ---- Live Scene, Beats & Two-Layer npc_state APIs ----


    def _get_live_scene(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            graph = ensure_story_graph(state)
            active_node = next((n for n in graph['nodes'].values() if n.get('status') == 'active'), None)

            row = self.db.execute(
                "SELECT id, place_key, roster_json, brief_json, opened_at, updated_at, revision "
                "FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            if row is not None:
                sid, _, _, brief_j, opened_at, updated_at, rev = row
                brief = json.loads(brief_j or '{}')
            else:
                sid, opened_at, updated_at, rev = '', '', '', 0
                brief = {}

            place_key, roster_info, _ = self._compute_live_roster(state, cards, row)
            effective_roster = roster_info.effective
            brief = compatible_brief(brief, active_node)
            beats = brief.get('beats', (active_node or {}).get('beats')) or []
            finished = bool(active_node and brief.get('active_node_id') == active_node['id'] and beats
                            and all(b.get('status') in ('done', 'skipped') for b in beats))
            npc_states = replay_npc_states(
                brief.get('marks') or [],
                manual_overrides=brief.get('manual_npc_state') or {},
                present_actors=effective_roster,
            )

            due_today = commitments_due(state, game_day(self.pipeline, cid, state), self.pipeline.campaign.calendar,
                                        self.view.events(cid, include_retired=True))

            # Initiative rhythm status
            max_seq = self.db.execute('SELECT COALESCE(MAX(seq), 0) FROM calls').fetchone()[0]
            last_offer = self.db.execute(
                "SELECT MAX(turn_seq), hook_id, actor_id, note FROM hook_events WHERE action='offered'"
            ).fetchone()
            turns_since = (int(max_seq) - int(last_offer[0])) if (last_offer and last_offer[0] is not None) else DEFAULT_BREATHING_TURNS

            sheets = (state.get('characters') or {}).get('sheets') or {}
            actors = []
            for aid in effective_roster:
                card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
                vis = get_actor_visual(state, aid)
                actors.append({
                    'id': aid,
                    'name': str(card.get('name') or sh.get('name') or aid),
                    'in_game': aid in roster_info.in_game,
                    'manual_added': aid in roster_info.manual_added,
                    'state': npc_states.get(aid) or {},
                    'visual_override_enabled': vis['enabled'],
                    'active_outfit_id': vis['active_outfit_id'],
                    'active_outfit_name': vis['active_outfit']['name'] if vis['active_outfit'] else '',
                    'wardrobe': [{'id': o['id'], 'name': o['name'], 'tag': o['tag']} for o in vis['wardrobe']],
                    'gear': [
                        {'id': g['id'], 'name': g['name'], 'tags': g['tags'], 'hidden': g['hidden'], 'equipped': g['equipped']}
                        for g in vis['gear']
                    ],
                })
            pid = self.pipeline.campaign.protagonist.id
            pc_vis = get_actor_visual(state, pid, protagonist_id=pid)

            return {
                'scene_id': sid,
                'place_key': place_key,
                'opened_at': opened_at,
                'updated_at': updated_at,
                'revision': rev,
                'theme': brief.get('theme') or '',
                'author_request': brief.get('author_request') or '',
                'narrator_note': brief.get('narrator_note') or '',
                'desired_beats': int(brief.get('desired_beats', 4) or 4),
                'participants_prep': brief.get('participants_prep') or [],
                'director_meta': brief.get('director_meta') or None,
                'corrector_meta': brief.get('corrector_meta') or None,
                'roster_info': roster_info.to_dict(),
                'due_today': due_today[:10],
                'summary': brief.get('summary') or '',
                'turn_minutes': brief.get('turn_minutes'),
                'story_length_mode': str((presets_cfg := self.pipeline.presets.load()).get('story_length_mode') or 'standard'),
                'auto_director_enabled': bool(presets_cfg.get('auto_director_enabled', True)),
                'auto_director_running': is_auto_director_running(place_key),
                'scene_tension': str(brief.get('scene_tension') or ''),
                'resolved': bool(brief.get('resolved', False)),
                'resolution_note': brief.get('resolution_note') or '',
                'active_node': active_node,
                'node_beats_finished': finished,
                'commit_id': cid,
                'beats': beats,
                'actors': actors,
                'protagonist_wardrobe': {
                    'id': pid,
                    'name': self.pipeline.campaign.protagonist.name,
                    'active_outfit_id': pc_vis['active_outfit_id'],
                    'active_outfit_name': pc_vis['active_outfit']['name'] if pc_vis['active_outfit'] else '',
                    'wardrobe': [{'id': o['id'], 'name': o['name'], 'tag': o['tag']} for o in pc_vis['wardrobe']],
                    'gear': [
                        {'id': g['id'], 'name': g['name'], 'tags': g['tags'], 'hidden': g['hidden'], 'equipped': g['equipped']}
                        for g in pc_vis['gear']
                    ],
                },
                'outfit_tags': OUTFIT_TAGS,
                'gear_tags': GEAR_TAGS,
                'active_quests': [
                    {
                        'id': q['id'],
                        'title': q['title'],
                        'kind': q['kind'],
                        'pinned': q['pinned'],
                        'blind_spoiler': q['blind_spoiler'],
                        'world_pressure': q['world_pressure'],
                        'deadline_date': q['deadline_date'],
                        'clues': [
                            {
                                'id': cl['id'],
                                'armed_now': bool(cl.get('armed_now', False)),
                                'label': (cl['text'][:52] + ('…' if len(cl['text']) > 52 else '')),
                                'hint': ', '.join(cl.get('trigger_places') or cl.get('trigger_actors') or [])[:32],
                            }
                            for cl in (q.get('hidden_clues') or [])
                            if not cl.get('discovered')
                        ],
                    }
                    for q in list_quests_items(state, status='active')
                ][:8],
                'marks_count': len(brief.get('marks') or []),
                'initiative_rhythm': {
                    'turns_since_last': turns_since,
                    'breathing_turns': DEFAULT_BREATHING_TURNS,
                    'ready_for_slot': turns_since >= DEFAULT_BREATHING_TURNS,
                    'last_hook_id': last_offer[1] if last_offer else None,
                    'last_actor_id': last_offer[2] if last_offer else None,
                    'last_note': last_offer[3] if last_offer else None,
                },
            }

    def _live_scene_save_beats(self, body: dict) -> tuple[int, dict]:
        """Update beats (including pin/status) without ever touching `manual_npc_state` or `marks`."""
        beats = body.get('beats')
        if not isinstance(beats, list) or not all(isinstance(b, dict) for b in beats):
            return 400, {'error': 'beats must be a list.'}
        now = utc_now()
        with transaction(self.db, lock=self.pipeline.db_lock):
            row = self.db.execute(
                "SELECT id, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            if 'revision' in body and (body['revision'] != (row[2] if row else 0)
                    or body.get('scene_id') != (row[0] if row else '')
                    or body.get('expected_commit') != active_commit(self.db)):
                return 409, {'error': 'Сцена изменилась. Проверь обновлённые биты.'}
            if row is None:
                sid = f'scene_{uuid.uuid4().hex[:10]}'
                brief = {'summary': '', 'beats': beats, 'marks': []}
                self.db.execute(
                    "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                    "VALUES(?, 'open', '', '[]', ?, ?, ?, 1)",
                    (sid, json.dumps(brief, ensure_ascii=False), now, now),
                )
            else:
                sid, bjson, rev = row
                brief = json.loads(bjson or '{}')
                brief['beats'] = beats
                self.db.execute(
                    'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
                )
        return 200, {'status': 'saved'}

    def _live_scene_save_npc_state(self, body: dict) -> tuple[int, dict]:
        """Save manual override for an NPC's two-layer state without touching beats."""
        actor_id = str(body.get('actor_id') or '').strip()
        patch = body.get('state') if isinstance(body.get('state'), dict) else {}
        if not actor_id:
            return 400, {'error': 'actor_id is required.'}
        now = utc_now()
        with transaction(self.db, lock=self.pipeline.db_lock):
            row = self.db.execute(
                "SELECT id, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            if row is None:
                sid = f'scene_{uuid.uuid4().hex[:10]}'
                brief = {'summary': '', 'beats': [], 'marks': [], 'manual_npc_state': {actor_id: patch}}
                self.db.execute(
                    "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                    "VALUES(?, 'open', '', '[]', ?, ?, ?, 1)",
                    (sid, json.dumps(brief, ensure_ascii=False), now, now),
                )
            else:
                sid, bjson, rev = row
                brief = json.loads(bjson or '{}')
                manual = dict(brief.get('manual_npc_state') or {})
                manual[actor_id] = {**(manual.get(actor_id) or {}), **patch}
                brief['manual_npc_state'] = manual
                self.db.execute(
                    'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
                )
        return 200, {'status': 'saved'}

    def _live_scene_turn_minutes(self, body: dict) -> tuple[int, dict]:
        val = body.get('turn_minutes')
        clean = None if val in (None, '', 'auto') else max(0, min(1440, int(val)))
        now = utc_now()
        with transaction(self.db, lock=self.pipeline.db_lock):
            row = self.db.execute("SELECT id, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1").fetchone()
            if row is None:
                sid = f'scene_{uuid.uuid4().hex[:10]}'
                brief = {'summary': '', 'beats': [], 'marks': [], 'turn_minutes': clean}
                self.db.execute(
                    "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                    "VALUES(?, 'open', '', '[]', ?, ?, ?, 1)",
                    (sid, json.dumps(brief, ensure_ascii=False), now, now),
                )
            else:
                sid, bjson, rev = row
                brief = json.loads(bjson or '{}')
                brief['turn_minutes'] = clean
                self.db.execute(
                    'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
                )
        return 200, {'status': 'saved', 'turn_minutes': clean}

    # ---- Calendar, Locations & Episode Flags APIs ----

    def _get_calendar(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            schedule = (state.get('commitments') or {}).get('schedule') or {}
            anchor = schedule.get('week') if isinstance(schedule, dict) else None
            clock_str = str((state.get('scene') or {}).get('clock') or '')
            clk = clock_summary(clock_str, self.pipeline.campaign.calendar, anchor=anchor)
            ag = agenda_lines(schedule, clk['date'], self.pipeline.campaign.calendar, max_lines=10)
            entries = schedule.get('entries') if isinstance(schedule.get('entries'), dict) else {}
            return {
                'clock': clk,
                'anchor': anchor,
                'weekdays': list(WEEKDAYS_RU),
                'agenda': ag,
                'entries': list(entries.values()),
            }

    def _calendar_save_anchor(self, body: dict) -> tuple[int, dict]:
        d = str(body.get('date') or '').strip()[:10]
        wd = int(body.get('weekday', 0)) % 7
        if not d:
            return 400, {'error': 'date is required.'}

        def mutate(state: dict):
            sched = state.setdefault('commitments', {}).setdefault('schedule', {})
            sched['week'] = {'date': d, 'weekday': wd}

        cid = write_commit(self.db, self.tree, mutate, origin='panel:calendar_anchor', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _calendar_save_entry(self, body: dict) -> tuple[int, dict]:
        title = str(body.get('title') or '').strip()
        eid = str(body.get('id') or f'cal_{uuid.uuid4().hex[:10]}').strip()
        if not title and not body.get('status'):
            return 400, {'error': 'title or status is required.'}

        def mutate(state: dict):
            sched = state.setdefault('commitments', {}).setdefault('schedule', {})
            entries = sched.setdefault('entries', {})
            cur = dict(entries.get(eid) or {'id': eid, 'status': 'active', 'repeat': 'once', 'kind': 'other'})
            for f in ('title', 'kind', 'repeat', 'date', 'time', 'text', 'status'):
                if f in body and body[f] is not None:
                    cur[f] = str(body[f]).strip()
            for f in ('day', 'days', 'notice'):
                if f in body and body[f] not in (None, ''):
                    cur[f] = int(body[f])
            if isinstance(body.get('who'), list):
                cur['who'] = [str(x).strip() for x in body['who'] if str(x).strip()]
            if isinstance(body.get('weekdays'), list):
                cur['weekdays'] = [int(x) % 7 for x in body['weekdays']]
            cur['updated_at'] = utc_now()
            entries[eid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:calendar:{eid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': eid, 'commit_id': cid}

    def _get_locations(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            raw = (state.get('world_state') or {}).get('location_catalog')
            cat = LocationCatalog(raw)
            return {
                'id': cat.id,
                'world': cat.world,
                'region': cat.region,
                'items': cat.tree_items(),
            }

    def _locations_save_node(self, body: dict) -> tuple[int, dict]:
        name = str(body.get('name') or '').strip()
        if not name:
            return 400, {'error': 'name is required.'}
        nid = str(body.get('id') or f'loc_{uuid.uuid4().hex[:8]}').strip()

        def mutate(state: dict):
            ws = state.setdefault('world_state', {})
            cat = ws.setdefault('location_catalog', {'id': 'default', 'world': '', 'region': '', 'nodes': []})
            nodes = list(cat.get('nodes') or [])
            new_node = {
                'id': nid,
                'parent_id': str(body.get('parent_id') or '').strip() or None,
                'name': name,
                'aliases': [str(x).strip() for x in (body.get('aliases') or []) if str(x).strip()],
                'status': str(body.get('status') or 'existing').strip(),
            }
            replaced = False
            for idx, existing in enumerate(nodes):
                if isinstance(existing, dict) and existing.get('id') == nid:
                    nodes[idx] = new_node
                    replaced = True
                    break
            if not replaced:
                nodes.append(new_node)
            cat['nodes'] = nodes

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:location:{nid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': nid, 'commit_id': cid}

    def _episode_toggle_flag(self, body: dict) -> tuple[int, dict]:
        def parse_id(raw):
            if type(raw) is int and raw > 0:
                return raw
            if isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 19 and int(raw) > 0:
                return int(raw)
            return None

        ev_id = parse_id(body.get('event_id'))
        if ev_id is None:
            return 400, {'error': 'event_id должен быть положительным целым числом.'}
        expected = parse_id(body.get('expected_commit'))
        if 'expected_commit' in body and expected is None:
            return 400, {'error': 'expected_commit должен быть положительным целым числом.'}
        flag = str(body.get('flag') or '').strip().lower()
        value = bool(body.get('value', True))
        if flag not in ('important', 'pinned'):
            return 400, {'error': 'flag must be important or pinned.'}

        with self.pipeline.db_lock:
            head = active_commit(self.db)
            if expected is not None and expected != head:
                return 409, {'error': 'Память изменилась. Обнови страницу перед правкой эпизода.'}
            evs = self.view.events(head) if head is not None else []
            target = next((e for e in evs if int(e.get('id', -1)) == ev_id), None)
            if target is None:
                return 404, {'error': f'Episode {ev_id} not found.'}

        def mutate(state: dict):
            if flag == 'important':
                ep_meta = state.setdefault('episodes', {})
                imp = ep_meta.get('important_memories')
                if isinstance(imp, dict):
                    if value:
                        imp[str(ev_id)] = True
                    else:
                        imp.pop(str(ev_id), None)
                else:
                    imp_list = list(imp or [])
                    if value and ev_id not in imp_list:
                        imp_list.append(ev_id)
                    elif not value:
                        imp_list = [x for x in imp_list if x != ev_id and str(x) != str(ev_id)]
                    ep_meta['important_memories'] = imp_list

        def after(new_cid: int):
            updated_ev = dict(target)
            updated_ev[flag] = value
            self.db.execute(
                'INSERT INTO memory_event_revisions(event_id, commit_id, payload_node) VALUES(?, ?, ?)',
                (ev_id, new_cid, node_text(self.tree.put(updated_ev))),
            )

        with self.pipeline.db_lock:
            if active_commit(self.db) != head:
                return 409, {'error': 'Память изменилась. Обнови страницу перед правкой эпизода.'}
            cid = write_commit(self.db, self.tree, mutate, origin=f'panel:ep_{flag}:{ev_id}',
                               expected=head, after=after, lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    # ---- Protagonist (PC), Baselines, World Clocks, Pacing, Maintenance & Evo Preset Import ----

    def _get_protagonist(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            psheet = dict((state.get('characters') or {}).get('protagonist_sheet') or {})
            # Fallback to migrated Evo current_facts (aiden.appearance / aiden.outfit / aiden.recovery)
            cf = (state.get('knowledge') or {}).get('current_facts')
            cf_map = cf if isinstance(cf, dict) else {}
            pid = self.pipeline.campaign.protagonist.id
            for key, legacy_keys in (
                ('appearance', (f'{pid}.appearance', 'aiden.appearance')),
                ('outfit', (f'{pid}.outfit', 'aiden.outfit')),
                ('wounds', (f'{pid}.recovery', 'aiden.recovery', f'{pid}.wounds')),
            ):
                if not psheet.get(key):
                    for lk in legacy_keys:
                        if isinstance(cf_map.get(lk), dict) and cf_map[lk].get('text'):
                            psheet[key] = {'text': cf_map[lk]['text'], 'scene_visible': bool(cf_map[lk].get('scene_visible', key != 'wounds'))}
                            break

            facts = []
            archived_facts = []
            for fid, item in ((state.get('knowledge') or {}).get('items') or {}).items():
                if isinstance(item, dict) and item.get('source_domain') == 'protagonist_facts':
                    rec = {**item, 'id': fid}
                    if item.get('retired') or str(item.get('status') or 'active').strip().lower() in ('off', 'archived', 'retired'):
                        archived_facts.append(rec)
                    else:
                        facts.append(rec)
            return {
                'protagonist': {'id': pid, 'name': self.pipeline.campaign.protagonist.name},
                'status': {
                    'appearance': psheet.get('appearance') if isinstance(psheet.get('appearance'), dict) else {'text': str(psheet.get('appearance') or ''), 'scene_visible': True},
                    'outfit': psheet.get('outfit') if isinstance(psheet.get('outfit'), dict) else {'text': str(psheet.get('outfit') or ''), 'scene_visible': True},
                    'wounds': psheet.get('wounds') if isinstance(psheet.get('wounds'), dict) else {'text': str(psheet.get('wounds') or ''), 'scene_visible': False},
                    'abilities': (
                        {
                            'text': str(psheet['abilities'].get('text') or ''),
                            'replace_native': bool(psheet['abilities'].get('replace_native', True)),
                        }
                        if isinstance(psheet.get('abilities'), dict)
                        else {'text': str(psheet.get('abilities') or ''), 'replace_native': True}
                    ),
                    'wardrobe': normalize_wardrobe(psheet.get('wardrobe')),
                    'active_outfit_id': str(psheet.get('active_outfit_id') or ''),
                    'gear': normalize_gear(psheet.get('gear')),
                    'gear_replace_native': bool(psheet.get('gear_replace_native', False)),
                },
                'outfit_tags': OUTFIT_TAGS,
                'gear_tags': GEAR_TAGS,
                'facts': facts,
                'archived_facts': archived_facts,
            }

    def _protagonist_save_status(self, body: dict) -> tuple[int, dict]:
        def mutate(state: dict):
            ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
            ps['appearance'] = {'text': str(body.get('appearance') or '').strip(), 'scene_visible': True, 'updated_at': utc_now()}
            ps['outfit'] = {'text': str(body.get('outfit') or '').strip(), 'scene_visible': True, 'updated_at': utc_now()}
            ps['wounds'] = {
                'text': str(body.get('wounds') or '').strip(),
                'scene_visible': bool(body.get('wounds_visible', False)),
                'updated_at': utc_now(),
            }
            if 'abilities' in body or 'abilities_replace_native' in body:
                prev_ab = ps.get('abilities') if isinstance(ps.get('abilities'), dict) else {}
                ab_text = str(body.get('abilities') if 'abilities' in body else prev_ab.get('text') or '').strip()
                ab_replace = (
                    bool(body.get('abilities_replace_native'))
                    if 'abilities_replace_native' in body
                    else bool(prev_ab.get('replace_native', True))
                )
                ps['abilities'] = {'text': ab_text, 'replace_native': ab_replace, 'updated_at': utc_now()}

        cid = write_commit(self.db, self.tree, mutate, origin='panel:pc_status', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _protagonist_save_fact(self, body: dict) -> tuple[int, dict]:
        title = str(body.get('title') or '').strip()
        truth = str(body.get('truth') or '').strip()
        if not title or not truth:
            return 400, {'error': 'title and truth are required.'}
        fid = str(body.get('id') or f'fact:f_{uuid.uuid4().hex[:10]}').strip()

        def mutate(state: dict):
            items = state.setdefault('knowledge', {}).setdefault('items', {})
            cur_day = str((state.get('scene') or {}).get('clock') or '').strip()[:10]
            cur = dict(items.get(fid) or {'id': fid, 'source_domain': 'protagonist_facts', 'versions': []})
            cur['title'] = title
            cur['truth'] = truth
            cur['known_by'] = [str(x).strip() for x in (body.get('known_by') or []) if str(x).strip()]
            cur['status'] = str(body.get('status') or cur.get('status') or 'active').strip()
            cur['visibility'] = 'public' if body.get('public') else 'restricted'
            cur['public'] = bool(body.get('public', False))
            if cur_day:
                if not cur.get('created_day'):
                    cur['created_day'] = cur_day
                if not cur.get('game_date'):
                    cur['game_date'] = cur_day
                cur['updated_day'] = cur_day
            if isinstance(body.get('anchors'), list):
                cur['anchors'] = [str(x).strip() for x in body['anchors'] if str(x).strip()][:12]
            if isinstance(body.get('versions'), list):
                clean_vers = []
                for v in body['versions']:
                    if not isinstance(v, dict):
                        continue
                    vtxt = str(v.get('text') or '').strip()
                    vwho = [str(x).strip() for x in (v.get('heard_by') or v.get('who') or []) if str(x).strip()]
                    if vtxt and vwho:
                        clean_vers.append({
                            'kind': str(v.get('kind') or 'half').strip() or 'half',
                            'text': vtxt,
                            'heard_by': list(dict.fromkeys(vwho)),
                        })
                cur['versions'] = clean_vers
            cur['updated_at'] = utc_now()
            items[fid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:pc_fact:{fid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'id': fid, 'commit_id': cid}

    def _character_save_baseline(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}

        def mutate(state: dict):
            baselines = state.setdefault('characters', {}).setdefault('baselines', {})
            cur = dict(baselines.get(aid) or {})
            cur['enabled'] = bool(body.get('enabled', False))
            for f in ('character', 'speech', 'background'):
                if f in body:
                    cur[f] = str(body[f] or '').strip()
            cur['updated_at'] = utc_now()
            baselines[aid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:baseline:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _character_save_visual(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}
        wardrobe = normalize_wardrobe(body.get('wardrobe')) if 'wardrobe' in body else None
        has_active = 'active_outfit_id' in body
        req_active = str(body.get('active_outfit_id') or '').strip()

        def mutate(state: dict):
            baselines = state.setdefault('characters', {}).setdefault('baselines', {})
            cur = dict(baselines.get(aid) or {})
            if 'visual_override_enabled' in body:
                cur['visual_override_enabled'] = bool(body.get('visual_override_enabled'))
            if 'appearance' in body:
                cur['appearance'] = str(body.get('appearance') or '').strip()
            if wardrobe is not None:
                cur['wardrobe'] = wardrobe
            if 'gear' in body:
                cur['gear'] = normalize_gear(body.get('gear'))
            cur_wardrobe = normalize_wardrobe(cur.get('wardrobe'))
            valid_ids = {o['id'] for o in cur_wardrobe}
            if has_active:
                cur['active_outfit_id'] = req_active if req_active in valid_ids else ''
            elif cur.get('active_outfit_id') and cur.get('active_outfit_id') not in valid_ids:
                cur['active_outfit_id'] = ''
            cur['updated_at'] = utc_now()
            baselines[aid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:visual:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _character_extract_air_visual(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            sheets = (state.get('characters') or {}).get('sheets') or {}
            card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
            sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
            raw_visual = find_latest_native_details(self.db, self.tree, actor_id=aid, card=card, sheet=sheet)
            actor_name = str(card.get('name') or sheet.get('name') or aid)
        if not raw_visual:
            return 404, {'error': 'В истории вызовов не найдено описание этого персонажа из AIR.'}
        try:
            res = extract_visual_and_outfit_via_llm(
                self.pipeline,
                actor_name=actor_name,
                raw_native_text=raw_visual,
            )
            return 200, res
        except Exception as exc:
            return 500, {'error': str(exc)}

    def _protagonist_save_wardrobe(self, body: dict) -> tuple[int, dict]:
        wardrobe = normalize_wardrobe(body.get('wardrobe'))
        req_active = str(body.get('active_outfit_id') or '').strip()
        valid_map = {o['id']: o for o in wardrobe}
        active_id = req_active if req_active in valid_map else ''

        def mutate(state: dict):
            ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
            ps['wardrobe'] = wardrobe
            ps['active_outfit_id'] = active_id
            if active_id:
                ps['outfit'] = {'text': valid_map[active_id]['text'], 'scene_visible': True, 'updated_at': utc_now()}

        cid = write_commit(self.db, self.tree, mutate, origin='panel:pc_wardrobe', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid, 'wardrobe': wardrobe, 'active_outfit_id': active_id}

    def _wardrobe_switch(self, body: dict) -> tuple[int, dict]:
        raw_aid = str(body.get('actor_id') or '').strip()
        if not raw_aid:
            return 400, {'error': 'actor_id is required.'}
        oid = str(body.get('outfit_id') or '').strip()
        pid = self.pipeline.campaign.protagonist.id
        is_pc = raw_aid in (pid, '__protagonist__')
        chosen_name: list[str] = ['']
        chosen_text: list[str] = ['']
        error_msg: list[str] = ['']

        def mutate(state: dict):
            if is_pc:
                ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
                w_map = {o['id']: o for o in normalize_wardrobe(ps.get('wardrobe'))}
                if oid and oid not in w_map:
                    error_msg[0] = 'Наряд не найден в гардеробе протагониста.'
                    return
                ps['active_outfit_id'] = oid
                if oid:
                    chosen_name[0] = w_map[oid]['name']
                    chosen_text[0] = w_map[oid]['text']
                    ps['outfit'] = {'text': w_map[oid]['text'], 'scene_visible': True, 'updated_at': utc_now()}
            else:
                baselines = state.setdefault('characters', {}).setdefault('baselines', {})
                cur = dict(baselines.get(raw_aid) or {})
                w_map = {o['id']: o for o in normalize_wardrobe(cur.get('wardrobe'))}
                if oid and oid not in w_map:
                    error_msg[0] = 'Наряд не найден в гардеробе персонажа.'
                    return
                cur['active_outfit_id'] = oid
                if oid:
                    chosen_name[0] = w_map[oid]['name']
                    chosen_text[0] = w_map[oid]['text']
                cur['updated_at'] = utc_now()
                baselines[raw_aid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:wardrobe_switch:{raw_aid}', lock=self.pipeline.db_lock)
        if error_msg[0]:
            return 404, {'error': error_msg[0]}
        return 200, {'status': 'saved', 'commit_id': cid, 'outfit_name': chosen_name[0], 'outfit_text': chosen_text[0]}

    def _wardrobe_batch_tag(self, body: dict) -> tuple[int, dict]:
        tag = str(body.get('tag') or '').strip().lower()
        if tag not in OUTFIT_TAGS:
            return 400, {'error': f'Unsupported tag: {tag}'}
        actor_ids = [str(x).strip() for x in (body.get('actor_ids') or []) if str(x).strip()]
        include_pc = bool(body.get('include_protagonist', True))
        pid = self.pipeline.campaign.protagonist.id
        switched: list[dict] = []
        skipped: list[str] = []

        def mutate(state: dict):
            if include_pc:
                ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
                match = next((o for o in normalize_wardrobe(ps.get('wardrobe')) if o['tag'] == tag), None)
                if match:
                    ps['active_outfit_id'] = match['id']
                    ps['outfit'] = {'text': match['text'], 'scene_visible': True, 'updated_at': utc_now()}
                    switched.append({'actor_id': pid, 'outfit_id': match['id'], 'outfit_name': match['name']})
                else:
                    skipped.append(pid)
            baselines = state.setdefault('characters', {}).setdefault('baselines', {})
            for aid in actor_ids:
                if aid == pid:
                    continue
                cur = dict(baselines.get(aid) or {})
                match = next((o for o in normalize_wardrobe(cur.get('wardrobe')) if o['tag'] == tag), None)
                if match:
                    cur['active_outfit_id'] = match['id']
                    cur['updated_at'] = utc_now()
                    baselines[aid] = cur
                    switched.append({'actor_id': aid, 'outfit_id': match['id'], 'outfit_name': match['name']})
                else:
                    skipped.append(aid)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:wardrobe_batch:{tag}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid, 'switched': switched, 'skipped': skipped}

    def _character_save_gear(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}
        gear = normalize_gear(body.get('gear'))

        def mutate(state: dict):
            baselines = state.setdefault('characters', {}).setdefault('baselines', {})
            cur = dict(baselines.get(aid) or {})
            cur['gear'] = gear
            cur['updated_at'] = utc_now()
            baselines[aid] = cur

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:gear:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid, 'gear': gear}

    def _protagonist_save_gear(self, body: dict) -> tuple[int, dict]:
        has_gear = 'gear' in body
        gear = normalize_gear(body.get('gear')) if has_gear else None
        has_replace = 'gear_replace_native' in body

        def mutate(state: dict):
            ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
            if has_gear:
                ps['gear'] = gear
            if has_replace:
                ps['gear_replace_native'] = bool(body.get('gear_replace_native'))

        cid = write_commit(self.db, self.tree, mutate, origin='panel:pc_gear', lock=self.pipeline.db_lock)
        out = {'status': 'saved', 'commit_id': cid}
        if has_gear:
            out['gear'] = gear
        if has_replace:
            out['gear_replace_native'] = bool(body.get('gear_replace_native'))
        return 200, out

    def _gear_toggle(self, body: dict) -> tuple[int, dict]:
        raw_aid = str(body.get('actor_id') or '').strip()
        item_id = str(body.get('item_id') or '').strip()
        if not raw_aid or not item_id:
            return 400, {'error': 'actor_id and item_id are required.'}
        equipped = bool(body.get('equipped', False))
        pid = self.pipeline.campaign.protagonist.id
        is_pc = raw_aid in (pid, '__protagonist__')
        found_name: list[str] = ['']
        found_flag: list[bool] = [False]

        def mutate(state: dict):
            if is_pc:
                container = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
            else:
                baselines = state.setdefault('characters', {}).setdefault('baselines', {})
                container = dict(baselines.get(raw_aid) or {})
            gear_list = normalize_gear(container.get('gear'))
            for g in gear_list:
                if g['id'] == item_id:
                    g['equipped'] = equipped
                    found_name[0] = g['name']
                    found_flag[0] = True
                    break
            if not found_flag[0]:
                return
            container['gear'] = gear_list
            if not is_pc:
                container['updated_at'] = utc_now()
                state.setdefault('characters', {}).setdefault('baselines', {})[raw_aid] = container

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:gear_toggle:{raw_aid}', lock=self.pipeline.db_lock)
        if not found_flag[0]:
            return 404, {'error': 'Предмет снаряжения не найден.'}
        return 200, {'status': 'saved', 'commit_id': cid, 'item_name': found_name[0], 'equipped': equipped}

    def _gear_batch_preset(self, body: dict) -> tuple[int, dict]:
        mode = str(body.get('mode') or '').strip().lower()
        if mode not in ('unarm', 'training', 'combat', 'stealth', 'travel'):
            return 400, {'error': f'Unsupported gear preset mode: {mode}'}
        actor_ids = [str(x).strip() for x in (body.get('actor_ids') or []) if str(x).strip()]
        include_pc = bool(body.get('include_protagonist', True))
        pid = self.pipeline.campaign.protagonist.id
        changed_actors: list[str] = []

        def apply_mode(gear_list: list[dict]) -> bool:
            changed = False
            for g in gear_list:
                tags = set(g.get('tags') or [])
                prev = bool(g.get('equipped', False))
                nxt = prev
                if mode == 'unarm':
                    nxt = 'everyday' in tags
                elif mode == 'training':
                    if 'training' in tags:
                        nxt = True
                    elif 'combat' in tags and 'everyday' not in tags:
                        nxt = False
                elif mode == 'combat':
                    if 'combat' in tags:
                        nxt = True
                    elif 'training' in tags and 'everyday' not in tags:
                        nxt = False
                elif mode == 'stealth':
                    if 'stealth' in tags:
                        nxt = True
                    elif ('combat' in tags or 'training' in tags) and 'everyday' not in tags:
                        nxt = False
                elif mode == 'travel':
                    if 'travel' in tags:
                        nxt = True
                if nxt != prev:
                    g['equipped'] = nxt
                    changed = True
            return changed

        def mutate(state: dict):
            if include_pc:
                ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
                pc_gear = normalize_gear(ps.get('gear'))
                if pc_gear and apply_mode(pc_gear):
                    ps['gear'] = pc_gear
                    changed_actors.append(pid)
            baselines = state.setdefault('characters', {}).setdefault('baselines', {})
            for aid in actor_ids:
                if aid == pid:
                    continue
                cur = dict(baselines.get(aid) or {})
                npc_gear = normalize_gear(cur.get('gear'))
                if npc_gear and apply_mode(npc_gear):
                    cur['gear'] = npc_gear
                    cur['updated_at'] = utc_now()
                    baselines[aid] = cur
                    changed_actors.append(aid)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:gear_batch:{mode}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid, 'changed_actors': changed_actors}

    def _get_world_clocks(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            return {'clocks': list(extract_clocks(state).values()), 'commit_id': cid}

    def _get_pacing(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            ws = state.get('world_state') or {}
            return {'contract': normalize_contract(ws.get('contract')), 'ego': normalize_ego(ws.get('ego'))}

    def _pacing_save(self, body: dict) -> tuple[int, dict]:
        def mutate(state: dict):
            ws = state.setdefault('world_state', {})
            if isinstance(body.get('contract'), dict):
                ws['contract'] = normalize_contract(body['contract'])
            if isinstance(body.get('ego'), dict):
                ws['ego'] = normalize_ego(body['ego'])

        cid = write_commit(self.db, self.tree, mutate, origin='panel:pacing', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _get_maintenance(self) -> dict:
        candidates = self.maintenance.find_condense_candidates(min_chars=800)
        belief_candidates = self.maintenance.find_belief_candidates(min_count=12)
        day_groups, unpinned_eps = self.maintenance.list_compressible_episodes()
        pid = self.pipeline.campaign.protagonist.id
        scene_clusters = cluster_episodes_by_scene(unpinned_eps, protagonist_id=pid, group_by_day=True)
        period_clusters = cluster_episodes_by_scene(unpinned_eps, protagonist_id=pid, group_by_day=False)
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cur_date = str((state.get('scene') or {}).get('clock') or '')[:10]
            arcs_map = (state.get('episodes') or {}).get('arcs') or {}
            existing_arcs = [
                {
                    **v,
                    'char_len': len(format_arc_event_text(
                        str(v.get('title') or v.get('id') or ''),
                        str(v.get('summary') or ''),
                        list(v.get('anchors') or []),
                        is_chapter=bool(v.get('is_chapter')),
                    )),
                }
                for v in arcs_map.values()
                if isinstance(v, dict)
            ] if isinstance(arcs_map, dict) else []
            rows = self.db.execute(
                "SELECT id, kind, status, output_node, created_at FROM assistant_jobs "
                "WHERE kind IN ('arc_compress', 'condense', 'belief_compress') ORDER BY created_at DESC LIMIT 20"
            ).fetchall()
            jobs = [
                {'id': r[0], 'kind': r[1], 'status': r[2], 'output': self.tree.get(text_node(r[3])) if r[3] else None, 'created_at': r[4]}
                for r in rows
            ]
        return {
            'commit_id': cid,
            'current_date': cur_date,
            'condense_candidates': candidates,
            'belief_candidates': belief_candidates,
            'arc_day_groups': day_groups,
            'arc_scene_clusters': scene_clusters,
            'arc_period_clusters': period_clusters,
            'compressible_episodes': unpinned_eps,
            'existing_arcs': existing_arcs,
            'library_audit': self.arc_studio.latest_library_audit(),
            'studio_jobs': self.arc_studio.list_jobs(limit=15),
            'jobs': jobs,
        }

    def _maint_arc(self, body: dict) -> tuple[int, dict]:
        ids = [int(x) for x in (body.get('event_ids') or [])]
        draft = self.maintenance.create_arc_draft(
            event_ids=ids,
            title=str(body.get('title') or ''),
            include_important=bool(body.get('include_important', False)),
        )
        return 200, {'status': 'draft', 'draft': draft}

    def _maint_arc_update(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        if not jid:
            return 400, {'error': 'job_id is required.'}
        draft = self.maintenance.update_arc_draft(
            jid,
            title=body.get('title'),
            summary=body.get('summary'),
            known_by=body.get('known_by') if isinstance(body.get('known_by'), list) else None,
            important=body.get('important') if 'important' in body else None,
            date_start=body.get('date_start') if 'date_start' in body else None,
            date_end=body.get('date_end') if 'date_end' in body else None,
        )
        return 200, {'status': 'saved', 'draft': draft}

    def _maint_arc_unfold(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('arc_id') or body.get('job_id') or '').strip()
        if not aid:
            return 400, {'error': 'arc_id is required.'}
        cid, restored = self.maintenance.unfold_arc(aid)
        return 200, {'status': 'unfolded', 'arc_id': aid, 'restored_count': restored, 'commit_id': cid}

    def _maint_condense(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        draft = self.maintenance.create_condense_draft(actor_id=aid)
        return 200, {'status': 'draft', 'draft': draft}

    def _maint_accept(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        kind = str(body.get('kind') or '').strip()
        if kind == 'arc_compress':
            cid = self.maintenance.accept_arc_draft(jid)
        elif kind == 'belief_compress':
            cid = self.suggesters.accept_belief_compression(jid)
        else:
            cid = self.maintenance.accept_condense_draft(jid)
        return 200, {'status': 'accepted', 'commit_id': cid}

    def _maint_discard(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        ok = self.maintenance.discard_job(jid)
        return 200, {'status': 'discarded' if ok else 'unchanged'}

    def _import_evo_presets(self, body: dict) -> tuple[int, dict]:
        default_evo = Path(__file__).resolve().parent.parent.parent.parent / 'Connector_Evo' / 'data' / 'presets.json'
        src = Path(body.get('path')) if body.get('path') else default_evo
        res = import_evo_presets(src, self.pipeline.presets)
        return 200, res

    # ---- Review Turns, Call Detail, Live Scene Actions, Living World, Suggesters & Dispatcher ----

    def _get_review_turns(self, *, limit: int = 80, before_seq: int | None = None) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            rmeta = state.get('review_meta') or {}
            turns = self.pipeline.ledger.list_turns_with_status(
                self.tree,
                accepted_calls=set(rmeta.get('accepted_calls') or []),
                undo_calls=set(rmeta.get('undo_calls') or []),
                limit=limit,
                before_seq=before_seq,
            )
            return {'turns': turns}

    def _get_call_detail(self, call_id: str) -> tuple[int, str, bytes]:
        with self.pipeline.db_lock:
            row = self.db.execute(
                'SELECT id, seq, status, error, request_node, response_node, usage_node, created_at FROM calls WHERE id=?',
                (call_id,),
            ).fetchone()
            if row is None:
                return self._json(404, {'error': 'call_not_found'})
            tr_row = self.db.execute('SELECT trace_node FROM call_context_traces WHERE call_id=?', (call_id,)).fetchone()
            return self._json(200, {
                'id': row[0],
                'seq': row[1],
                'status': row[2],
                'error': row[3],
                'request': self.tree.get(text_node(row[4])) if row[4] else None,
                'response': self.tree.get(text_node(row[5])) if row[5] else None,
                'usage': self.tree.get(text_node(row[6])) if row[6] else None,
                'trace': self._trace_with_usage(tr_row[0], row[6]) if tr_row else None,
                'created_at': row[7],
            })

    def _get_dispatch_detail(self, dispatch_id: int) -> tuple[int, str, bytes]:
        with self.pipeline.db_lock:
            row = self.db.execute(
                'SELECT id, call_id, role, purpose, route_name, transport, model, status, http_status, error, '
                'elapsed_seconds, prompt_tokens, completion_tokens, cost_usd, request_node, response_node, created_at '
                'FROM llm_dispatch_log WHERE id=?',
                (int(dispatch_id),),
            ).fetchone()
            if row is None:
                return self._json(404, {'error': 'dispatch_not_found'})
            return self._json(200, {
                'id': row[0],
                'call_id': row[1],
                'role': row[2],
                'purpose': row[3],
                'route_name': row[4],
                'transport': row[5],
                'model': row[6],
                'status': row[7],
                'http_status': row[8],
                'error': row[9],
                'elapsed': row[10],
                'prompt_tokens': row[11],
                'completion_tokens': row[12],
                'cost_usd': row[13],
                'request': self.tree.get(text_node(row[14])) if row[14] else None,
                'response': self.tree.get(text_node(row[15])) if row[15] else None,
                'created_at': row[16],
            })

    def _read_legacy_usage(self, response_node):
        # Older immutable dispatches have no separate counters. Never decode their choices.
        return cache_stats(self.tree.get_path(text_node(response_node), 'usage'))

    def _get_dispatcher(self, *, limit: int = 100) -> dict:
        pm = self.prices.load_map()
        with self.pipeline.db_lock:
            items = []
            logged_writer_calls: set[str] = set()
            total_prompt = 0
            total_completion = 0
            total_usd = 0.0
            by_role: dict[str, dict] = {}

            d_rows = self.db.execute(
                'SELECT d.id, d.call_id, c.seq, d.role, d.purpose, d.route_name, d.transport, d.model, '
                'd.status, d.error, d.elapsed_seconds, d.prompt_tokens, d.completion_tokens, d.cost_usd, d.created_at, '
                'u.cached_tokens, u.cache_write_tokens, CASE WHEN u.dispatch_id IS NULL THEN d.response_node END '
                'FROM llm_dispatch_log d LEFT JOIN calls c ON c.id = d.call_id '
                'LEFT JOIN llm_dispatch_usage u ON u.dispatch_id = d.id '
                'ORDER BY d.id DESC LIMIT ?',
                (limit,),
            ).fetchall()

            for row in d_rows:
                (did, cid, seq, role, purpose, rname, transp, model, st, err, elapsed,
                 pt, ct, raw_cost, created_at, read, written, legacy_response) = row
                cached = self._legacy_usage(legacy_response) if legacy_response else cache_stats({
                    'prompt_tokens': pt, 'cached_tokens': read, 'cache_write_tokens': written,
                })
                if cid and role in ('writer', 'fallback'):
                    logged_writer_calls.add(cid)
                pt_i = cached['prompt_tokens'] if cached['prompt_tokens'] is not None else int(pt or 0)
                ct_i = int(ct or 0)
                usd = round(float(raw_cost), 6) if (raw_cost and float(raw_cost) > 0) else self.prices.estimate_usd(
                    model or '', {'prompt_tokens': pt_i, 'completion_tokens': ct_i}, price_map=pm
                )
                total_prompt += pt_i
                total_completion += ct_i
                total_usd += usd
                rb = by_role.setdefault(role, {'count': 0, 'usd': 0.0})
                rb['count'] += 1
                rb['usd'] = round(rb['usd'] + usd, 4)
                items.append({
                    'source': 'dispatch',
                    **cached,
                    'dispatch_id': did,
                    'call_id': cid or '',
                    'seq': seq,
                    'role': role,
                    'purpose': purpose or role,
                    'route_name': rname or '',
                    'transport': transp or '',
                    'model': model or '',
                    'status': st,
                    'error': err,
                    'elapsed': elapsed,
                    'prompt_tokens': pt_i,
                    'completion_tokens': ct_i,
                    'usd': usd,
                    'created_at': created_at,
                })

            rem = max(0, limit - len(items))
            if rem > 0:
                rows = self.db.execute(
                    'SELECT c.id, c.seq, c.status, c.error, c.usage_node, c.response_node, c.created_at, r.route_node '
                    'FROM calls c LEFT JOIN call_routes r ON r.call_id = c.id '
                    'ORDER BY c.seq DESC LIMIT ?',
                    (rem + len(logged_writer_calls),),
                ).fetchall()
                for cid, seq, st, err, unode, respnode, created_at, rnode in rows:
                    if cid in logged_writer_calls:
                        continue
                    if len(items) >= limit:
                        break
                    usage = self.tree.get(text_node(unode)) if unode else {}
                    if isinstance(usage, str):
                        try:
                            usage = json.loads(usage)
                        except ValueError:
                            usage = {}
                    route = self.tree.get(text_node(rnode)) if rnode else {}
                    model = str((route or {}).get('model') or '')
                    if not model and respnode:
                        model = str(self.tree.get_path(text_node(respnode), 'model') or '')
                    cached = cache_stats(usage)
                    pt = cached['prompt_tokens'] or 0
                    ct = int((usage or {}).get('completion_tokens') or (usage or {}).get('output_tokens') or 0)
                    raw_c = (usage or {}).get('cost')
                    usd = round(float(raw_c), 6) if isinstance(raw_c, (int, float)) and float(raw_c) > 0 else self.prices.estimate_usd(model, usage, price_map=pm)
                    total_prompt += pt
                    total_completion += ct
                    total_usd += usd
                    rb = by_role.setdefault('writer', {'count': 0, 'usd': 0.0})
                    rb['count'] += 1
                    rb['usd'] = round(rb['usd'] + usd, 4)
                    items.append({
                        'source': 'call',
                        **cached,
                        'dispatch_id': None,
                        'call_id': cid,
                        'seq': seq,
                        'role': 'writer',
                        'purpose': 'Писатель (ход игры · архив)',
                        'route_name': str((route or {}).get('name') or ''),
                        'transport': str((route or {}).get('transport') or 'http_api'),
                        'model': model,
                        'status': st,
                        'error': err,
                        'elapsed': None,
                        'prompt_tokens': pt,
                        'completion_tokens': ct,
                        'usd': usd,
                        'created_at': created_at,
                    })

            writer_cache = recent_writer_cache(self.db, self.tree)
            return {
                'items': items,
                'writer_cache': writer_cache,
                'by_role': by_role,
                'totals': {
                    'calls': len(items),
                    'prompt_tokens': total_prompt,
                    'completion_tokens': total_completion,
                    'usd': round(total_usd, 4),
                    'price_models_loaded': len(pm),
                    'cached_tokens': writer_cache['cached_tokens'],
                    'cache_hit_pct': writer_cache['cache_hit_pct'],
                },
            }

    def _get_conflicts(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cur_day = str((state.get('scene') or {}).get('clock') or '')[:10]
            items = list_conflicts(state, current_day=cur_day, leap_years=self.pipeline.campaign.calendar.leap_years)
            return {'current_date': cur_day, 'commit_id': cid, 'conflicts': items}

    def _conflict_save(self, body: dict) -> tuple[int, dict]:
        if 'persistent' in body and type(body['persistent']) is not bool:
            return 400, {'error': 'persistent должен быть логическим значением.'}

        def mutate(state: dict):
            cur_day = str((state.get('scene') or {}).get('clock') or '')[:10]
            save_conflict(state, body, current_day=cur_day)

        with self.pipeline.db_lock:
            expected = body.get('expected_commit')
            if expected is not None and expected != active_commit(self.db):
                return 409, {'error': 'Память изменилась. Обнови список конфликтов.'}
            cid = write_commit(self.db, self.tree, mutate, origin='panel:conflict',
                               expected=expected, lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _conflict_delete(self, body: dict) -> tuple[int, dict]:
        cf_id = str(body.get('id') or '').strip()
        if not cf_id:
            return 400, {'error': 'id is required.'}
        cid = write_commit(self.db, self.tree, lambda s: delete_conflict(s, cf_id) and None, origin=f'panel:conflict_del:{cf_id}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _get_living_world(self) -> dict:
        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            return {
                'bonds': list_bonds(state),
                'reputation': list_reputation_circles(state),
                'lives': list_lives(state),
                'offscreen': list_offscreen_bundle(state),
                'belief_audit': audit_npc_beliefs(state),
            }

    def _get_suggest_jobs(self) -> dict:
        with self.pipeline.db_lock:
            rows = self.db.execute(
                "SELECT id, kind, status, output_node, created_at FROM assistant_jobs "
                "WHERE kind LIKE 'suggest:%' OR kind = 'belief_compress' ORDER BY created_at DESC LIMIT 20"
            ).fetchall()
            return {
                'jobs': [
                    {'id': r[0], 'kind': r[1], 'status': r[2], 'output': self.tree.get(text_node(r[3])) if r[3] else None, 'created_at': r[4]}
                    for r in rows
                ]
            }

    def _live_scene_save_meta(self, body: dict) -> tuple[int, dict]:
        now = utc_now()
        with transaction(self.db, lock=self.pipeline.db_lock):
            row = self.db.execute("SELECT id, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1").fetchone()
            if row is None:
                sid = f'scene_{uuid.uuid4().hex[:10]}'
                brief = {'marks': [], 'beats': []}
                rev = 0
            else:
                sid, bjson, rev = row
                brief = json.loads(bjson or '{}')
            for k in ('theme', 'author_request', 'narrator_note'):
                if k in body:
                    brief[k] = str(body[k] or '').strip()
            if 'desired_beats' in body and body['desired_beats']:
                brief['desired_beats'] = max(2, min(10, int(body['desired_beats'])))
            if isinstance(body.get('participants_prep'), list):
                brief['participants_prep'] = body['participants_prep']
            if row is None:
                self.db.execute(
                    "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                    "VALUES(?, 'open', '', '[]', ?, ?, ?, 1)",
                    (sid, json.dumps(brief, ensure_ascii=False), now, now),
                )
            else:
                self.db.execute(
                    'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
                )
        return 200, {'status': 'saved'}

    def _live_scene_run_director(self, body: dict) -> tuple[int, dict]:
        sc = self._get_live_scene()
        actors = [a['id'] for a in sc.get('actors') or []]
        try:
            res = run_scene_director(
                self.pipeline,
                place_key=str(body.get('place_key') or sc.get('place_key') or ''),
                present_actors=body.get('actors') or actors,
                author_request=str(body.get('author_request') or sc.get('author_request') or ''),
                desired_beats=int(body.get('desired_beats') or sc.get('desired_beats') or 4),
                narrator_note=str(body.get('narrator_note') or sc.get('narrator_note') or ''),
            )
        except ValueError as exc:
            return 400, {'error': str(exc)}
        except RuntimeError as exc:
            return 409, {'error': str(exc)}
        return 200, {'status': 'ok', 'scene_id': res['scene_id']}

    def _live_scene_road_event(self, body: dict) -> tuple[int, dict]:
        sc = self._get_live_scene()
        actors = body.get('actors') or [a['id'] for a in sc.get('actors') or []]
        place = str(body.get('place_key') or sc.get('place_key') or '')
        mode = str(body.get('mode') or 'replace_beats').strip().lower()
        blind = bool(body.get('blind_spoiler', False))
        try:
            if body.get('apply') and isinstance(body.get('event'), dict):
                ev = body['event']
                res = apply_road_event_to_live_scene(
                    self.pipeline,
                    ev,
                    mode=mode,
                    place_key=place,
                    present_actors=actors,
                    blind_spoiler=blind,
                )
                return 200, {'status': 'applied', **res}
            ev = generate_road_event(
                self.pipeline,
                kind=str(body.get('kind') or 'road'),
                hint=str(body.get('hint') or ''),
                place_key=place,
                present_actors=actors,
                blind_spoiler=blind,
            )
            if body.get('apply_immediately'):
                res = apply_road_event_to_live_scene(
                    self.pipeline,
                    ev,
                    mode=mode,
                    place_key=place,
                    present_actors=actors,
                    blind_spoiler=blind,
                )
                if blind:
                    return 200, {
                        'status': 'applied',
                        'blind_spoiler': True,
                        'kind': ev['kind'],
                        'kind_label': ev['kind_label'],
                        'beats_count': res['beats_count'],
                        'scene_id': res['scene_id'],
                        'mode': res['mode'],
                    }
                return 200, {'status': 'applied', 'event': ev, **res}
            return 200, {'status': 'draft', 'event': ev, 'kinds': ROAD_EVENT_KINDS}
        except ValueError as exc:
            return 400, {'error': str(exc)}
        except RuntimeError as exc:
            return 409, {'error': str(exc)}

    def _live_scene_run_corrector(self, body: dict) -> tuple[int, dict]:
        sc = self._get_live_scene()
        with self.pipeline.db_lock:
            head = active_commit(self.db)
            state = self.view.state(head)
            turns = scene_turns(self.pipeline, head, state, scene_id=sc['scene_id'], place=sc['place_key'], limit=1)
            if not turns or not turns[0]['same_scene']:
                return 400, {'error': 'В этой сцене пока нет хода для Корректора.'}
            turn = turns[0]
            day = turn['clock'][:10] or game_day(self.pipeline, head, state)
        try:
            result = run_corrector_for_turn(
                self.pipeline, call_id=turn['call_id'], story=turn['story'], player_action=turn['player_action'],
                place_key=turn['place'], day=day, present_actors=[a['id'] for a in sc['actors']])
        except ValueError as exc:
            return 400, {'error': str(exc)}
        if result is None:
            return 409, {'error': 'Ход, сцена или память изменились. Обнови сцену.'}
        return 200, {'status': 'ok', 'call_id': turn['call_id'], 'plan_locked': result['corrector_meta']['plan_locked']}

    def _live_scene_close(self, body: dict) -> tuple[int, dict]:
        now = utc_now()
        with transaction(self.db, lock=self.pipeline.db_lock):
            row = self.db.execute("SELECT id, opened_at FROM scene_sessions WHERE status='open' LIMIT 1").fetchone()
            if row:
                self.db.execute(
                    "UPDATE scene_sessions SET status='closed', closed_at=?, close_reason='author' WHERE id=?",
                    (now, row[0]),
                )
        return 200, {'status': 'closed'}

    def _bond_save(self, body: dict) -> tuple[int, dict]:
        cid = write_commit(self.db, self.tree, lambda s: save_bond(s, body) and None, origin='panel:bond', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _bond_delete(self, body: dict) -> tuple[int, dict]:
        bid = str(body.get('id') or '').strip()
        if not bid:
            return 400, {'error': 'id is required.'}

        def mutate(state: dict):
            chars = state.setdefault('characters', {})
            for bucket in ('bonds', 'legacy_relationships'):
                mp = chars.get(bucket)
                if isinstance(mp, dict):
                    mp.pop(bid, None)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:bond_del:{bid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _reputation_save(self, body: dict) -> tuple[int, dict]:
        cid = write_commit(self.db, self.tree, lambda s: save_reputation(s, body) and None, origin='panel:reputation', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _life_save(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}

        def mutate(state: dict):
            lives = state.setdefault('world_state', {}).setdefault('lives', {})
            lives[aid] = {
                'actor_id': aid,
                'current_focus': str(body.get('current_focus') or '').strip(),
                'status': str(body.get('status') or 'active').strip(),
                'notes': str(body.get('notes') or '').strip(),
                'updated_at': utc_now(),
            }

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:life:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _life_delete(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        if not aid:
            return 400, {'error': 'actor_id is required.'}

        def mutate(state: dict):
            lives = state.setdefault('world_state', {}).get('lives')
            if isinstance(lives, dict):
                lives.pop(aid, None)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:life_del:{aid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _secret_clue_toggle(self, body: dict) -> tuple[int, dict]:
        sid = str(body.get('secret_id') or '').strip()
        clid = str(body.get('clue_id') or '').strip()
        found = bool(body.get('found', True))

        def mutate(state: dict):
            day = str((state.get('scene') or {}).get('clock') or '')[:10]
            toggle_secret_clue(state, sid, clid, found=found, day=day)

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:clue:{sid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _find_toggle(self, body: dict) -> tuple[int, dict]:
        fid = str(body.get('find_id') or '').strip()
        found = bool(body.get('found', True))

        def mutate(state: dict):
            finds = state.setdefault('world_state', {}).setdefault('finds', {})
            if fid in finds and isinstance(finds[fid], dict):
                finds[fid]['found'] = found
                finds[fid]['status'] = 'found' if found else 'active'

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:find:{fid}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _offscreen_save(self, body: dict) -> tuple[int, dict]:
        sub = str(body.get('subtype') or 'happening').strip().lower()
        title = str(body.get('title') or '').strip()
        text = str(body.get('text') or '').strip()
        if not title and not text:
            return 400, {'error': 'Нужно указать заголовок или описание.'}
        raw_actors = body.get('actors')
        actors = [str(a).strip() for a in raw_actors if str(a).strip()] if isinstance(raw_actors, list) else []
        loc = str(body.get('location') or '').strip()
        vtrace = str(body.get('visible_trace') or '').strip()
        status = str(body.get('status') or 'active').strip()
        item_id = str(body.get('id') or '').strip()
        date_in = str(body.get('date') or '').strip()
        found = bool(body.get('found', False))

        def mutate(state: dict):
            ws = state.setdefault('world_state', {})
            dt = date_in or str((state.get('scene') or {}).get('clock') or '')[:10]
            if sub == 'thread':
                tid = item_id or f'thr_{uuid.uuid4().hex[:8]}'
                threads = ws.setdefault('threads', {})
                prev = threads.get(tid) if isinstance(threads.get(tid), dict) else {}
                threads[tid] = {
                    **prev,
                    'id': tid,
                    'title': title or prev.get('title') or tid,
                    'text': text,
                    'actors': actors,
                    'location': loc,
                    'visible_trace': vtrace,
                    'status': status,
                    'date': dt,
                    'updated_at': utc_now(),
                }
            elif sub == 'find':
                fid = item_id or f'find_{uuid.uuid4().hex[:8]}'
                finds = ws.setdefault('finds', {})
                prev = finds.get(fid) if isinstance(finds.get(fid), dict) else {}
                finds[fid] = {
                    **prev,
                    'id': fid,
                    'title': title or prev.get('title') or fid,
                    'text': text,
                    'actors': actors,
                    'location': loc,
                    'visible_trace': vtrace,
                    'found': found,
                    'status': 'found' if found else status,
                    'date': dt,
                    'updated_at': utc_now(),
                }
            else:
                haps = list(ws.get('offscreen') or [])
                hid = item_id or f'off_{uuid.uuid4().hex[:8]}'
                rec = {
                    'id': hid,
                    'title': title or 'Событие за кадром',
                    'text': text,
                    'actors': actors,
                    'location': loc,
                    'visible_trace': vtrace,
                    'date': dt,
                    'status': status,
                    'updated_at': utc_now(),
                }
                replaced = False
                if item_id:
                    for i, h in enumerate(haps):
                        if isinstance(h, dict) and str(h.get('id') or '') == item_id:
                            rec['created_at'] = h.get('created_at') or utc_now()
                            haps[i] = {**h, **rec}
                            replaced = True
                            break
                if not replaced:
                    rec['created_at'] = utc_now()
                    haps.append(rec)
                ws['offscreen'] = haps

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:offscreen:{sub}', lock=self.pipeline.db_lock)
        return 200, {'status': 'saved', 'commit_id': cid}

    def _offscreen_delete(self, body: dict) -> tuple[int, dict]:
        sub = str(body.get('subtype') or 'happening').strip().lower()
        item_id = str(body.get('id') or '').strip()
        fallback_text = str(body.get('text') or '').strip()
        if not item_id and not fallback_text:
            return 400, {'error': 'id is required.'}

        def mutate(state: dict):
            ws = state.setdefault('world_state', {})
            if sub == 'thread':
                threads = ws.get('threads')
                if isinstance(threads, dict):
                    threads.pop(item_id, None)
            elif sub == 'find':
                finds = ws.get('finds')
                if isinstance(finds, dict):
                    finds.pop(item_id, None)
            else:
                haps = list(ws.get('offscreen') or [])
                kept = []
                removed = False
                for h in haps:
                    if not removed:
                        if isinstance(h, dict) and item_id and str(h.get('id') or '') == item_id:
                            removed = True
                            continue
                        if not item_id and fallback_text:
                            htxt = h if isinstance(h, str) else str(h.get('text') or h.get('summary') or '')
                            if htxt.strip() == fallback_text:
                                removed = True
                                continue
                    kept.append(h)
                ws['offscreen'] = kept

        cid = write_commit(self.db, self.tree, mutate, origin=f'panel:offscreen_del:{sub}', lock=self.pipeline.db_lock)
        return 200, {'status': 'deleted', 'commit_id': cid}

    def _offscreen_to_rumor(self, body: dict) -> tuple[int, dict]:
        return offscreen_to_rumor(self.pipeline, body)

    def _suggest_run(self, body: dict) -> tuple[int, dict]:
        kind = str(body.get('kind') or '').strip()
        raw_actors = body.get('actor_ids')
        actor_ids = [str(a).strip() for a in raw_actors if str(a).strip()] if isinstance(raw_actors, list) else None
        raw_circles = body.get('circles') or body.get('target_circles')
        target_circles = [str(c).strip() for c in raw_circles if str(c).strip()] if isinstance(raw_circles, list) else None
        draft = self.suggesters.suggest(
            kind,
            hint=str(body.get('hint') or ''),
            actor_id=str(body.get('actor_id') or ''),
            actor_ids=actor_ids,
            location=str(body.get('location') or ''),
            focus_mode=str(body.get('focus_mode') or 'mix'),
            target_circles=target_circles,
        )
        return 200, {'status': 'draft', 'draft': draft}

    def _suggest_accept(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        indices = body.get('indices')
        cid = self.suggesters.accept_suggestion(jid, item_indices=indices)
        return 200, {'status': 'accepted', 'commit_id': cid}

    def _suggest_discard(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        try:
            res = self.suggesters.discard_suggestion(jid)
            return 200, res
        except KeyError:
            return 404, {'error': 'Черновик не найден.'}
        except ValueError as exc:
            return 400, {'error': str(exc)}

    def _belief_compress(self, body: dict) -> tuple[int, dict]:
        aid = str(body.get('actor_id') or '').strip()
        draft = self.suggesters.compress_actor_beliefs_draft(aid, target_max=int(body.get('target_max', 12) or 12))
        return 200, {'status': 'draft', 'draft': draft}

    def _belief_compress_accept(self, body: dict) -> tuple[int, dict]:
        jid = str(body.get('job_id') or '').strip()
        cid = self.suggesters.accept_belief_compression(jid)
        return 200, {'status': 'accepted', 'commit_id': cid}
