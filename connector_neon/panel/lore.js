// World codex. Author-only editing is separate from the exact layers sent to the writer.
let loreData, loreDrafts = [], lorePicks = new Set(), loreSearch = '', loreCategory = '';
const loreSources = {manual:'Вручную', seed:'Стартовый набор', review:'Разбор сцены', import:'Импорт', ai_draft:'По теме'};
const loreTriggers = {keyword:'ключ', history:'недавние ходы', location:'локация', actor:'персонаж', always_on:'закреплено', selector:'селектор', MiniLM:'MiniLM'};
const loreEl = id => document.getElementById(id);
const loreOptions = (options, pick) => Object.entries(options).map(([v,n]) =>
  `<option value="${esc(v)}" ${v===pick?'selected':''}>${esc(n)}</option>`).join('');
const loreTags = value => value.split(/[,\n]/).map(s => s.trim()).filter(Boolean);

function loreTrace(tr) {
  const hits = tr.lore_selected || [];
  const fallback = tr.lore_selector === 'fallback';
  if (!hits.length && !fallback && !tr.lore_budget_skipped?.length) return '';
  return `<div class="item-card" style="margin-top:10px">
    <div class="item-title">📖 Лор мира · ${hits.length}</div>
    ${hits.map(h => `<div class="item-meta">
      <b style="color:var(--text)">${esc(h.title)}</b>
      <span>${Number(h.score).toFixed(2)} · ${h.triggers.map(t=>esc(loreTriggers[t] || t)).join(' + ')}</span>
      <span class="badge ${h.secret_included?'purple':''}">${h.secret_included
        ? (h.secret_mode==='gm_only'?'Только Ведущему':'Знают только ' + esc(charNamesList(h.known_by)))
        : (h.secret_budget_skipped?'Тайна не поместилась':'Открытый слой')}</span>
    </div>`).join('')}
    ${fallback?'<div class="item-meta">Селектор недоступен. Использован локальный подбор.</div>':''}
    ${tr.lore_budget_skipped?.length?`<div class="item-meta">Не поместилось статей — ${tr.lore_budget_skipped.length}</div>`:''}
  </div>`;
}

async function renderLore(box) {
  loreData = await apiGet('/panel/api/lore');
  if (!box.isConnected) return;
  const cfg = loreData.settings;
  box.innerHTML = `<div class="card">
    <div class="card-head">
      <h3>Лор мира <span class="badge ${cfg.enabled?'ok':'warn'}">${cfg.enabled?'Включён':'Выключен'}</span></h3>
      <div class="btn-row">
        <button class="btn sm" onclick="loreSettings()">Настройки</button>
        <button class="btn sm" onclick="loreSandbox()">Проверить подбор</button>
        <button class="btn sm purple" onclick="loreAssistant('import')">Импорт текста</button>
        <button class="btn sm purple" onclick="loreAssistant('topic')">✨ По теме</button>
        <button class="btn primary" onclick="editLore()">+ Статья</button>
      </div>
    </div>
    <div class="item-meta" style="margin-bottom:14px">До ${cfg.max_entries} статей · ${cfg.max_chars} символов · MiniLM от ${cfg.min_score} · ${cfg.use_llm_selector?'с ИИ-селектором':'локальный подбор'}</div>
    <div id="loreDraftBox"></div>
    <div class="btn-row" style="margin-bottom:16px">
      <input type="text" style="flex:2;min-width:170px" placeholder="Поиск по названию, ключам и тексту" value="${esc(loreSearch)}" oninput="loreSearch=this.value;drawLoreList()">
      <select style="flex:1;min-width:140px" onchange="loreCategory=this.value;drawLoreList()">
        <option value="">Все категории</option>${loreOptions(loreData.categories,loreCategory)}
      </select>
      <span class="badge" id="loreCount"></span>
    </div>
    <div id="loreList"></div>
  </div>`;
  drawLoreDrafts();
  drawLoreList();
}

function loreSecretSummary(a) {
  if (!a.secret_text) return '';
  if (a.secret_mode === 'gm_only') return 'Только Ведущему';
  const factions = loreData?.factions || cache.overview?.campaign?.factions || {};
  const groups = (a.secret_factions || []).map(g => factions[g] || g);
  const known = [...(a.secret_known_by || []).map(charName), ...groups];
  return known.length ? known.join(', ') : 'Нет знающих';
}

function drawLoreList() {
  const q = loreSearch.trim().toLowerCase().replaceAll('ё','е');
  const all = Object.values(loreData.items);
  const items = all.filter(a => (!loreCategory || a.category===loreCategory)
    && [a.title,...a.aliases,a.public_text,a.secret_text,...a.locations,...a.actors.map(charName)]
      .join(' ').toLowerCase().replaceAll('ё','е').includes(q));
  items.sort((a,b) => b.always_on-a.always_on || a.title.localeCompare(b.title,'ru'));
  loreEl('loreCount').textContent = items.length + ' из ' + all.length;
  loreEl('loreList').innerHTML = items.map(a => `<div class="item-card">
    <div class="item-top">
      <div><span class="item-title">${esc(a.title)}</span>
        <span class="badge ${a.enabled?'ok':''}">${a.enabled?'Вкл':'Выкл'}</span>
        <span class="badge accent">${esc(loreData.categories[a.category])}</span>
        ${a.secret_text?`<span class="badge purple">2 слоя · 🔒 ${esc(loreSecretSummary(a))}</span>`:''}
        ${a.always_on?'<span class="badge warn">Закреплено</span>':''}
      </div>
      <div class="btn-row">
        <button class="btn sm" onclick='toggleLoreEnabled(${jsAttr(a.id)},${!a.enabled})'>${a.enabled?'Отключить':'Включить'}</button>
        <button class="btn sm" onclick='editLore("item",${jsAttr(a.id)})'>Править</button>
      </div>
    </div>
    <div class="item-body">${esc(a.public_text)}</div>
    <div class="item-meta">${a.aliases.map(k=>`<span class="badge">${esc(k)}</span>`).join('')}
      <span>${esc(loreSources[a.source])}</span>
    </div>
  </div>`).join('') || '<div class="empty">Статей нет. Измени фильтры или добавь статью.</div>';
}

async function toggleLoreEnabled(id, enabled) {
  try {
    const res = await apiPost('/panel/api/lore/save', {item:{id, enabled}, expected_commit:loreData.commit_id});
    loreData.commit_id = res.commit_id;
    if (loreData.items[id]) loreData.items[id].enabled = enabled;
    drawLoreList();
    updateTopbar();
    toast((enabled ? 'Включено' : 'Отключено') + ' · точка #' + res.commit_id);
  } catch(e) { toast(e.message,true); }
}

async function writeLore(op, data) {
  try {
    const res = await apiPost('/panel/api/lore/'+op, {...data,expected_commit:loreData.commit_id});
    if (op==='accept') {
      loreDrafts = loreDrafts.filter((_,i)=>!lorePicks.has(i));
      lorePicks.clear();
    }
    closeModal();
    toast('Лор сохранён в точке #' + res.commit_id);
    await render();
  } catch(e) { toast(e.message,true); }
}

function loreSettings() {
  const c = loreData.settings;
  openModal(`<div class="card-head"><h3>Как подбирать лор</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><input id="lcEnabled" type="checkbox" ${c.enabled?'checked':''}> Передавать Ведущему лор мира</label>
    <div class="two-col">
      <label class="fld"><span>Статей за ход · 1–12</span><input id="lcCount" type="number" min="1" max="12" value="${c.max_entries}"></label>
      <label class="fld"><span>Символов в разделе · до 32 000</span><input id="lcChars" type="number" min="1" max="32000" value="${c.max_chars}"></label>
    </div>
    <label class="fld"><span>Порог сходства MiniLM · 0–1</span><input id="lcScore" type="number" step="0.01" min="0" max="1" value="${c.min_score}"></label>
    <label class="fld"><input id="lcAI" type="checkbox" ${c.use_llm_selector?'checked':''}> Уточнять выбор через модель selector</label>
    <div class="item-meta">При избытке кандидатов модель получит контекст сцены и открытые выдержки. Это дополнительный запрос, в том числе в песочнице.</div>
    <button class="btn primary" style="margin-top:16px" onclick="saveLoreSettings()">Сохранить</button>`);
}

function saveLoreSettings() {
  writeLore('settings',{settings:{
    enabled:loreEl('lcEnabled').checked, max_entries:loreEl('lcCount').valueAsNumber,
    max_chars:loreEl('lcChars').valueAsNumber, min_score:loreEl('lcScore').valueAsNumber,
    use_llm_selector:loreEl('lcAI').checked
  }});
}

async function editLore(kind='item', key='') {
  if (kind==='review') loreData = await apiGet('/panel/api/lore');
  const a = kind==='review' ? cache.reviewDraft.output.step2.lore_candidates[key]
    : kind==='draft' ? loreDrafts[key] : (loreData.items[key] || {});
  openModal(`<div class="card-head"><h3>${kind!=='item'?'Черновик лора':key?'Правка статьи':'Новая статья'}</h3>
      <button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Название</span><input type="text" id="laTitle" maxlength="200" value="${esc(a.title)}"></label>
      <label class="fld"><span>Категория</span><select id="laCategory">${loreOptions(loreData.categories,a.category||'other')}</select></label>
    </div>
    <label class="fld"><span>Ключи и синонимы через запятую</span><input type="text" id="laKeys" value="${esc((a.aliases||[]).join(', '))}"></label>
    <label class="fld"><span>Общеизвестный текст · заголовок и ключи тоже должны быть без спойлеров</span>
      <textarea id="laPublic" style="min-height:110px">${esc(a.public_text)}</textarea></label>
    <div class="item-card">
      <label class="fld"><span>Подводная правда · необязательно</span><textarea id="laSecret">${esc(a.secret_text)}</textarea></label>
      <label class="fld"><span>Кому доступна тайна</span><select id="laMode" onchange="loreAccess()">
        ${loreOptions({known_only:'Если в сцене есть знающие',gm_only:'Только Ведущему, NPC не знают'}, a.secret_mode)}
      </select></label>
      <div id="laAccess">
        <div class="item-meta">Знающие персонажи или фракции целиком. Без совпадения тайна останется в справочнике.</div>
        ${charPickerHtml('laKnow',{selected:a.secret_known_by,npcOnly:true})}
        <div class="btn-row">${Object.entries(loreData.factions).map(([id,name])=>`<label class="chip">
          <input type="checkbox" class="laGroup" value="${esc(id)}" ${(a.secret_factions||[]).includes(id)?'checked':''}>${esc(name)}</label>`).join('')}</div>
      </div>
    </div>
    <label class="fld"><span>Фрагменты пути локации через запятую</span><input type="text" id="laPlaces" value="${esc((a.locations||[]).join(', '))}"></label>
    <div class="item-meta">Персонажи, при которых статья актуальна. Привязка не открывает тайну.</div>
    ${charPickerHtml('laActors',{selected:a.actors,npcOnly:true})}
    <div class="btn-row" style="margin:14px 0">
      <label><input id="laOn" type="checkbox" ${a.enabled!==false?'checked':''}> Включена</label>
      <label><input id="laPin" type="checkbox" ${a.always_on?'checked':''}> Закрепить на каждом ходу</label>
    </div>
    ${a.evidence?`<div class="item-meta">Основание · ${esc(a.evidence)}</div>`:''}
    <div class="btn-row" style="margin-top:12px">
      <button class="btn primary" id="laSave">${kind==='item'?'Сохранить статью':'Обновить черновик'}</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
      ${kind==='item' && key?'<button class="btn bad" style="margin-left:auto" id="laDelete">Удалить</button>':''}
    </div>`,true);
  mountCharPicker('laActors');
  mountCharPicker('laKnow');
  loreAccess();
  if (loreEl('laDelete')) loreEl('laDelete').onclick = () => {
    if (confirm('Удалить статью «'+a.title+'»?')) writeLore('delete',{id:key});
  };
  loreEl('laSave').onclick = async () => {
    const item = {...a, title:loreEl('laTitle').value.trim(), category:loreEl('laCategory').value,
      aliases:loreTags(loreEl('laKeys').value), locations:loreTags(loreEl('laPlaces').value),
      actors:cpVal('laActors'), enabled:loreEl('laOn').checked, always_on:loreEl('laPin').checked,
      public_text:loreEl('laPublic').value.trim(), secret_text:loreEl('laSecret').value.trim(),
      secret_mode:loreEl('laMode').value, secret_known_by:cpVal('laKnow'),
      secret_factions:[...document.querySelectorAll('.laGroup:checked')].map(e=>e.value)};
    if (!item.title || !item.public_text) return toast('Нужны название и открытый текст',true);
    if (kind==='item') return writeLore('save',{item});
    if (kind==='draft') {
      loreDrafts[key]=item;
      drawLoreDrafts();
      closeModal();
      return;
    }
    const job=cache.reviewDraft, draft=structuredClone(job.output);
    draft.step2.lore_candidates[key]=item;
    try {
      await apiPost('/panel/api/review/draft-edit',{job_id:job.id,draft});
      closeModal();
      render();
    } catch(e) { toast(e.message,true); }
  };
}

function loreAccess() {
  loreEl('laAccess').hidden = loreEl('laMode').value==='gm_only';
}

async function loreSandbox() {
  const {items} = await apiGet('/panel/api/locations');
  const scene = cache.overview || {};
  openModal(`<div class="card-head"><h3>Проверить подбор</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Действие или реплика</span><textarea id="lpAction" placeholder="О чём идёт разговор?"></textarea></label>
    <label class="fld"><span>Локация · выбери или введи путь</span>
      <input type="text" list="lpPaths" id="lpPlace" value="${esc(scene.place_key)}">
      <datalist id="lpPaths">${items.map(l=>`<option value="${esc(l.path)}"></option>`).join('')}</datalist></label>
    <details style="margin-bottom:10px"><summary>Предыдущие два хода · по желанию</summary>
      <textarea id="lpEarlier" placeholder="Предпоследний ход"></textarea>
      <textarea id="lpRecent" placeholder="Последний ход"></textarea>
    </details>
    <div class="item-meta">Присутствующие NPC</div>
    ${charPickerHtml('lpNPC',{selected:scene.roster_info?.effective || [],npcOnly:true})}
    <div class="btn-row" style="margin:12px 0">
      <button class="btn primary" onclick="runLorePreview(this)">Проверить подбор</button>
      <span class="badge">${loreData.settings.use_llm_selector?'Возможен запрос к selector':'Локально'} · без изменения сцены</span>
    </div>
    <div id="lpResult"></div>`,true);
  mountCharPicker('lpNPC');
}

async function runLorePreview(btn) {
  const box = loreEl('lpResult');
  box.textContent = 'Подбираю статьи…';
  btn.disabled = true;
  try {
    const r = await apiPost('/panel/api/lore/preview',{
      player_action:loreEl('lpAction').value, place_key:loreEl('lpPlace').value, present_actors:cpVal('lpNPC'),
      history:['lpEarlier','lpRecent'].map(id=>({story:loreEl(id).value})).filter(h=>h.story)
    });
    box.innerHTML = loreTrace({lore_selected:r.selected,lore_selector:r.selector,lore_budget_skipped:r.skipped})
      + `<div class="item-meta">${r.semantic?'MiniLM активен':'Без MiniLM'} · раздел до общего ограничения промпта</div>
        <div class="item-body" style="margin-top:10px">${esc(r.text || (loreData.settings.enabled?'Нет подходящих статей.':'Лор выключен.'))}</div>`;
  } catch(e) { box.textContent=e.message; }
  finally { btn.disabled=false; }
}

function loreDraftCard(a, i, check, kind) {
  const access = loreSecretSummary(a);
  const existingTitles = new Set(Object.values(loreData?.items || {}).map(x => String(x.title || '').toLowerCase()));
  const isDup = existingTitles.has(String(a.title || '').trim().toLowerCase());
  return `<div class="item-card">
    <div class="item-top">
      <div><label>${check}<span class="badge purple">В лор мира</span> <b>${esc(a.title)}</b>${isDup?' <span class="badge warn">⚠ Дубль названия</span>':''}</label></div>
      <button class="btn sm" onclick="editLore('${kind}',${i})">Править</button>
    </div>
    <div class="item-body">${esc(a.public_text)}</div>
    ${a.secret_text?`<div class="item-body" style="color:var(--warn)">🔒 ${esc(access)} · ${esc(a.secret_text)}</div>`:''}
    <div class="item-meta">${esc(a.aliases.join(' · '))}</div>
    ${a.evidence?`<div class="item-meta">Основание · ${esc(a.evidence)}</div>`:''}
  </div>`;
}

function drawLoreDrafts() {
  const box=loreEl('loreDraftBox');
  if (!box) return;
  box.innerHTML = !loreDrafts.length ? '' : `<div style="border-left:3px solid var(--purple);padding-left:12px;margin-bottom:16px">
    <h3>Черновики · ${loreDrafts.length}</h3>
    <p class="item-meta">Проверь открытый текст и доступ к тайнам. До сохранения черновики живут только в этой вкладке.</p>
    ${loreDrafts.map((a,i)=>loreDraftCard(a,i,`<input type="checkbox" ${lorePicks.has(i)?'checked':''} onchange="this.checked?lorePicks.add(${i}):lorePicks.delete(${i})">`, 'draft')).join('')}
    <div class="btn-row">
      <button class="btn primary" onclick="acceptLoreDrafts()">Сохранить отмеченные</button>
      <button class="btn" onclick="if(confirm('Убрать все черновики лора?')){loreDrafts=[];lorePicks.clear();drawLoreDrafts()}">Убрать черновики</button>
    </div>
  </div>`;
}

function acceptLoreDrafts() {
  const articles=loreDrafts.filter((_,i)=>lorePicks.has(i));
  if (!articles.length) return toast('Отметь нужные статьи',true);
  writeLore('accept',{source:articles[0].source,articles});
}

function loreAssistant(mode) {
  const fromText=mode==='import';
  if (loreDrafts.length && !confirm('Новый результат заменит несохранённые черновики лора. Продолжить?')) return;
  openModal(`<div class="card-head"><h3>${fromText?'Импорт текста':'Сгенерировать статью по теме'}</h3>
    <button class="btn sm" onclick="closeModal()">✕</button></div>
    ${fromText?'<input type="file" id="ldFile" accept=".md,.txt" style="margin-bottom:12px">':''}
    <label class="fld"><span>${fromText?'Текст или Markdown · до 60 000 символов':'Тема и пожелания'}</span>
      <textarea id="ldText" style="min-height:180px"></textarea></label>
    <p class="item-meta">Текст будет отправлен модели разбора вместе с описанием кампании. Сохраняются только проверенные тобой статьи.</p>
    <button class="btn primary" id="ldRun">${fromText?'Разбить на статьи':'Создать черновик'}</button>`);
  if (fromText) loreEl('ldFile').onchange=async e=>{
    const f=e.target.files[0];
    if (f) loreEl('ldText').value=await f.text();
  };
  loreEl('ldRun').onclick=async e=>{
    const btn=e.target;
    btn.disabled=true;
    btn.textContent='Готовлю черновики…';
    try {
      const r=await apiPost('/panel/api/lore/draft',{mode,text:loreEl('ldText').value});
      loreDrafts=r.drafts;
      lorePicks.clear();
      if (btn.isConnected) closeModal();
      drawLoreDrafts();
      toast('Черновики готовы к проверке');
    } catch(e) { toast(e.message,true); }
    finally { btn.disabled=false;btn.textContent=fromText?'Разбить на статьи':'Создать черновик'; }
  };
}
