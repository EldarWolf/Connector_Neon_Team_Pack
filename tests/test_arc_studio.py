"""Tests for 3-stage Arc Studio (Cartographer -> Synthesizer -> Loss Auditor -> Atomic Apply & Unfold)."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from connector_neon.assemble import event_warmth
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline, start_server
from connector_neon.memory import CampaignView, active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import ArcStudio, TwoStepReview
from connector_neon.review.maintenance import MemoryMaintenance
from connector_neon.store import node_text, open_store


class ArcStudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "fodlan", "title": "Fodlan", "protagonist": {"id": "aiden", "name": "Айден"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _seed_events(self, pipeline: TurnPipeline, items: list[dict]) -> list[int]:
        def after(cid):
            for ev in items:
                self.db.execute(
                    'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                    (cid, node_text(pipeline.tree.put(ev))),
                )
        write_commit(self.db, pipeline.tree, lambda s: None, origin='test:seed', after=after, lock=pipeline.db_lock)
        return [int(e['id']) for e in CampaignView(self.db, pipeline.tree).events(active_commit(self.db))]

    def test_three_stage_episodes_flow_important_context_audit_and_partial_unfold(self):
        seen_payloads: list[dict] = []

        def fake_llm(role, route, body):
            user_obj = json.loads(body['messages'][-1]['content'])
            seen_payloads.append(user_obj)
            n = len(seen_payloads)
            if n == 1:
                ids = [x['id'] for x in user_obj['pool']]
                imp_id = user_obj['important_context_readonly'][0]['id']
                # Deliberately try to sneak read-only important ID into g1 — backend must strip it!
                out = {
                    'groups': [
                        {'title': 'Тренировка у конюшен', 'rationale': 'Общая сцена', 'item_ids': [ids[0], ids[1], imp_id]},
                        {'title': 'Разговор в библиотеке', 'rationale': 'Вторая сцена', 'item_ids': [ids[2], ids[3]]},
                    ],
                    'keep_separate': [{'item_id': ids[4], 'reason': 'Одиночный эпизод'}],
                }
            elif n == 2:
                out = {'arcs': [
                    {
                        'group_id': g['group_id'], 'title': g['title_hint'],
                        'summary': f"Сводка по {g['title_hint']}.",
                        'anchors': ['Обещание вернуть конфету', 'Подлог дат Манфорда'],
                        'witness_notes': 'Эдельгард видела только вторую часть',
                    }
                    for g in user_obj['groups']
                ]}
            else:
                out = {'audits': [
                    {
                        'group_id': p['group_id'],
                        'status': 'warnings' if idx == 0 else 'clean',
                        'missing_details': ['Забыли про старую лодку'] if idx == 0 else [],
                        'epistemic_risks': [],
                        'suggested_summary': 'Уточнённая сводка с лодкой и конфетой.' if idx == 0 else '',
                        'suggested_anchors': ['Конфета', 'Старая лодка', 'Подлог Манфорда'] if idx == 0 else [],
                    }
                    for idx, p in enumerate(user_obj['pairs'])
                ]}
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps(out, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        eids = self._seed_events(pipeline, [
            {'date': '1180-06-01', 'text': 'Разминка с Хьюбертом у конюшен.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted'},
            {'date': '1180-06-01', 'text': 'Разговор о лодке и конфете.', 'known_by': ['aiden', 'hubert', 'edelgard'], 'visibility': 'restricted'},
            {'date': '1180-06-01', 'text': 'Клятва под деревом.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted', 'important': True},
            {'date': '1180-06-02', 'text': 'Архив в библиотеке.', 'known_by': ['aiden', 'monica'], 'visibility': 'restricted'},
            {'date': '1180-06-02', 'text': 'Записи Манфорда Глостера.', 'known_by': ['aiden', 'monica'], 'visibility': 'restricted'},
            {'date': '1180-06-02', 'text': 'Короткая встреча на рынке.', 'known_by': ['aiden', 'felix'], 'visibility': 'restricted'},
        ])
        studio = ArcStudio(pipeline)
        plan_draft = studio.run_plan(mode='episodes', item_ids=eids, include_important=False)
        self.assertEqual(len(plan_draft['skipped_important_ids']), 1)
        self.assertEqual(len(plan_draft['important_context']), 1)
        self.assertEqual(plan_draft['important_context'][0]['id'], eids[2])
        # Important episode was stripped out of Cartographer groups!
        all_grouped = [i for g in plan_draft['plan']['groups'] for i in g['item_ids']]
        self.assertNotIn(eids[2], all_grouped)
        self.assertEqual(len(plan_draft['plan']['groups']), 2)
        self.assertEqual(plan_draft['plan']['groups'][0]['common_knowers'], ['aiden', 'hubert'])
        self.assertTrue(plan_draft['plan']['groups'][0]['mixed_witnesses'])

        # Simulate tab reload with fresh ArcStudio instance (persistence in assistant_jobs!)
        studio2 = ArcStudio(pipeline)
        synth = studio2.run_synthesize(plan_draft['job_id'])
        self.assertEqual(synth['stage'], 'synthesized')
        self.assertEqual(len(synth['arcs']), 2)
        audited = studio2.run_audit(plan_draft['job_id'])
        self.assertEqual(audited['stage'], 'audited')
        self.assertEqual(audited['arcs'][0]['audit']['status'], 'warnings')
        fixed = studio2.apply_audit_suggestion(plan_draft['job_id'], audited['arcs'][0]['group_id'])
        self.assertIn('лодкой', fixed['arcs'][0]['summary'])
        self.assertIn('Старая лодка', fixed['arcs'][0]['anchors'])
        self.assertTrue(fixed['arcs'][0]['audit']['applied_suggestion'])

        res = studio2.apply_job(plan_draft['job_id'])
        self.assertEqual(res['count'], 2)
        view = CampaignView(self.db, pipeline.tree)
        evs_after = view.events(res['commit_id'])
        # 1 protected important + 1 keep_separate + 2 new arcs = 4 active events
        self.assertEqual(len(evs_after), 4)
        arc_evs = [e for e in evs_after if e.get('kind') == 'arc']
        self.assertTrue(any('Ключевые детали: Конфета; Старая лодка; Подлог Манфорда' in e['text'] for e in arc_evs))

        # Unfolding arc #1 restores ONLY its 2 episodes and leaves arc #2 untouched!
        maint = MemoryMaintenance(pipeline)
        cid_u, restored = maint.unfold_arc(res['arc_ids'][0])
        self.assertEqual(restored, 2)
        evs_u = view.events(cid_u)
        self.assertEqual(len([e for e in evs_u if e.get('kind') == 'arc']), 1)
        self.assertEqual(len(evs_u), 5)

    def test_important_inheritance_and_chapter_consolidation_with_lossless_unfold(self):
        def fake_llm(role, route, body):
            u = json.loads(body['messages'][-1]['content'])
            if 'pool' in u:
                ids = [x['id'] for x in u['pool']]
                if u['mode'] == 'episodes':
                    out = {'groups': [
                        {'title': 'Арка клятвы', 'rationale': '1', 'item_ids': ids[:2]},
                        {'title': 'Арка дороги', 'rationale': '2', 'item_ids': ids[2:4]},
                    ], 'keep_separate': []}
                else:
                    out = {'groups': [{'title': 'Глава 1: Начало пути', 'rationale': 'Общая глава', 'item_ids': ids}], 'keep_separate': []}
            elif 'groups' in u:
                out = {'arcs': [
                    {'group_id': g['group_id'], 'title': g['title_hint'], 'summary': f"Итог: {g['title_hint']}.", 'anchors': ['Клятва под деревом'], 'witness_notes': ''}
                    for g in u['groups']
                ]}
            else:
                out = {'audits': [{'group_id': p['group_id'], 'status': 'clean', 'missing_details': [], 'epistemic_risks': [], 'suggested_summary': '', 'suggested_anchors': []} for p in u['pairs']]}
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps(out, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        eids = self._seed_events(pipeline, [
            {'date': '1180-06-01', 'text': 'Клятва под деревом.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted', 'important': True},
            {'date': '1180-06-01', 'text': 'Уход со двора.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted'},
            {'date': '1180-06-03', 'text': 'Выезд к Гаспару.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted'},
            {'date': '1180-06-04', 'text': 'Привал у реки.', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted'},
        ])
        studio = ArcStudio(pipeline)
        d1 = studio.run_plan(mode='episodes', item_ids=eids, include_important=True)
        studio.run_synthesize(d1['job_id'])
        studio.run_audit(d1['job_id'])
        r1 = studio.apply_job(d1['job_id'])
        view = CampaignView(self.db, pipeline.tree)
        st1 = view.state(r1['commit_id'])
        arc1, arc2 = r1['arc_ids']
        self.assertTrue(st1['episodes']['arcs'][arc1]['important'])
        self.assertFalse(st1['episodes']['arcs'][arc2]['important'])
        arc1_ev = next(e for e in view.events(r1['commit_id']) if e.get('arc_id') == arc1)
        self.assertGreaterEqual(event_warmth(arc1_ev, '1180-10-01'), 0.55)

        # Now consolidate both arcs into a Chapter (mode='arcs')
        d2 = studio.run_plan(mode='arcs', item_ids=[arc1, arc2], include_important=True)
        studio.run_synthesize(d2['job_id'])
        studio.run_audit(d2['job_id'])
        r2 = studio.apply_job(d2['job_id'])
        chap_id = r2['arc_ids'][0]
        st2 = view.state(r2['commit_id'])
        self.assertEqual(set(st2['episodes']['arcs'].keys()), {chap_id})
        self.assertEqual(st2['episodes']['arcs'][chap_id]['source_arc_ids'], [arc1, arc2])
        self.assertTrue(st2['episodes']['arcs'][chap_id]['important'])
        chap_evs = view.events(r2['commit_id'])
        self.assertEqual(len(chap_evs), 1)
        self.assertTrue(chap_evs[0]['text'].startswith('[Глава: Глава 1: Начало пути]'))

        # Lossless unfold restores both child arcs + their active memory events!
        maint = MemoryMaintenance(pipeline)
        cid_u, restored = maint.unfold_arc(chap_id)
        self.assertEqual(restored, 2)
        st3 = view.state(cid_u)
        self.assertEqual(set(st3['episodes']['arcs'].keys()), {arc1, arc2})
        self.assertEqual(len(view.events(cid_u)), 2)
        # And child arc #2 can still be unfolded back to its raw episodes!
        cid_u2, restored2 = maint.unfold_arc(arc2)
        self.assertEqual(restored2, 2)
        self.assertEqual(len(view.events(cid_u2)), 3)

    def test_panel_http_arc_studio_endpoints_conflict_and_discard(self):
        def fake_llm(role, route, body):
            u = json.loads(body['messages'][-1]['content'])
            if 'pool' in u:
                out = {'groups': [{'title': 'Утро', 'rationale': 'r', 'item_ids': [x['id'] for x in u['pool']]}], 'keep_separate': []}
            elif 'groups' in u:
                out = {'arcs': [{'group_id': g['group_id'], 'title': 'Утро', 'summary': 'Сводка.', 'anchors': ['Якорь 1'], 'witness_notes': ''} for g in u['groups']]}
            else:
                out = {'audits': [{'group_id': p['group_id'], 'status': 'clean', 'missing_details': [], 'epistemic_risks': [], 'suggested_summary': '', 'suggested_anchors': []} for p in u['pairs']]}
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps(out, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        eids = self._seed_events(pipeline, [
            {'date': '1180-06-05', 'text': 'Эп 1', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted'},
            {'date': '1180-06-05', 'text': 'Эп 2', 'known_by': ['aiden', 'felix'], 'visibility': 'restricted'},
        ])
        panel = PanelApi(pipeline, TwoStepReview(pipeline), backups_dir=Path(self.tmp.name) / 'backups')
        server = start_server(pipeline, panel, host='127.0.0.1', port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def req(method, path, payload=None):
            data = json.dumps(payload).encode('utf-8') if payload is not None else None
            r = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read().decode('utf-8')

        try:
            st, html_txt = req('GET', '/panel')
            self.assertEqual(st, 200)
            self.assertIn('renderArcStudioSection', html_txt)
            self.assertNotIn('__ARC_STUDIO_JS__', html_txt)

            _, plan_raw = req('POST', '/panel/api/arc-studio/plan', {'mode': 'episodes', 'item_ids': eids})
            jid = json.loads(plan_raw)['draft']['job_id']
            req('POST', '/panel/api/arc-studio/synthesize', {'job_id': jid})
            _, aud_raw = req('POST', '/panel/api/arc-studio/audit', {'job_id': jid})
            aud_arc = json.loads(aud_raw)['draft']['arcs'][0]
            # Disjoint NPCs (hubert vs felix) MUST trigger deterministic epistemic warning!
            self.assertEqual(aud_arc['audit']['status'], 'warnings')
            self.assertTrue(aud_arc['audit']['epistemic_risks'])

            # Stale expected_commit returns HTTP 409
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                req('POST', '/panel/api/arc-studio/apply', {'job_id': jid, 'expected_commit': 999999})
            self.assertEqual(ctx.exception.code, 409)

            _, app_raw = req('POST', '/panel/api/arc-studio/apply', {'job_id': jid, 'expected_commit': active_commit(self.db)})
            self.assertEqual(json.loads(app_raw)['count'], 1)
            _, jobs_raw = req('GET', '/panel/api/arc-studio/jobs')
            self.assertEqual(json.loads(jobs_raw)['jobs'][0]['status'], 'accepted')
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
