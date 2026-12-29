"""Tests for linked inner voices (Sothis <-> Byleth, Arval <-> Shez)."""
from __future__ import annotations

import unittest
from pathlib import Path

from connector_neon.connector import TurnPipeline  # noqa: F401
from connector_neon.assemble.prompt_v2 import PromptV2
from connector_neon.campaign.schema import CalendarConfig, CampaignConfig, ProtagonistConfig
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import empty_memory_state
from connector_neon.world.inner_voices import (
    render_inner_voices_for_director,
    render_inner_voices_for_writer,
    select_inner_voices,
)


def _make_campaign() -> CampaignConfig:
    return CampaignConfig(
        id='test-inner-voices',
        title='Test Inner Voices',
        root=Path('.'),
        raw={},
        protagonist=ProtagonistConfig(id='aiden', name='Айден', aliases=('Айдена',)),
        calendar=CalendarConfig(leap_years=False, default_date='1180-06-02'),
        factions={'church': 'Церковь'},
    )


def _make_state_and_cards():
    state = empty_memory_state()
    state['characters']['sheets'] = {
        'byleth': {'name': 'Байлет'},
        'shez': {'name': 'Шез'},
        'sothis': {
            'name': 'Сотис',
            'inner_voice_host': 'byleth',
            'inner_voice_enabled': True,
            'inner_voice_persona': 'Надменная, царственная и ехидная.',
            'inner_voice_speech_style': '«Хмпф!», «Ну и наглый же смертный!»',
            'inner_voice_triggers': 'Разговоры о богах и дерзость Айдена.',
            'inner_voice_taboo': 'Не знает поздних спойлеров.',
            'summary': 'Ворчит, но тайком рада за Байлет.',
        },
        'arval': {
            'name': 'Арвал',
            'inner_voice_host': 'shez',
            'inner_voice_enabled': True,
            'inner_voice_persona': 'Прагматичный и ироничный напарник.',
            'inner_voice_speech_style': '«Слишком гладко, Шез.»',
            'inner_voice_triggers': 'Появление Байлет и тактика.',
            'inner_voice_taboo': 'Не упоминает Эпименида.',
            'summary': 'Насторожен к Пепельному Демону.',
        },
    }
    cards = {
        'byleth': {'name': 'Байлет'},
        'shez': {'name': 'Шез'},
        'eiri': {'name': 'Эйри'},
        'sothis': {'name': 'Сотис', 'profile': 'Базовая карточка'},
        'arval': {'name': 'Арвал', 'profile': 'Базовая карточка'},
    }
    return state, cards


class InnerVoicesTests(unittest.TestCase):
    def test_select_and_enabled_toggle(self):
        state, cards = _make_state_and_cards()
        self.assertEqual([v['voice_id'] for v in select_inner_voices(state, cards, ['byleth'])], ['sothis'])
        self.assertEqual([v['voice_id'] for v in select_inner_voices(state, cards, ['shez'])], ['arval'])
        self.assertEqual([v['voice_id'] for v in select_inner_voices(state, cards, ['shez', 'byleth'])], ['sothis', 'arval'])
        self.assertEqual(select_inner_voices(state, cards, ['eiri']), [])

        state['characters']['sheets']['sothis']['inner_voice_enabled'] = False
        self.assertEqual(select_inner_voices(state, cards, ['byleth']), [])

    def test_baselines_override_persona_and_speech_style(self):
        state, cards = _make_state_and_cards()
        state['characters']['baselines'] = {
            'sothis': {
                'enabled': True,
                'character': 'Обновлённый характер из панели.',
                'speech': 'Обновлённая манера речи из панели.',
                'background': '',
            }
        }
        voices = select_inner_voices(state, cards, ['byleth'])
        self.assertEqual(len(voices), 1)
        self.assertEqual(voices[0]['persona'], 'Обновлённый характер из панели.')
        self.assertEqual(voices[0]['speech_style'], 'Обновлённая манера речи из панели.')

    def test_render_writer_and_director_blocks(self):
        state, cards = _make_state_and_cards()
        names = {'byleth': 'Байлет', 'shez': 'Шез', 'aiden': 'Айден'}
        voices = select_inner_voices(state, cards, ['byleth', 'shez'])
        txt = render_inner_voices_for_writer(voices, names, protagonist_name='Айден')
        self.assertIn('[ВНУТРЕННИЕ ГОЛОСА — СЛЫШИТ ТОЛЬКО НОСИТЕЛЬ]', txt)
        self.assertIn('НЕ вставляй внутренний голос в каждый ход подряд', txt)
        self.assertIn('мягкой умилённой феечки', txt)
        self.assertIn('Сотис', txt)
        self.assertIn('Надменная, царственная и ехидная.', txt)
        self.assertIn('Арвал', txt)
        self.assertIn('Не упоминает Эпименида.', txt)

        dir_items = render_inner_voices_for_director(voices, names)
        self.assertEqual([x['voice_id'] for x in dir_items], ['sothis', 'arval'])
        self.assertEqual(dir_items[0]['host_name'], 'Байлет')

    def test_prompt_v2_routes_only_to_turn_block_never_arbiter_or_roster(self):
        state, cards = _make_state_and_cards()
        camp = _make_campaign()
        assembler = PromptV2(camp)

        pkt_with = ScenePacket(
            scene_id='sc_test',
            place_key='Жилые покои Айдена',
            present_actors=['byleth', 'eiri'],
            scene_tags=[],
            brief='',
        )
        res_with = assembler.build(
            state=state,
            cards=cards,
            events=[],
            packet=pkt_with,
            player_action='Рассказываю про Сейрос.',
            history=[],
            current_day='1180-06-02',
            current_clock='1180-06-02T21:00',
        )
        self.assertIn('[ВНУТРЕННИЕ ГОЛОСА — СЛЫШИТ ТОЛЬКО НОСИТЕЛЬ]', res_with.turn_block)
        self.assertIn('Сотис', res_with.turn_block)
        self.assertNotIn('Арвал', res_with.turn_block)
        self.assertNotIn('Сотис', res_with.stable_block)
        self.assertNotIn('Сотис', res_with.arbiter_block)
        self.assertEqual(res_with.trace['inner_voices'], [{'voice_id': 'sothis', 'name': 'Сотис', 'host_id': 'byleth'}])
        self.assertEqual(pkt_with.present_actors, ['byleth', 'eiri'])

        pkt_without = ScenePacket(
            scene_id='sc_test2',
            place_key='Жилые покои Айдена',
            present_actors=['eiri'],
            scene_tags=[],
            brief='',
        )
        res_without = assembler.build(
            state=state,
            cards=cards,
            events=[],
            packet=pkt_without,
            player_action='Пью чай.',
            history=[],
            current_day='1180-06-02',
            current_clock='1180-06-02T21:00',
        )
        self.assertNotIn('[ВНУТРЕННИЕ ГОЛОСА', res_without.turn_block)
        self.assertEqual(res_without.trace['inner_voices'], [])


if __name__ == '__main__':
    unittest.main()
