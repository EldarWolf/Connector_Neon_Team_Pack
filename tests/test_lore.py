"""World lore boundary tests, covering the real writer payload and operator workflows."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from connector_neon.assemble import PromptV2
from connector_neon.assemble.semantic import SemanticIndex
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket, resolve_present_actors
from connector_neon.memory import active_commit, empty_memory_state, write_commit
from connector_neon.migrate.seed_lore import seed_lore
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.world.lore import GM_ONLY, HEADER, add_articles, get_lore, save_lore, select_lore


def article(title='Дом Глостер', **kw):
    return {'title': title, 'public_text': 'Виден издалека.', **kw}


class LoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'campaign.json').write_text(json.dumps({
            'id': 'trial', 'protagonist': {'id': 'hero'}, 'factions': {'council': 'Совет'},
        }), encoding='utf-8')
        self.camp = load_campaign(self.root)
        self.cards = {'lia': {'name': 'Лия', 'group': 'council'}, 'ora': {'name': 'Ора'}}
        self.state = empty_memory_state('hero')

    def add(self, *rows):
        return add_articles(self.state, list(rows), source='manual')

    def pick(self, msg='', present=(), **kw):
        args = dict(state=self.state, cards=self.cards, campaign=self.camp, player_action=msg,
                    present_actors=list(present), history=[], place_key='', scene_tags=[])
        return select_lore(**{**args, **kw})

    def test_legacy_snapshot_disabled_and_empty(self):
        del self.state['world_state']['lore']
        self.assertEqual(self.pick('Дом Глостер').text, '')
        self.assertNotIn('lore', self.state['world_state'])
        self.add(article(always_on=True, enabled=False))
        self.assertEqual(self.pick('Глостер').selected, [])
        self.add(article('Башня', always_on=True))
        self.state['world_state']['lore']['settings']['enabled'] = False
        self.assertFalse(self.pick().text)

    def test_inflected_phrases_history_and_bindings(self):
        self.add(article(aliases=['Глостер', 'Золотые Волки'], locations=['зал совета'], actors=['ora']))
        self.assertFalse(self.pick('Возвращаюсь в дом.').text)
        self.assertEqual(self.pick('О Золотых Волках').selected[0]['score'], 1.0)
        self.assertFalse(self.pick('Золотые монеты').text)
        self.assertEqual(self.pick('Спрашиваю о доме Глостера').selected[0]['score'], 1.0)
        old = [{'story': 'Глостер'}, {}, {}]
        self.assertFalse(self.pick(history=old).text)
        self.assertFalse(self.pick(history=[{'story': 'Глостер' + ' ' * 810}]).text)
        hit = self.pick(history=old[:2]).selected[0]
        self.assertEqual((hit['score'], hit['triggers']), (0.65, ['history']))
        hit = self.pick(present=['ora'], place_key='Ратуша -> Зал Совета').selected[0]
        self.assertEqual(hit['score'], 0.35)
        self.assertEqual(hit['triggers'], ['location', 'actor'])
        # Actor presence alone must NOT spam lore during casual unrelated chat
        self.assertEqual(self.pick('Пьём чай и болтаем о погоде', present=['ora']).selected, [])
        # Actor boosts a keyword or soft-semantic match
        boosted = self.pick('Спрашиваю о доме Глостера', present=['ora']).selected[0]
        self.assertEqual(boosted['triggers'], ['keyword', 'actor'])
        self.assertEqual(boosted['score'], 1.25)
        # Location matching normalizes ё -> е
        self.add(article('Тёмный погреб', locations=['тёмный зал']))
        self.assertTrue(self.pick(place_key='Подвал -> Темный зал').selected)

    def test_access_is_presence_and_explicit_membership_only(self):
        self.add(article(always_on=True, secret_text='КОМНАТА', secret_known_by=['ora', 'hero'],
                         secret_factions=['council'], actors=['visitor']))
        outside = self.pick('Ора и Лия', ['visitor', 'hero'])
        self.assertNotIn('КОМНАТА', outside.text)
        self.assertEqual(outside.selected[0]['known_by'], [])
        inside = self.pick(present=['lia', 'visitor', 'ora'])
        self.assertIn('КОМНАТА', inside.text)
        self.assertIn('Лия (lia), Ора (ora)', inside.text)
        self.assertNotIn('visitor', inside.text)
        self.assertNotIn('КОМНАТА', inside.public_text)
        self.assertEqual(inside.selected[0]['known_by'], ['lia', 'ora'])
        self.cards['lia']['group'] = 'elsewhere'
        self.assertNotIn('КОМНАТА', self.pick(present=['lia']).text)

    def test_gm_only_never_grants_npc_knowledge(self):
        self.add(article(always_on=True, secret_text='ЗЕРКАЛО', secret_mode='gm_only', secret_known_by=['lia']))
        out = self.pick(present=['lia'])
        self.assertIn(GM_ONLY, out.text)
        self.assertIn('ЗЕРКАЛО', out.text)
        self.assertEqual(out.selected[0]['known_by'], [])
        self.assertNotIn('ЗЕРКАЛО', json.dumps(out.selected, ensure_ascii=False))

    def test_semantics_public_only_threshold_and_selector_fallback(self):
        ids = self.add(*[article('Том ' + str(i), secret_text='Скрыто', aliases=['Архив']) for i in range(15)])
        cfg = self.state['world_state']['lore']['settings']
        semantic = Mock()
        semantic.score_texts.return_value = {ids[0]: 0.34, ids[1]: 0.33}
        selector = Mock()
        hit = self.pick('Бумаги', semantic=semantic, selector=selector).selected
        self.assertEqual([h['id'] for h in hit], ids[:1])
        self.assertNotIn('Скрыто', str(semantic.score_texts.call_args))
        self.assertEqual(hit[0]['triggers'], ['MiniLM'])
        self.pick('Архив', selector=selector)
        selector.assert_not_called()
        cfg['use_llm_selector'] = True
        self.pick('Бумаги', semantic=semantic, selector=selector)
        selector.assert_not_called()
        selector.side_effect = lambda q, pool, limit: [pool[-1]['id']]
        result = self.pick('Архив', selector=selector)
        self.assertEqual(len(selector.call_args.args[1]), 12)
        self.assertNotIn('Скрыто', str(selector.call_args))
        self.assertEqual(len(result.selected), 1)
        self.assertIn('selector', result.selected[0]['triggers'])
        selector.side_effect = lambda *_: ['invalid']
        result = self.pick('Архив', selector=selector)
        self.assertEqual(result.selector, 'fallback')
        self.assertEqual(len(result.selected), 4)
        selector.side_effect = TimeoutError()
        self.assertEqual(self.pick('Архив', selector=selector).selector, 'fallback')

    def test_semantic_vectors_cached_locally(self):
        sem = SemanticIndex(self.root / 'cache.db')
        model = Mock()
        model.embed.return_value = [[1, 0], [0, 1], [1, 0], [0, 1]]
        sem._load_embedder = lambda: model
        for _ in range(2):
            scores = sem.score_texts('действие', {'a': 'описание', 'b': 'другое'}, context='место')
            self.assertEqual(scores, {'a': 1.0, 'b': 0.65})
        model.embed.assert_called_once()

    def test_pins_budget_and_whole_secret(self):
        self.add(article('Ключ', always_on=True, secret_text='x'*300, secret_mode='gm_only'),
                 article('Порт', always_on=True), article('Берег'))
        lore = get_lore(self.state)
        lore['settings'].update(max_entries=2, max_chars=120, use_llm_selector=True)
        save_lore(self.state, lore)
        result = self.pick('Берег', selector=Mock())
        self.assertLessEqual(len(result.text), 120)
        self.assertIn('Порт', result.text)
        self.assertIn('Ключ', result.text)
        self.assertNotIn('Берег', result.text)
        self.assertNotIn(GM_ONLY, result.text)
        self.assertTrue(any(h['secret_budget_skipped'] for h in result.selected))
        lore['settings']['max_entries'] = 1
        with self.assertRaises(ValueError):
            save_lore(self.state, lore)

    def test_global_budget_removes_trace_together_with_section(self):
        self.add(article(always_on=True, public_text='ю'*2800))
        out = PromptV2(self.camp, max_chars=1200).build(
            state=self.state, cards={}, events=[], packet=ScenePacket('s', 'hall', [], [], 'hall'),
            player_action='...', history=[],
        )
        self.assertIn('lore', out.trace['trimmed_sections'])
        self.assertNotIn(HEADER, out.turn_block)
        self.assertNotIn(HEADER, out.arbiter_block)
        self.assertFalse(out.trace['lore_selected'])

    def test_seed_boundaries_in_actual_pack(self):
        root = Path(__file__).resolve().parents[1] / 'campaign' / 'fodlan-oc-slice-01'
        camp = load_campaign(root)
        pack = json.loads((root / 'lore.json').read_text(encoding='utf-8'))
        ids = add_articles(self.state, pack['items'], source='seed')
        self.assertEqual(len(set(ids)), 18)
        for npc, included in [('constance', False), ('eiri', True)]:
            hit = self.pick('Вспомним о Нувеле', [npc], campaign=camp)
            self.assertEqual(hit.selected[0]['secret_included'], included)
        result = self.pick('Бездна', ['hapi', 'lorenz'], campaign=camp)
        self.assertEqual(result.selected[0]['known_by'], ['hapi'])
        aelfric_hit = self.pick('Бездна', ['aelfric', 'lorenz'], campaign=camp)
        self.assertEqual(aelfric_hit.selected[0]['known_by'], ['aelfric'])
        crests_hit = self.pick('Знаки Героев', ['lorenz'], campaign=camp)
        self.assertEqual(crests_hit.selected[0]['secret_mode'], 'gm_only')
        self.assertNotIn('Эйри', self.pick('Дом Нувель', ['constance'], campaign=camp).text)

    def pipeline(self, fake=None):
        self.db = open_store(self.root / 'neon.sqlite3', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.pipe = TurnPipeline(self.db, self.camp, PresetStore(self.root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)

    def post(self, op, **body):
        return self.api.handle_post('/panel/api/lore/' + op, body)

    def data(self):
        return json.loads(self.api.handle_get('/panel/api/lore', '')[2])

    def test_api_edit_preview_conflicts_and_delete(self):
        self.pipeline()
        first = self.data()
        self.assertEqual(self.post('save', item=article(secret_mode='leak'))[0], 400)
        self.assertEqual(self.post('settings', settings={'enabled': 'false'})[0], 400)
        self.assertEqual(first, self.data())
        status, saved = self.post('save', item=article(aliases=['маяк'], secret_text='Тайна', secret_known_by=['lia']))
        key = saved['ids'][0]
        self.assertEqual(status, 200)
        self.assertEqual(self.post('delete', id=key, expected_commit=first['commit_id'])[0], 409)
        status, preview = self.post('preview', player_action='Ищу маяк', present_actors=['lia'])
        self.assertEqual(status, 200)
        self.assertIn('Тайна', preview['text'])
        self.assertEqual(active_commit(self.db), saved['commit_id'])
        self.post('save', item={'id': key, 'enabled': False})
        self.assertEqual(self.data()['items'][key]['secret_text'], 'Тайна')
        self.assertEqual(self.post('preview', player_action='Ищу маяк')[1]['text'], '')
        self.assertEqual(self.post('delete', id=key)[0], 200)
        self.assertEqual(self.data()['items'], {})
        self.assertIn(key, get_lore(self.pipe.view.state(saved['commit_id']))['items'])

    def test_ai_articles_require_explicit_save_and_cannot_overwrite(self):
        calls = []

        def fake(role, route, body):
            calls.append(role)
            return response({'items': [article('Первый', id='existing', always_on=True),
                                       article('Второй'), {}, 'bad']})

        self.pipeline(fake)
        head = active_commit(self.db)
        drafts = self.post('draft', mode='import', text='# Маяки')[1]['drafts']
        self.assertEqual(len(drafts), 2)
        self.assertFalse(drafts[0]['always_on'])
        topic = self.post('draft', mode='topic', text='Наследование')[1]['drafts']
        self.assertEqual(len(topic), 1)
        self.assertEqual(calls, ['review', 'review'])
        self.assertEqual(active_commit(self.db), head)
        self.assertFalse(self.data()['items'])
        self.assertEqual(self.post('accept', source='import', articles=[drafts[1]])[0], 200)
        self.assertEqual(self.post('accept', source='import', articles=drafts)[0], 400)
        items = list(self.data()['items'].values())
        self.assertEqual([(i['title'], i['source']) for i in items], [('Второй', 'import')])

    def test_review_optional_approval_provenance_and_single_commit(self):
        def fake(role, route, body):
            if 'lore_candidates' in body['messages'][0]['content']:
                return response({'lore_candidates': [article('Устав', evidence='Устав огласили.'),
                                                      article('Прочее'), {}]})
            return response({'episodes': [{'text': 'Устав огласили.', 'known_by': ['lia']}]})

        self.pipeline(fake)
        for i, selected in enumerate((None, {}, {'lore_candidates': []}, {'lore_candidates': [0]})):
            head = active_commit(self.db)
            draft = self.review.run_review(source_snapshot={
                'commit_id': head, 'protagonist': {'id': 'hero', 'name': 'Герой'},
                'turns': [{'call_id': f'c{i}', 'seq': i+1, 'story': 'Устав огласили.', 'place_key': 'Зал'}],
                'active_hooks': [],
            })
            self.assertEqual(len(draft['step2']['lore_candidates']), 2)
            self.assertEqual(active_commit(self.db), head)
            cid = self.review.accept_job(draft['job_id'], selected=selected)
            self.assertEqual(cid, head + 1)
            items = list(self.data()['items'].values())
            if i < 3:
                self.assertEqual(items, [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['source_calls'], ['c3'])
        self.assertEqual(items[0]['source'], 'review')
        self.assertEqual(items[0]['evidence'], 'Устав огласили.')

    def test_pipeline_secrets_only_in_writer_and_explicit_empty_roster(self):
        requests = []

        def fake(role, route, body):
            requests.append((role, json.dumps(body, ensure_ascii=False)))
            if role == 'selector':
                candidates = json.loads(body['messages'][1]['content'])['articles']
                return response({'picked_ids': [candidates[0]['id']]})
            return response('Уже вечер.' if role == 'writer' else {})

        self.pipeline(fake)
        self.assertEqual(resolve_present_actors(None, {'scene': {'present': ['lia']}}, self.camp, {}), ['lia'])
        def init(state):
            state['scene']['present'] = ['lia']
            state['characters']['sheets'] = self.cards
            add_articles(state, [article('Порт', always_on=True, secret_text='СЛОЙ_1', secret_known_by=['lia']),
                                 article('Ключ', always_on=True, secret_text='СЛОЙ_2', secret_mode='gm_only'),
                                 article('Башня', aliases=['Архив']), article('Пирс', aliases=['Архив'])],
                         source='manual')
            state['world_state']['lore']['settings'].update(max_entries=3, use_llm_selector=True)

        write_commit(self.db, self.pipe.tree, init)
        for names in ('Лия', 'none'):
            requests.clear()
            self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
                'scenario_context': f'[Current location: Hall]\n[Characters in this location: {names}]\nCurrent datetime: 1180-05-01 10:00',
                'conversation_history': [], 'player_input': 'Архив',
            })}]})
            self.assertEqual([r for r, _ in requests], ['selector', 'arbiter', 'writer', 'clerk'])
            for role, payload in requests:
                self.assertEqual('СЛОЙ_1' in payload, role == 'writer' and names == 'Лия')
                self.assertEqual('СЛОЙ_2' in payload, role == 'writer')
            trace = self.api._get_traces(limit=1)['traces'][0]['trace']
            self.assertEqual(trace['lore_selector'], 'used')
            self.assertEqual(len(trace['lore_selected']), 3)
            self.assertIn(GM_ONLY, trace['sent_to_writer']['turn_block'])
            self.assertEqual('СЛОЙ_1' in trace['sent_to_writer']['turn_block'], names == 'Лия')

    def test_seed_backup_reopen_no_overwrite(self):
        self.pipeline()
        path = self.root / 'neon.sqlite3'
        (self.root / 'lore.json').write_text(json.dumps({
            'campaign_id': 'trial', 'protagonist_id': 'hero', 'items': [article(id='trial_seed')],
        }), encoding='utf-8')
        original = self.pipe.view.state(1)
        result = seed_lore(path, self.root, expected=1)
        with sqlite3.connect(result['backup']) as copy:
            self.assertEqual(active_commit(copy), 1)
        copy.close()
        self.assertEqual(active_commit(self.db), 2)
        after = self.pipe.view.state(2)
        self.assertEqual(after['world_state'].pop('lore')['items']['trial_seed']['source'], 'seed')
        original['world_state'].pop('lore')
        self.assertEqual(after, original)
        with self.assertRaises(ValueError):
            seed_lore(path, self.root, expected=2)
        self.assertEqual(active_commit(self.db), 2)

    def test_clean_drafts_strips_meta_stubs_and_broad_locations(self):
        from connector_neon.review.lore_assistant import clean_drafts

        drafts = clean_drafts([
            article(
                'Хинора',
                locations=['Фодлан', 'Гаррег Мах', 'Монастырь', 'Академия', 'Хинора'],
                secret_text='Подтверждённых тайных сведений о Хиноре в материалах кампании нет.',
                secret_mode='gm_only',
                secret_known_by=['lia'],
            ),
            article(
                'Морфис',
                locations=['Морфис'],
                secret_text='Дополнительных тайных сведений в предоставленном материале нет.',
                secret_mode='gm_only',
            ),
            article(
                'Орден Тени',
                locations=['Энбарр'],
                secret_text='Реальная тайна ордена.',
                secret_mode='known_only',
                secret_known_by=['lia', 'ghost'],
            ),
        ], source='ai_draft', actor_ids={'lia'}, factions=set())
        self.assertEqual(drafts[0]['locations'], ['Хинора'])
        self.assertEqual(drafts[0]['secret_text'], '')
        self.assertEqual(drafts[0]['secret_mode'], 'known_only')
        self.assertEqual(drafts[0]['secret_known_by'], [])
        self.assertEqual(drafts[1]['secret_text'], '')
        self.assertEqual(drafts[1]['secret_mode'], 'known_only')
        self.assertEqual(drafts[2]['secret_text'], 'Реальная тайна ордена.')
        self.assertEqual(drafts[2]['secret_known_by'], ['lia'])


def response(data):
    content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}
