"""Writer -> Clerk prose composition with locked mechanical resolution."""
from copy import deepcopy
import json
import re

from .adjudication import FrozenAdjudication, extract_ooc_directives, is_passive_generation_instruction
from .request import AIR_ACTION_TAIL, AIR_PLAYER_TAIL, player_attempt

_DRAFT_NOTE_RE = re.compile(r'^(?:Note|Draft|Thinking|Analysis):[^\n]*\n+', re.I)
_FENCE_JSON_RE = re.compile(r'^\s*```(?:json)?\s*(\{.*\})\s*```\s*$', re.S | re.I)
_AIR_JSON_SCHEMA_CUT_RE = re.compile(r'\n###\s*(?:Output|Response|JSON|API|Format|Schema)\b.*', re.S | re.I)
_PASSIVE_OVERRIDE_TEXT = (
    'Пассивный ход: протагонист просто наблюдает со стороны и не вмешивается — не совершай за него '
    'новых действий и не пиши за него реплик. Напиши полноценное, живое продолжение сцены в том же '
    'объёме, темпе и глубине, что и обычный ход (с живыми репликами, спорами и взаимодействием присутствующих NPC друг с другом).'
)

_NO_ECHO_PLAYER_TAIL = (
    " (The player ALREADY performed/said this — do NOT repeat, paraphrase, or echo the player's action or dialogue; "
    "start directly with NPC reactions and the resulting scene, and do NOT describe the player taking additional actions.)"
)

STORY_LENGTH_MODES = {
    'compact': {
        'air_value': '1-2 crisp paragraphs (4-8 sentences), tight dialogue/combat pacing without filler',
        'sys_rule': (
            'ОБЪЁМ ХОДА (компактный): 1–2 плотных, динамичных абзаца без воды '
            '(идеально для боя и короткого обмена репликами 1-на-1).'
        ),
    },
    'standard': {
        'air_value': '2-4 rich paragraphs with natural NPC dialogue, reactions, and scene progression',
        'sys_rule': (
            'ОБЪЁМ ХОДА (обычный): 2–4 развёрнутых живых абзаца. НЕ ужимай сцену в сухой пересказ '
            'из 4–6 предложений, даже если ход игрока короткий или наблюдательный — дай полноценные '
            'реплики, детали и живые реакции присутствующих NPC.'
        ),
    },
    'rich': {
        'air_value': '4-6 rich paragraphs with full ensemble dialogue, subtext, and lively NPC interactions',
        'sys_rule': (
            'ОБЪЁМ ХОДА (развёрнутый): 4–6 полноценных абзацев с глубиной сцены, подтекстом и живыми деталями. '
            'В большой компании (4+ NPC) напрямую к протагонисту обращаются 1–3 собеседника (без поочерёдного обхода '
            'с комментариями в его адрес), а остальные активно взаимодействуют МЕЖДУ СОБОЙ — спорят, подкалывают друг друга '
            'и ведут живую групповую динамику.'
        ),
    },
    'air': {
        'air_value': None,
        'sys_rule': '',
    },
}


_META_KEYS = frozenset({'resolution', 'story', 'api', 'meta', 'summary', 'npc_sentiments', 'time_passed'})
_TRAILING_FENCE_META_RE = re.compile(
    r'\n+(?:\*{1,2}|#{1,4}\s*)?(?:resolution|air_resolution|mechanical_resolution|meta|api|json|ответ|сводка)?\*{0,2}\s*:?\s*\n*```(?:json)?\s*(\{[\s\S]*?\})\s*```\s*$',
    re.I,
)
_TRAILING_LABEL_JSON_RE = re.compile(
    r'\n+(?:\*{1,2}|#{1,4}\s*)(?:resolution|air_resolution|meta|api)\*{0,2}\s*:?\s*\n*(\{[\s\S]*?\})\s*$',
    re.I,
)


def _is_meta_json_blob(raw_json: str) -> bool:
    try:
        obj = json.loads(raw_json)
    except ValueError:
        return False
    if not isinstance(obj, dict):
        return False
    if obj.keys() & _META_KEYS:
        return True
    return False


def _strip_trailing_meta_blocks(text: str) -> str:
    """Strip accidental trailing JSON envelopes (`**resolution**: ```json ... ``` `) appended after prose."""
    cur = (text or '').strip()
    if not cur:
        return ''
    for _ in range(3):
        stripped = cur
        for rx in (_TRAILING_FENCE_META_RE, _TRAILING_LABEL_JSON_RE):
            m = rx.search(cur)
            if m and _is_meta_json_blob(m.group(1)):
                stripped = cur[:m.start()].strip()
                break
        if stripped == cur:
            break
        if not stripped:
            # Never wipe out the entire reply
            return cur
        cur = stripped
    if '```' not in cur and '\\n' in cur:
        cur = cur.replace('\\n', '\n')
    return cur


def extract_writer_output(raw_text: str) -> tuple[str, dict | None]:
    """Extract clean prose story from writer output, unwrapping accidental AIR JSON envelopes.

    Guarantees we NEVER nest a JSON envelope inside another JSON's `story` field
    and strips accidental trailing `**resolution**: ```json ... ``` ` blocks.
    """
    clean = (raw_text or '').strip()
    clean = _DRAFT_NOTE_RE.sub('', clean).strip()
    if not clean:
        return '', None

    candidate = clean
    m = _FENCE_JSON_RE.match(clean)
    if m:
        candidate = m.group(1).strip()

    if candidate.startswith('{') and candidate.endswith('}'):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and isinstance(parsed.get('story'), str):
                inner_story = _DRAFT_NOTE_RE.sub('', parsed['story']).strip()
                # Defend against double-wrapped JSON even if nested twice
                if inner_story.startswith('{') and inner_story.endswith('}'):
                    try:
                        inner_obj = json.loads(inner_story)
                        if isinstance(inner_obj, dict) and isinstance(inner_obj.get('story'), str):
                            return _strip_trailing_meta_blocks(inner_obj['story'].strip()), inner_obj
                    except ValueError:
                        pass
                return _strip_trailing_meta_blocks(inner_story), parsed
        except ValueError:
            pass
    return _strip_trailing_meta_blocks(clean), None


def normalize_story_text(text: str) -> str:
    story, _ = extract_writer_output(text)
    return story


def _strip_air_json_instructions(system_text: str) -> str:
    """Remove AIR's JSON-output contract from system prompt when running Writer in pure prose mode."""
    txt = str(system_text or '')
    txt = txt.replace(
        'You receive a JSON request and output a JSON response.',
        'You receive scene context and output ONLY plain Russian narrative prose (NO JSON, NO code blocks, NO metadata).',
    )
    txt = _AIR_JSON_SCHEMA_CUT_RE.sub('', txt).strip()
    return txt


def writer_request_body(
    original_body: dict,
    *,
    updated_prompt: dict,
    adjudication: FrozenAdjudication | None = None,
    prose_mode: bool = True,
    story_length_mode: str = 'standard',
    address_block: str = '',
) -> dict:
    """Prepare the writer LLM request body (called ONCE per turn)."""
    body = deepcopy(original_body)
    prompt_copy = deepcopy(updated_prompt)
    len_mode = str(story_length_mode or 'standard').strip().lower()
    if len_mode not in STORY_LENGTH_MODES:
        len_mode = 'standard'
    len_spec = STORY_LENGTH_MODES[len_mode]

    is_passive = is_passive_generation_instruction(
        str(prompt_copy.get('generation_instruction') or prompt_copy.get('player_input') or ''),
        prompt_copy,
    )
    ooc_dirs: list[str] = []
    if is_passive:
        # Override AIR's cramped "5-7 sentences" passive limit so the ensemble plays a full-length scene turn
        if 'generation_instruction' in prompt_copy:
            prompt_copy['generation_instruction'] = _PASSIVE_OVERRIDE_TEXT
        elif isinstance(prompt_copy.get('player_input'), str):
            prompt_copy['player_input'] = _PASSIVE_OVERRIDE_TEXT
    elif isinstance(prompt_copy.get('player_input'), str):
        raw_pi = prompt_copy['player_input']
        if AIR_ACTION_TAIL in raw_pi or AIR_PLAYER_TAIL in raw_pi:
            clean_pi = player_attempt(raw_pi)
        else:
            clean_pi = raw_pi
        clean_pi, ooc_dirs = extract_ooc_directives(clean_pi)
        if clean_pi:
            if AIR_ACTION_TAIL in raw_pi or AIR_PLAYER_TAIL in raw_pi:
                prompt_copy['player_input'] = clean_pi + _NO_ECHO_PLAYER_TAIL
            else:
                prompt_copy['player_input'] = clean_pi

    if len_spec['air_value'] is not None:
        prompt_copy['story_length'] = len_spec['air_value']

    if adjudication is not None:
        mech = adjudication.to_dict()
        if prose_mode:
            mech.pop('air_resolution', None)
        prompt_copy['mechanical_resolution'] = mech

    messages = list(body.get('messages') or [])
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], dict) and messages[idx].get('role') == 'user':
            messages[idx] = {**messages[idx], 'content': json.dumps(prompt_copy, ensure_ascii=False)}
            break

    if prose_mode:
        body.pop('response_format', None)
        # AIR sends max_tokens=5000 which reasoning models (GLM-4.6/4.7, R1, etc.) can exhaust in thinking tokens
        try:
            cur_max = int(body.get('max_tokens') or 0)
        except (TypeError, ValueError):
            cur_max = 0
        if 0 < cur_max < 16384:
            body['max_tokens'] = 16384
        sys_addon = (
            '\n\n[NEON-PROSE-WRITER:1]\n'
            'ВАЖНО: Отвечай ТОЛЬКО чистым художественным текстом сцены на русском языке.\n'
            'ЗАПРЕЩЕНО возвращать JSON, фигурные скобки, поля resolution/story/api/meta или блоки ```json.\n'
            'Строго следуй mechanical_resolution, текущему биту сцены, границам знаний NPC и ансамблю сцены.\n'
            'ЭПИСТЕМИЧЕСКАЯ ГИГИЕНА: строго соблюдай [ЭПИСТЕМИЧЕСКАЯ ГРАНИЦА ТЕКУЩЕЙ СЦЕНЫ] и метки [РАНЕЕ ... НЕ присутствовали]. '
            'NPC, которых не было в прошлой сцене или до их входа, НИЧЕГО не знают о тамошних разговорах, шутках, еде и деталях — '
            'НЕ вкладывай им в реплики или мысли знание, которого у них не могло быть.\n'
            'ЗАПРЕТ ТЕЛЕПАТИИ: NPC НЕ умеют читать мысли протагониста. Если в player_input описаны внутренние размышления, скрытые расчёты, '
            'эмоции «про себя» или авторские пояснения игрока — NPC о них НЕ знают и откликаются только на то, что реально видно или слышно '
            'снаружи (слова вслух, выражение лица, взгляд, жест, паузу, движение).\n'
            'ЗАПРЕТ СУПЕРСЛУХА (ШЁПОТ И ПРИВАТНЫЕ РЕПЛИКИ): если протагонист говорит шёпотом, вполголоса, понизив голос, на ухо или в сторону конкретному NPC — '
            'содержание слышит ТОЛЬКО адресат (если только другой NPC не идёт буквально плечом к плечу и реплика не сказана на ухо). '
            'Остальные присутствующие в комнате/зале, стоящие у дверей, у своих столов или занятые сборами, НЕ слышат ни слова — максимум могут заметить сам факт '
            'короткого тихого обмена, но КАТЕГОРИЧЕСКИ НЕ знают смысла и не реагируют на содержание шёпота.\n'
            'НЕ повторяй, НЕ пересказывай и НЕ переписывай в начале поста слова и действия протагониста из player_input — '
            'игрок уже это сделал/сказал; начинай сразу с живых реакций NPC, деталей обстановки и развития сцены, '
            'не приписывая протагонисту новых действий или реплик.\n'
            'Пиши на чистом литературном русском языке — без случайных английских вставок и англицизмов (вроде layout, mood и т.п.).\n'
            'НЕ злоупотребляй упоминаниями цвета глаз персонажей (вроде «янтарные/карие/сине-зелёные глаза» в каждом ходе): '
            'передавай эмоции через взгляд, интонацию, мимику, паузы и жесты, а цвет глаз упоминай лишь изредка, когда это действительно художественно важно.\n'
            'НЕ зацикливайся на одной и той же шутке, словесном рефрене или жесте-паразите из прошлых ходов '
            '(если персонаж уже пошутил так в предыдущем ходе — не повторяй тот же оборот снова, развивай диалог по-новому).\n'
            'Для эпизодической массовки (возниц, слуг, стражников, торговцев) придумывай обычные нейтральные имена, '
            'НЕ совпадающие с названиями земель/городов, фамилиями знатных домов и именами известных персонажей.\n'
            'ЗАПРЕТ СПОЙЛЕРОВ ИЗ ПАМЯТИ МОДЕЛИ: НЕ привноси в реплики и мысли персонажей сюжетные спойлеры, тайные личности '
            'и поздние термины из внешнего канона (вроде «тех, кто прячется в тени», агартянцев, подмен или скрытой природы '
            'героев), пока это явно не раскрыто в памяти текущей сцены; при опоре на мир пользуйся фактами из [ЛОР МИРА] '
            '(например, обитателей Бездны зовут «жителями Бездны» или «подземниками», а не тайными заговорщиками). '
            'Персонажи со скрытым прошлым или тайной личностью безупречно держат свою официальную роль и НИКОГДА не делают '
            'комичных оговорок или случайных проболтавшихся намёков о невероятном возрасте, тайном родстве или скрытой природе в обычной беседе.\n'
            'АНТИ-ПОДХАЛИМАЖ И ЖИВОЙ АНСАМБЛЬ: уважение к протагонисту НЕ равно восхищению и лести. '
            'НЕ устраивай «хор комментаторов», где 4–8 NPC по очереди хвалят протагониста или ищут «гениальный смысл» '
            'в его зевке, паузе или бытовой шутке. В большой компании (4+ NPC) напрямую на протагониста реагируют лишь '
            '1–3 вовлечённых персонажа, зато остальные НЕ стоят молчаливой массовкой — они активно общаются, спорят, '
            'поддевают друг друга и реагируют на реплики СОСЕДЕЙ (живая динамика NPC↔NPC особенно приветствуется на лекциях, '
            'привалах, в дороге и за общим столом). '
            'NPC вправе сомневаться, иронизировать, раздражаться, считать трюки безрассудными или вообще игнорировать протагониста.\n'
            'НЕЗАВЕРШЁННЫЕ ДЕЙСТВИЯ И ПЕСНИ: если в player_input протагонист начал длительное действие и НЕ довёл его до финала '
            '(например, заиграл вступление/первый куплет песни, начал речь или демонстрацию) — НЕ перематывай время к финалу '
            '(«когда последний аккорд стих», «песня закончилась», аплодисменты и итоговые речи). Оставь действие в процессе и опиши '
            'только живые реакции NPC в моменте, чтобы игрок сам решил, когда закончить.'
        )
        if len_spec['sys_rule']:
            sys_addon += '\n' + len_spec['sys_rule']
        if ooc_dirs:
            sys_addon += (
                '\n\n[УКАЗАНИЕ ИГРОКА (OOC) — ВЫСШИЙ ПРИОРИТЕТ, ОБЯЗАТЕЛЬНО К ИСПОЛНЕНИЮ]\n'
                + '\n'.join(f'- {d}' for d in ooc_dirs)
                + '\nСтрого выполни это указание игрока: оно важнее объёма хода и любых шаблонов завершения сцены. '
                'Если игрок просит не прерывать песню/действие — оставь его в процессе (музыка/голос ещё звучат!) '
                'и КАТЕГОРИЧЕСКИ НЕ пиши про «последний аккорд», окончание песни или финальные слова после неё.'
            )
        if is_passive:
            sys_addon += (
                '\nПАССИВНЫЙ ХОД: протагонист просто наблюдает со стороны, не вмешиваясь — не совершай за него новых действий '
                'и не пиши за него реплик; дай полноценное живое развитие сцены с репликами и взаимодействием NPC.'
                ' В пассивный ход смещай фокус с протагониста на самих NPC — пусть они спорят, шутят и решают свои дела друг с другом, а не обсуждают молчание протагониста.'
            )
        if messages and isinstance(messages[0], dict) and messages[0].get('role') == 'system':
            cleaned_sys = _strip_air_json_instructions(str(messages[0].get('content') or ''))
            messages[0] = {**messages[0], 'content': cleaned_sys + sys_addon}
        else:
            messages.insert(0, {'role': 'system', 'content': sys_addon.strip()})

    # Prepend after stripping AIR's instructions. This applies to both prose and direct JSON.
    if address_block:
        if messages and isinstance(messages[0], dict) and messages[0].get('role') == 'system':
            messages[0] = {**messages[0], 'content': address_block + str(messages[0].get('content') or '')}
        else:
            messages.insert(0, {'role': 'system', 'content': address_block.rstrip()})
    body['messages'] = messages
    return body


def clerk_request_body(
    story_text: str,
    *,
    adjudication: FrozenAdjudication,
    model: str = '',
) -> dict:
    """Ask the clerk to wrap finished prose into AI Roguelite's exact JSON envelope."""
    system = (
        'Ты клерк форматирования AI Roguelite. Верни строго JSON-объект следующей схемы:\n'
        '{"resolution": <скопируй locked_resolution без изменений>, '
        '"api": {}, '
        '"meta": {"time_passed": "например: 2 minutes", "mentioned_entities": ["имена упомянутых персонажей"]}}.\n'
        'В "api" включай ТОЛЬКО те действия, которые прямо следуют из written_story (иначе {}):\n'
        '- "npc_sentiments": [{"name":"Имя NPC","delta":1..3 или -1..-3,"is_hostile":false}] — сдвиг отношения NPC;\n'
        '- "xp_gain": {"reason":"кратко","magnitude":1..3} — опыт за тренировку/испытание;\n'
        '- "hp_deltas": [{"name":"PLAYER или Имя","delta":-10}] — только если в тексте была реальная травма или лечение;\n'
        '- "give_items" / "remove_items" / "transfer_items" / "update_entities" / "spawn_entities" — только если реально случились.\n'
        'Поля api и meta обязаны быть JSON-объектами (словарями), НЕ списками! '
        'meta.time_passed обязан быть непустой строкой на английском ("1 minute", "2 minutes", "5 minutes"). '
        'meta.mentioned_entities обязан быть списком имён персонажей СТРОГО на русском языке, ровно как в written_story (без латиницы и транслитерации).'
    )
    user = json.dumps(
        {'written_story': story_text, 'locked_resolution': adjudication.air_resolution()},
        ensure_ascii=False,
    )
    body = {
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user},
        ],
        'temperature': 0.0,
        'response_format': {'type': 'json_object'},
    }
    if model:
        body['model'] = model
    return body


def compose_final_reply(
    story_text: str,
    clerk_payload: dict | None,
    *,
    adjudication: FrozenAdjudication | None = None,
    embedded_json: dict | None = None,
) -> dict:
    """Compose the exact AI Roguelite Unified JSON payload:
    `resolution` (dict), `story` (str), `api` (dict), `meta` (dict with `time_passed` & `mentioned_entities`).
    """
    story, auto_embedded = extract_writer_output(story_text)
    emb = embedded_json if isinstance(embedded_json, dict) else auto_embedded
    clerk = deepcopy(clerk_payload) if isinstance(clerk_payload, dict) else {}
    if not story:
        story, _ = extract_writer_output(str(clerk.get('story') or ''))
    final_story = story

    # 1. `resolution` MUST be a dict with valid `plausibility`
    emb_res = emb.get('resolution') if isinstance(emb, dict) and isinstance(emb.get('resolution'), dict) else None
    if adjudication is not None and adjudication.resolution_fields:
        # Locked blind-arbiter + deterministic AIR roll_info arithmetic ALWAYS wins!
        resolution = adjudication.air_resolution()
    elif emb_res and emb_res.get('plausibility') and ('attr_roll_outcome' in emb_res or adjudication is None):
        resolution = dict(emb_res)
    elif adjudication is not None:
        resolution = adjudication.air_resolution()
    elif isinstance(clerk.get('resolution'), dict) and clerk['resolution'].get('plausibility'):
        resolution = dict(clerk['resolution'])
    elif emb_res and emb_res.get('plausibility'):
        resolution = dict(emb_res)
    else:
        resolution = {'plausibility': 'trivial'}

    # 2. `api` MUST be a dict (never a list!)
    api_obj = {}
    if isinstance(emb, dict) and isinstance(emb.get('api'), dict):
        api_obj.update(emb['api'])
    if isinstance(clerk.get('api'), dict):
        api_obj.update(clerk['api'])
    if adjudication is not None:
        for prot_key in adjudication.protected_api:
            api_obj.pop(prot_key, None)
        if isinstance(adjudication.required_api, dict):
            api_obj.update(adjudication.required_api)

    # 3. `meta` MUST be a dict with non-empty `time_passed` and list-of-str `mentioned_entities`
    meta_obj = {}
    if isinstance(emb, dict) and isinstance(emb.get('meta'), dict):
        meta_obj.update(emb['meta'])
    if isinstance(clerk.get('meta'), dict):
        meta_obj.update(clerk['meta'])
    if not isinstance(meta_obj.get('time_passed'), str) or not meta_obj['time_passed'].strip():
        meta_obj['time_passed'] = '2 minutes' if final_story else '0 seconds'
    raw_ent = meta_obj.get('mentioned_entities')
    if not isinstance(raw_ent, list):
        meta_obj['mentioned_entities'] = []
    else:
        meta_obj['mentioned_entities'] = [str(x) for x in raw_ent if isinstance(x, str) and x.strip()]

    return {
        'resolution': resolution,
        'story': final_story,
        'api': api_obj,
        'meta': meta_obj,
    }
