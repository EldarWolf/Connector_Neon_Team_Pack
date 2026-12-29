// Run with node --test tests/test_panel_actions.js. No browser packages required.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function panel(name, globals) {
  const script = fs.readFileSync(path.join(__dirname, '../connector_neon/panel', name+'.js'), 'utf8');
  vm.runInNewContext(script, globals);
  return globals;
}

test('NPC address controls preserve other sheet fields and save once against the loaded commit', async () => {
  const c={id:'lia',protagonist_address:{mode:'situational',names:['Айд','Кот']}};
  const field=value=>({defaultValue:value,value});
  const fields={chName:field('Лия'),chSum:field('Объединённое досье'),chRel:field('Отношение и заметка'),
    chGoal:field('Дело'),chAddressMode:field('formal'),chAddressNames:field('Господин капитан, Айден')};
  const posts=[],button={disabled:false,isConnected:true};
  let head,draws=0;
  const ui=panel('characters',{PROTAGONIST_NAME:'Айден',esc:s=>s.replaceAll('<','&lt;'), selectedCharId:'lia',
    cache:{chars:[c],charCommit:7}, document:{getElementById:id=>fields[id]},
    toast(){},setTopbarCommit:id=>{head=id;},render:async()=>{draws++;},
    apiPost:async(url,body)=>{posts.push([url,JSON.parse(JSON.stringify(body))]);return {commit_id:8};}});
  const html=ui.addressFields(c.protagonist_address);
  assert.match(html,/value="situational" selected/);
  assert.match(html,/Айд, Кот/);
  assert.equal(ui.addressFields(null),'');
  assert.doesNotMatch(ui.addressFields({mode:'formal',names:['<img>']}),/<img>/);
  await Promise.all([ui.saveCharSheet('lia',button),ui.saveCharSheet('lia',button)]);
  assert.deepEqual(posts,[['/panel/api/character/save',{id:'lia',expected_commit:7,
    protagonist_address:{mode:'formal',names:'Господин капитан, Айден'}}]]);
  assert.equal(head,8);
  assert.equal(draws,1);
  assert.equal(button.disabled,false);
  fields.chAddressMode.value='situational';
  fields.chAddressNames.value='Айд, Кот';
  fields.chGoal.value='Отдых';
  assert.deepEqual({...ui.characterChanges(c)},{current_goal:'Отдых'});
});

test('AIR comparison reads on click, leaves corrections alone and clears stale results on errors', async () => {
  const result = {};
  Object.defineProperty(result, 'textContent', {set(text){ this.innerHTML = text; }});
  const button = {closest:()=>({querySelector:()=>result})};
  const data = {player:'Айден', people:[], place:'Плац', neon_place:'Сад', neon_names:['Лия'], only_neon:['Лия'],
    same_place:false, saved_at:'2026-12-14T23:48:26Z', seq:123, turn_check:'match', arrived_after_story:true};
  let count=0;
  const ui = panel('air_snapshot', {esc:v=>String(v).replaceAll('<','&lt;'), apiPost:assert.fail,
    apiGet:async url=>{
      assert.equal(url,'/panel/api/live-scene/air-snapshot');
      if (++count === 2) throw Error('Запись файла');
      return data;
    }});
  assert.match(ui.airSnapshotTools(''),/Сверить с AIR/);
  assert.equal(count,0);
  await ui.checkAirSnapshot(button);
  assert.match(result.innerHTML,/Локации различаются/);
  assert.match(result.innerHTML,/№123 совпадает/);
  assert.match(result.innerHTML,/записал переход/);
  assert.match(result.innerHTML,/В сохранении NPC не указаны/);
  assert.doesNotMatch(result.innerHTML,/здесь один/);
  const moved = ui.airSnapshotHtml({...data,
    moves:{entered:['Лоренц','<Лия>'],left:['Анна']},
    people:[{name:'Лоренц',kind:'npc',in_neon:false},{name:'<Лия>',kind:'npc',in_neon:true}]});
  assert.match(moved,/Сохранение и журнал AIR/);
  assert.match(moved,/После сохранения добавлены · Лоренц/);
  assert.match(moved,/После сохранения выбыли · Анна/);
  assert.doesNotMatch(moved,/<Лия>|NPC не указаны/);
  await ui.checkAirSnapshot(button);
  assert.equal(result.innerHTML,'Запись файла');
  assert.equal(button.disabled,false);
  const stale = ui.airSnapshotHtml({...data,turn_check:'older',people:[{name:'<NPC>',kind:'npc',in_neon:null}]});
  assert.match(stale,/Сохранение старше/);
  assert.match(stale,/без точного совпадения/);
  assert.doesNotMatch(stale,/<NPC>/);
});

test('AIR apply is explicit, uses the displayed preview once and keeps unsaved scene fields', async () => {
  const check={}, result={}, details={open:true}, posted=[];
  const box={isConnected:true,querySelector:s=>s==='.air-check'?check:result};
  const button={dataset:{snapshot:'abc',commit:'17'},closest:s=>s==='.air-compare'?box:null};
  const controls={lsTheme:{id:'lsTheme',value:'Тема',defaultValue:'Тема',closest:()=>details},
                  lsReq:{id:'lsReq',value:'Черновик',defaultValue:''}};
  let head, renders=0;
  const ui=panel('air_snapshot', {esc:String,toast(){},setTopbarCommit:id=>{head=id;},
    document:{getElementById:id=>controls[id]},
    render:async()=>{renders++; details.open=false; controls.lsReq.value=''; controls.lsTheme.value='Свежая тема';},
    apiPost:async(url,body)=>{posted.push([url,{...body}]); return {commit_id:18,count:4};}});
  const data={player:'Айден',people:[],neon_names:['Лия'],manual:true,commit_id:17,snapshot_id:'abc'};
  const html=ui.airSnapshotHtml(data);
  assert.match(html,/Применить состав и локацию из AIR/);
  assert.match(html,/Список NPC станет пустым/);
  assert.match(html,/Ручные правки состава сбросятся/);
  assert.match(html,/data-commit="17"/);
  assert.doesNotMatch(html,/disabled/);
  assert.match(ui.airSnapshotHtml({...data,apply_blocked:'Сначала проверь слот'}),/disabled/);
  assert.equal(posted.length,0);
  await Promise.all([ui.applyAirSnapshot(button),ui.applyAirSnapshot(button)]);
  assert.deepEqual(posted,[['/panel/api/live-scene/air-snapshot/apply',{expected_commit:17,snapshot_id:'abc'}]]);
  assert.equal(head,18);
  assert.equal(renders,1);
  assert.equal(check.disabled,false);
  assert.equal(controls.lsReq.value,'Черновик');
  assert.equal(controls.lsTheme.value,'Свежая тема');
  assert.equal(details.open,true);
});

test('a stale AIR preview is cleared without a retry, modal close or roster change', async () => {
  const check={}, result={};
  const box={querySelector:s=>s==='.air-check'?check:result};
  const button={dataset:{snapshot:'old',commit:'17'},closest:()=>box};
  let attempts=0;
  const ui=panel('air_snapshot',{toast(){},render:assert.fail,closeModal:assert.fail,setTopbarCommit:assert.fail,
    apiPost:async()=>{attempts++; throw Error('Повтори сверку.');}});
  await ui.applyAirSnapshot(button);
  assert.equal(attempts,1);
  assert.equal(result.textContent,'Повтори сверку.');
  assert.equal(check.disabled,false);
});

test('memory xray distinguishes local scores, selector and per-role delivery without rewriting legacy traces', () => {
  const ui = panel('trace_xray', {esc:String});
  const h={id:7,semantic:.37,selector_boost:true,selector_bonus:1.5,topic_bonus:1.6,scene_bonus:.25};
  const x={selected:[h],selected_ids:[7,8],runner_up:[],cold_dropped:[]};
  const current=ui.traceXray({episode_xray:x,arbiter_called:true,arbiter_episode_ids:[7],
    selector:{mode:'live',candidate_ids:[7,8,9],picked_ids:[7],input_chars:40500,history_turns:2}});
  assert.match(current,/Кандидатов 3/);
  assert.match(current,/Арбитр · #7</);
  assert.match(current,/Писатель · #7, #8/);
  assert.match(current,/Подборщик \+1.5 после/);
  assert.doesNotMatch(current,/→ 1,5/);
  delete h.selector_bonus;
  assert.match(ui.traceXray({episode_xray:x}),/→ 1,5/);
  const failed=ui.traceXray({episode_xray:x,selector:{mode:'live',fallback:true,candidate_ids:[]}});
  assert.match(failed,/ошибка, использован локальный поиск/);
});

test('director displays skipped steps, run cost, zero cache reads and missing prices', () => {
  const ui = panel('live_scene', {esc:String});
  assert.equal(ui.directorRunInfo(null), '');
  const dm = {elapsed_seconds:19.28, llm_calls:2, prompt_tokens:29204, cached_tokens:0,
    total_usd:0.029686818, accepted_beats:3, skipped_beats:[{index:2,reason:'повтор'}]};
  const text = ui.directorRunInfo(dm);
  assert.match(text, /Вызовов LLM · 2/);
  assert.match(text, /Всего \$0\.02969/);
  assert.match(text, /из кэша 0/);
  assert.match(text, /Пропущены №2 \(повтор\)/);
  assert.match(ui.directorRunInfo({...dm,total_usd:null}), /Полная цена неизвестна/);
  assert.match(ui.directorRunInfo({...dm,total_usd:0}), /Всего \$0\.00000/);
});

test('editing a live criterion keeps identities, focus, pin and the original revision', async () => {
  const beat = {id:'dir_1', text:'Письмо', focus:['lia'], status:'now', pinned:true};
  const liveScene = {beats:[beat], revision:3, scene_id:'s', commit_id:14};
  const controls = {nbText:{}, nbComp:{}, nbPin:{}, nbSave:{}};
  let saved;
  const ui = panel('live_scene', {
    cache:{liveScene}, document:{getElementById:id=>controls[id]},
    openModal(){}, closeModal(){}, toast(){}, render(){},
    apiPost:async (url, body)=>{ saved = body; },
  });
  ui.addLiveBeat(0);
  assert.equal(controls.nbText.value, 'Письмо');
  controls.nbComp.value = 'Лия развернула письмо.';
  await controls.nbSave.onclick();
  assert.equal(saved.revision,3);
  assert.equal(saved.expected_commit,14);
  assert.equal(saved.beats.length,1);
  assert.deepEqual({...saved.beats[0]}, {...beat,completion:controls.nbComp.value});
  saved = null;
  ui.addLiveBeat(0);
  ui.cache.liveScene = {...liveScene, revision:4};
  await controls.nbSave.onclick();
  assert.equal(saved,null);
});

test('editing a graph title preserves structured beats and their criteria', async () => {
  const beats = [{id:'b1', text:'Знакомство', completion:'Лия представилась.', focus:['lia']}];
  let saved;
  const ui = panel('graph', {
    cache:{story:{nodes:{intro:{beats}}}}, document:{getElementById:id=>({value:id==='ndBeats'?'Знакомство':''})},
    cpVal:()=>[], closeModal(){}, toast(){}, render(){},
    apiPost:async (url, body)=>{saved = body;},
  });
  await ui.saveNodeForm('intro');
  assert.deepEqual(saved.beats,beats);
  const inserted = ui.editedNodeBeats(beats, 'Вход\nЗнакомство');
  assert.notEqual(inserted[0].id, beats[0].id);
  assert.deepEqual(inserted[1], beats[0]);
});

test('story trace distinguishes local activation, no beats and old director fallback', () => {
  const ui = panel('story_bridge', {esc: String});
  const base = {auto_activated_node: 'tea'};
  assert.match(ui.storyTrace({...base, auto_node_beats: 2}), /Без Режиссёра · Биты узла · 2/);
  assert.match(ui.storyTrace({...base, auto_node_beats: 0}), /Узел без битов/);
  assert.match(ui.storyTrace({...base, auto_director_fallback: true}), /Режиссёр недоступен/);
  assert.doesNotMatch(ui.storyTrace({...base, auto_director_fallback: false}), /Без Режиссёра/);
  assert.doesNotMatch(ui.storyTrace({active_node_id: 'tea'}), /Автозапуск/);
});

test('keepsake trace separates holder reminders from the ordinary prompt budget', () => {
  const ui = panel('keepsakes', {esc: String, charName: id => id});
  const html = ui.keepsakeTrace({
    keepsakes_selected: [{name:'Ключ', holder_id:'npc', reason:'holder_reminder'}],
    keepsakes_budget_skipped: ['a','b','c'], keepsakes_reminder_skipped: 2,
  });
  assert.match(html, /напоминание о личной вещи держателя/);
  assert.match(html, /Пропущено личных напоминаний · 2/);
  assert.match(html, /За лимитом · 1/);
  assert.match(ui.keepsakeTrace({keepsakes_budget_skipped: ['a']}), /За лимитом · 1/);
});

test('two rapid flags use a fresh head followed by the first saved commit', async () => {
  const seen = [], saved = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let refreshes = 0;
  const ui = panel('trace_xray', {
    cache: {overview: {active_commit: 8}},
    updateTopbar: async () => { refreshes++; return {active_commit: 11}; },
    apiPost: async (_, body) => {
      seen.push(body.expected_commit);
      if (seen.length === 1) await gate;
      return {commit_id: body.expected_commit + 1};
    },
    setTopbarCommit: id => saved.push(id),
    toast: assert.fail,
  });
  const a = {}, b = {};
  const first = ui.flagXray(a, 1, 'pinned');
  const second = ui.flagXray(b, 2, 'important');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(seen, [11]);
  release();
  await Promise.all([first, second]);
  assert.deepEqual(seen, [11, 12]);
  assert.deepEqual(saved, [12, 13]);
  assert.equal(refreshes, 1);
});

test('a concurrent edit is reported once, never blindly retried, and the queue recovers', async () => {
  const seen = [], errors = [];
  let head = 21;
  const ui = panel('trace_xray', {
    updateTopbar: async () => ({active_commit: head}),
    apiPost: async (_, body) => {
      seen.push(body.expected_commit);
      if (seen.length === 1) { head++; throw new Error('conflict'); }
      return {commit_id: ++head};
    },
    setTopbarCommit: () => {},
    toast: message => errors.push(message),
  });
  const a = {}, b = {};
  await Promise.all([ui.flagXray(a, 1, 'pinned'), ui.flagXray(b, 2, 'important')]);
  assert.deepEqual(seen, [21, 22]);
  assert.deepEqual(errors, ['conflict']);
  assert.equal(a.disabled, false);
  assert.equal(b.disabled, true);
});

test('chronicle skips empty pages, stops at the end and guards against repeated cursors', async () => {
  const pages = [{turns: [], before: 120}, {turns: [], before: 60}, {turns: [{seq: 55}], before: 10},
                 {turns: [], before: null}, {turns: [], before: 10}];
  let skipped = 0;
  const ui = panel('chronicle', {apiGet: async () => pages.shift()});
  const get = cursor => ui.nextChroniclePage(cursor, () => true, () => skipped++);
  const first = await get(null);
  assert.equal(first.turns[0].seq, 55);
  assert.equal(skipped, 2);
  assert.equal((await get(first.before)).before, null);
  await assert.rejects(get(10), /более ранним/);
  assert.equal(await ui.nextChroniclePage(null, () => false, assert.fail), null);
});

test('rumors trace and review cards escape text and expose reasons without leaking GM notes', () => {
  const ui = panel('rumors', {
    esc: s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    charName: id => ({seteth: 'Сетет', edelgard: 'Эдельгард'})[id] || id,
    charNamesList: arr => (arr || []).map(id => ({seteth: 'Сетет', edelgard: 'Эдельгард'})[id] || id).join(', '),
    PROTAGONIST_NAME: 'Айден',
  });
  const html = ui.rumorsTrace({
    rumors: {
      budget: 1,
      blocked_reason: '',
      selected: [{id: 'r1', title: '<Пруд>', stage: 'circulating', reason: 'reaction', surface_source: 'version', heard_by: ['seteth']}],
      skipped: [{id: 'r2', title: 'Сыры', reason: 'cooldown'}],
    },
  });
  assert.match(html, /Слухи в сцене/);
  assert.match(html, /&lt;Пруд&gt;/);
  assert.doesNotMatch(html, /<Пруд>/);
  assert.match(html, /адресная реакция/);
  assert.match(html, /версия/);
  assert.match(html, /пауза после недавнего хода/);
  const rcard = ui.rmReviewCard({title: 'Песня', text: 'Шепчутся', note: 'Секрет', truth: 'partial', circles: ['black_eagles']}, 0, '<input>');
  assert.match(rcard, /Новый слух/);
  assert.match(rcard, /GM/);
  const ucard = ui.rmUpdateReviewCard({rumor_id: 'r1', rumor_title: 'Пруд', action: 'heard_by_aiden', who: 'seteth', reason: 'Обсудили'}, 0, '<input>');
  assert.match(ucard, /Обсудили при герое/);
  assert.match(ucard, /Сетет/);
});

test('rumor quick status sends expected_commit and reloads catalog preserving scroll position', async () => {
  const posts = [];
  let scrolledTo = null, topbar = 0, head = 0;
  let getCount = 0;
  const ui = panel('rumors', {
    esc: String,
    jsAttr: JSON.stringify,
    charName: String,
    charNamesList: a => (a || []).join(', '),
    PROTAGONIST_NAME: 'Айден',
    window: {scrollY: 420, scrollTo: (_, y) => { scrolledTo = y; }},
    document: {getElementById: () => ({innerHTML: ''})},
    toast() {},
    setTopbarCommit: c => { head = c; },
    updateTopbar: () => { topbar++; },
    apiPost: async (url, body) => { posts.push([url, JSON.parse(JSON.stringify(body))]); return {commit_id: 55}; },
    apiGet: async () => ({
      commit_id: ++getCount === 1 ? 54 : 55,
      current_day: '1180-06-05',
      rumors: [], items: {}, circles: [], circles_map: {}, ego_rumors: 5,
    }),
  });
  await ui.renderRumors({isConnected: true, innerHTML: ''});
  await ui.rmQuickStatus('rm_1', 'paused');
  assert.deepEqual(posts, [['/panel/api/rumors/save', {id: 'rm_1', status: 'paused', expected_commit: 54}]]);
  assert.equal(head, 55);
  assert.equal(topbar, 1);
  assert.equal(scrolledTo, 420);
});
