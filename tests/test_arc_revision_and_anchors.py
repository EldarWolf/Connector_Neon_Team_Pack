"""Tests for protected anchors in prompt formatting, Arc Studio revise mode, and library audit."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from connector_neon.connector import TurnPipeline  # noqa: F401
from connector_neon.assemble.selector import format_episode_for_prompt
from connector_neon.campaign.schema import CalendarConfig, CampaignConfig, ProtagonistConfig
from connector_neon.memory import CampaignView, active_commit, empty_memory_state, ensure_root_commit, write_commit
from connector_neon.review.arc_studio import ArcStudio, format_arc_event_text
from connector_neon.review.maintenance import MemoryMaintenance
from connector_neon.store import TreeStore, node_text, open_store


def _make_campaign() -> CampaignConfig:
    return CampaignConfig(
        id='test-arc-revise',
        title='Test Arc Revise',
        root=Path('.'),
        raw={},
        protagonist=ProtagonistConfig(id='aiden', name='Айден', aliases=('Айдена',)),
        calendar=CalendarConfig(leap_years=False, default_date='1180-06-03'),
        factions={'church': 'Церковь', 'blue_lions': 'Синие Львы'},
    )


class _DummyPipeline:
    def __init__(self, db, tree, campaign, reply_queue: list[dict]):
        self.db = db
        self.tree = tree
        self.view = CampaignView(db, tree)
        self.campaign = campaign
        self.db_lock = threading.RLock()
        self.calls: list[dict] = []
        self._replies = list(reply_queue)

    def dispatch_llm(self, role, body, *, purpose=''):
        self.calls.append({'role': role, 'body': body, 'purpose': purpose})
        idx = min(len(self.calls) - 1, len(self._replies) - 1)
        content = json.dumps(self._replies[idx], ensure_ascii=False)
        return {'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]}


class ProtectedAnchorsFormattingTests(unittest.TestCase):
    def test_chapter_and_arc_anchors_never_clipped_even_on_early_match(self):
        long_summary = ('Начало главы про тренировку и дорогу. ' + ('Подробное описание событий. ' * 120)).strip()
        anchors = ['Клятва Димитрия', 'Улики у восточной заставы', 'Обещание угрей на Луну Гирлянд']
        full_text = format_arc_event_text('Синие Львы', long_summary, anchors, is_chapter=True)
        ev = {'kind': 'arc', 'is_chapter': True, 'text': full_text, 'anchors': anchors}

        # Query matches the very start of summary — previously anchors at the tail were silently lost!
        out = format_episode_for_prompt(ev, 'Начало главы тренировку', default_limit=900, arc_limit=1600, chapter_limit=2400)
        self.assertLessEqual(len(out), 2410)
        self.assertIn('Ключевые детали:', out)
        for a in anchors:
            self.assertIn(a, out)

        # Arc uses 1600 limit, still keeps anchors intact
        arc_ev = {'kind': 'arc', 'is_chapter': False, 'text': format_arc_event_text('Арка', long_summary, anchors), 'anchors': anchors}
        arc_out = format_episode_for_prompt(arc_ev, 'Начало', default_limit=900, arc_limit=1600, chapter_limit=2400)
        self.assertLessEqual(len(arc_out), 1610)
        self.assertIn('Клятва Димитрия', arc_out)
        self.assertIn('Обещание угрей на Луну Гирлянд', arc_out)

        # Plain episode stays at 900
        plain_ev = {'kind': 'event', 'text': 'А' * 1500}
        plain_out = format_episode_for_prompt(plain_ev, 'Б', default_limit=900, arc_limit=1600, chapter_limit=2400)
        self.assertLessEqual(len(plain_out), 905)


class ArcStudioReviseAndAuditTests(unittest.TestCase):
    def _seed_db(self, db, tree):
        ensure_root_commit(db, tree)
        big_summary = 'Очень длинная арка. ' + ('Важная деталь пути. ' * 240)
        state = empty_memory_state()
        state['episodes']['arcs'] = {
            'chap_lions': {
                'id': 'chap_lions',
                'title': 'Синие Львы',
                'summary': 'Глава об обучении Синих Львов.',
                'anchors': ['Урок стойки'],
                'date': '1180-05-20',
                'game_date': '1180-05-10',
                'game_date_end': '1180-05-20',
                'is_chapter': True,
                'known_by': ['aiden', 'dimitri', 'felix'],
                'visibility': 'restricted',
                'folded_event_ids': [],
            },
            'arc_sparring': {
                'id': 'arc_sparring',
                'title': 'Спарринг и совет',
                'summary': big_summary,
                'anchors': ['Реванш Феликса'],
                'date': '1180-05-28',
                'game_date': '1180-05-28',
                'game_date_end': '1180-05-28',
                'is_chapter': False,
                'known_by': ['aiden', 'felix'],
                'visibility': 'restricted',
                'folded_event_ids': [],
            },
            'arc_private': {
                'id': 'arc_private',
                'title': 'Тихий вечер с Ингрид',
                'summary': 'Приватный разговор только вдвоём.',
                'anchors': ['Старый амулет'],
                'date': '1180-06-01',
                'game_date': '1180-06-01',
                'game_date_end': '1180-06-01',
                'is_chapter': False,
                'known_by': ['aiden', 'ingrid'],
                'visibility': 'restricted',
                'folded_event_ids': [],
            },
        }
        cid = write_commit(db, tree, lambda st: st.update(state), origin='test:seed')
        # Add matching memory_events for arcs + 1 raw episode
        ev_ids = {}
        for aid, rec in state['episodes']['arcs'].items():
            cur = db.execute(
                'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                (cid, node_text(tree.put({
                    'kind': 'arc', 'arc_id': aid, 'is_chapter': rec['is_chapter'],
                    'date': rec['date'], 'game_date': rec['game_date'], 'game_date_end': rec['game_date_end'],
                    'text': format_arc_event_text(rec['title'], rec['summary'], rec['anchors'], is_chapter=rec['is_chapter']),
                    'anchors': rec['anchors'], 'known_by': rec['known_by'], 'visibility': rec['visibility'],
                }))),
            )
            ev_ids[aid] = cur.lastrowid
        cur_ep = db.execute(
            'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
            (cid, node_text(tree.put({
                'kind': 'event', 'date': '1180-06-02', 'game_date': '1180-06-02',
                'text': 'Димитрий и Феликс договорились о выезде на восточную заставу 3 дня Луны Гирлянд.',
                'known_by': ['aiden', 'dimitri', 'felix'], 'visibility': 'restricted',
            }))),
        )
        ev_ids['ep_new'] = cur_ep.lastrowid
        db.commit()
        return cid, ev_ids

    def test_revise_merges_arc_and_episode_and_unfolds_losslessly(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'test.sqlite3', create=True)
            try:
                tree = TreeStore(db)
                camp = _make_campaign()
                self._seed_db(db, tree)
                _, ev_ids = active_commit(db), {}
                # Fetch exact seeded IDs
                rows = db.execute('SELECT id, payload_node FROM memory_events').fetchall()
                from connector_neon.store import text_node
                for eid, pn in rows:
                    obj = tree.get(text_node(pn))
                    if obj.get('arc_id'):
                        ev_ids[obj['arc_id']] = eid
                    else:
                        ev_ids['ep_new'] = eid

                synth_reply = {
                    'arcs': [{
                        'group_id': 'g1',
                        'title': 'Синие Львы: учёба и подготовка к заставе',
                        'summary': 'Глава об обучении Синих Львов, спарринге с Феликсом и договорённости о выезде на восточную заставу.',
                        'anchors': ['Урок стойки', 'Реванш Феликса', 'Выезд 3 дня Луны Гирлянд'],
                        'witness_notes': 'Спарринг видел только Феликс.',
                    }]
                }
                audit_reply = {
                    'audits': [{
                        'group_id': 'g1',
                        'status': 'clean',
                        'missing_details': [],
                        'epistemic_risks': [],
                        'suggested_summary': '',
                        'suggested_anchors': [],
                    }]
                }
                pipe = _DummyPipeline(db, tree, camp, [synth_reply, audit_reply])
                studio = ArcStudio(pipe)
                maint = MemoryMaintenance(pipe)

                draft = studio.run_revise_draft(
                    target_arc_id='chap_lions',
                    add_arc_ids=['arc_sparring'],
                    add_episode_ids=[ev_ids['ep_new']],
                    as_chapter=True,
                    tighten=True,
                    hint='Обнови главу Львов',
                    auto_synthesize=True,
                )
                self.assertEqual(draft['mode'], 'revise')
                self.assertEqual(draft['stage'], 'synthesized')
                # Verify oversized arc_sparring was NOT clipped at 1400 chars before Synthesizer!
                synth_user = pipe.calls[0]['body']['messages'][1]['content']
                self.assertGreater(len(synth_user), 4000)

                draft_aud = studio.run_audit(draft['job_id'])
                self.assertEqual(draft_aud['stage'], 'audited')

                applied = studio.apply_job(draft['job_id'])
                new_chap_id = applied['arc_ids'][0]
                self.assertTrue(new_chap_id.startswith('chap_'))

                head1 = active_commit(db)
                st1 = pipe.view.state(head1)
                arcs1 = st1['episodes']['arcs']
                self.assertIn(new_chap_id, arcs1)
                self.assertNotIn('chap_lions', arcs1)
                self.assertNotIn('arc_sparring', arcs1)
                self.assertIn('arc_private', arcs1)
                # Raw episode & old arcs must be retired from active events
                active_ids = {int(e['id']) for e in pipe.view.events(head1)}
                self.assertNotIn(ev_ids['ep_new'], active_ids)
                self.assertNotIn(ev_ids['chap_lions'], active_ids)
                self.assertNotIn(ev_ids['arc_sparring'], active_ids)

                # Unfold restores EVERYTHING losslessly!
                _cid2, _cnt = maint.unfold_arc(new_chap_id)
                head2 = active_commit(db)
                st2 = pipe.view.state(head2)
                arcs2 = st2['episodes']['arcs']
                self.assertNotIn(new_chap_id, arcs2)
                self.assertIn('chap_lions', arcs2)
                self.assertIn('arc_sparring', arcs2)
                active_ids2 = {int(e['id']) for e in pipe.view.events(head2)}
                self.assertIn(ev_ids['ep_new'], active_ids2)
                self.assertIn(ev_ids['chap_lions'], active_ids2)
                self.assertIn(ev_ids['arc_sparring'], active_ids2)
            finally:
                db.close()

    def test_library_audit_filters_invalid_ids_and_flags_mixed_witnesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'test.sqlite3', create=True)
            try:
                tree = TreeStore(db)
                camp = _make_campaign()
                self._seed_db(db, tree)
                audit_llm = {
                    'summary': 'Найдены пересечения и одна переросшая арка.',
                    'recommendations': [
                        {
                            'kind': 'absorb_into_chapter',
                            'priority': 'high',
                            'title': 'Влить спарринг в главу Львов',
                            'reason': 'Одна линия Синих Львов',
                            'target_arc_id': 'chap_lions',
                            'source_arc_ids': ['arc_sparring', 'nonexistent_id'],
                            'as_chapter': True,
                            'epistemic_warning': '',
                        },
                        {
                            'kind': 'tighten',
                            'priority': 'medium',
                            'title': 'Поджать переросшую арку спарринга',
                            'reason': 'Слишком длинная для окна Писателя',
                            'target_arc_id': 'arc_sparring',
                            'source_arc_ids': [],
                            'as_chapter': False,
                            'epistemic_warning': '',
                        },
                        {
                            'kind': 'merge_arcs',
                            'priority': 'low',
                            'title': 'Плохая рекомендация без валидных ID',
                            'reason': 'Должна отсеяться',
                            'target_arc_id': 'ghost_arc',
                            'source_arc_ids': ['arc_private'],
                            'as_chapter': False,
                        },
                    ],
                }
                pipe = _DummyPipeline(db, tree, camp, [audit_llm])
                studio = ArcStudio(pipe)
                res = studio.run_library_audit(hint='проверь Львов')
                self.assertEqual(res['stats']['total'], 3)
                self.assertEqual(res['stats']['oversized'], 1)
                self.assertEqual(len(res['recommendations']), 2)
                r0 = res['recommendations'][0]
                self.assertEqual(r0['source_arc_ids'], ['arc_sparring'])
                # dimitri knows chap_lions but NOT arc_sparring -> mixed_witnesses auto-warning!
                self.assertTrue(r0['mixed_witnesses'])
                self.assertTrue(bool(r0['epistemic_warning']))

                latest = studio.latest_library_audit()
                self.assertIsNotNone(latest)
                self.assertEqual(latest['job_id'], res['job_id'])
                self.assertEqual(len(latest['recommendations']), 2)
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
