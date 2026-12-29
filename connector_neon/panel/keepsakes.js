/* Narrative possessions are separate from AIR inventory. */
let ksData, ksFilter='all', ksSearch='', ksPlaces=[];
const ksKinds={keepsake:'🎗 Памятная вещь',document:'📜 Документ',token:'🪙 Знак',mark:'✧ Метка',key:'🗝 Ключ'};
const ksStates={active:'Активна',lost:'Потеряна',destroyed:'Уничтожена',archived:'В архиве'};
const ksVis={worn_visible:'На виду',carried_hidden:'Скрыто при себе',placed:'В локации'};
const ksChanges={add:'Новая вещь',transfer:'Передать',seen:'Заметили',update:'Изменить',archive:'В архив'};
const ksReasons={mention:'упоминание',history:'недавний ход',visible:'на виду',location:'в этом месте',
  known_hidden:'знакомая скрытая вещь',holder_reminder:'напоминание о личной вещи держателя'};
const ksEl=id=>document.getElementById('ks'+id);
const ksHolder=(id,type)=>type==='location'?id:charName(id);
const ksOptions=(map,value)=>Object.entries(map).map(([id,name])=>
  `<option value="${esc(id)}" ${id===value?'selected':''}>${esc(name)}</option>`).join('');

function ksTraceLabel(k) {
  const layers=[k.name,ksHolder(k.holder_id,k.holder_type),ksReasons[k.reason]];
  if (k.meaning_included) layers.push('смысл для '+charNamesList(k.meaning_known_by));
  if (k.secret_included) layers.push(k.secret_mode==='gm_only'?'тайна только ведущему':'тайна для '+charNamesList(k.secret_known_by));
  if (k.meaning_budget_skipped) layers.push('смысл за лимитом');
  if (k.secret_budget_skipped) layers.push('тайна за лимитом');
  return layers.join(' · ');
}

function keepsakeTrace(tr) {
  const rows=tr.keepsakes_selected||[];
  const reminders=tr.keepsakes_reminder_skipped||0;
  const skip=(tr.keepsakes_budget_skipped?.length||0)-reminders;
  if (!rows.length && !skip && !reminders) return '';
  return `<div class="item-meta"><b>🗝️ Вещи в сцене</b>
    ${rows.map(k=>`<span class="chip">${esc(ksTraceLabel(k))}</span>`).join('')}
    ${reminders?`<span class="badge" title="На ход остаётся место максимум для одного напоминания о личной вещи NPC">Пропущено личных напоминаний · ${reminders}</span>`:''}
    ${skip?`<span class="badge warn">За лимитом · ${skip}</span>`:''}</div>`;
}

function ksGroup(k) {
  if (k.status!=='active') return 'archive';
  if (k.holder_type==='location') return 'location';
  return k.holder_id===PROTAGONIST_ID?'pc':'npc';
}

async function renderKeepsakes(app) {
  const [data,places]=await Promise.all([apiGet('/panel/api/keepsakes'),apiGet('/panel/api/locations')]);
  if (!app.isConnected) return;
  ksData=data;
  ksPlaces=[...new Set([cache.overview?.place_key,...places.items.filter(x=>x.status==='existing').map(x=>x.path)].filter(Boolean))];
  app.innerHTML=`<section class="card">
    <div class="card-head"><div><h2>Вещи и метки</h2>
      <div class="item-meta">В игре · ${data.active} &nbsp; Всего · ${data.total}</div></div>
      <div class="btn-row">
        <button class="btn sm" onclick="ksPreview()">Проверить подбор</button>
        <button class="btn primary" onclick="ksEdit()">+ Добавить вещь</button>
      </div>
    </div>
    <div class="btn-row" id="ksFilters"></div>
    <input id="ksSearch" type="search" placeholder="Название, другое имя или держатель" value="${esc(ksSearch)}"
      oninput="ksSearch=this.value;drawKeepsakes()" style="margin:12px 0">
    <div id="ksList"></div>
  </section>`;
  drawKeepsakes();
}

function drawKeepsakes() {
  const all=Object.values(ksData.items);
  const filters={all:'Все активные',pc:PROTAGONIST_NAME,npc:'У NPC',location:'В локациях',archive:'Архив и утраты'};
  const matches=(k,filter)=>filter==='all'?k.status==='active':ksGroup(k)===filter;
  ksEl('Filters').innerHTML=Object.entries(filters).map(([f,title])=>
    `<button class="btn sm ${f===ksFilter?'primary':''}" onclick="ksFilter='${f}';drawKeepsakes()">${esc(title)} · ${all.filter(k=>matches(k,f)).length}</button>`).join('');
  const q=ksSearch.trim().toLowerCase().replaceAll('ё','е');
  const items=all.filter(k=>matches(k,ksFilter) && (!q || [k.name,...k.aliases,ksHolder(k.holder_id,k.holder_type)]
    .join(' ').toLowerCase().replaceAll('ё','е').includes(q))).sort((a,b)=>a.name.localeCompare(b.name,'ru'));
  ksEl('List').innerHTML=items.map(k=>{
    const active=k.status==='active', id=jsAttr(k.id);
    return `<article class="item-card" data-keepsake="${esc(k.id)}">
      <div class="item-top"><div>
        <div class="item-meta">${esc(ksKinds[k.kind])} ${k.origin_date?' · '+esc(k.origin_date):''}</div>
        <h3 style="margin:5px 0">${esc(k.name)}</h3>
      </div><div class="btn-row">
        ${active?`<button class="btn sm" onclick='ksEdit(${id},"transfer")'>Передать</button>`:''}
        <button class="btn sm" onclick='ksEdit(${id})'>Править</button>
        ${active?`<button class="btn sm" onclick='ksWrite("archive",{id:${id}})'>В архив</button>`:''}
        <button class="btn sm bad" onclick='ksDelete(${id})'>Удалить</button>
      </div></div>
      <div class="btn-row">
        <span class="badge accent">${active?'':'Последнее место · '}${esc(ksHolder(k.holder_id,k.holder_type))}</span>
        <span class="badge ${active?'':'warn'}">${esc(active?ksVis[k.visibility]:ksStates[k.status])}</span>
        ${k.secret_text?'<span class="badge purple">🔒 Тайна</span>':''}
      </div>
      <div class="item-body">${esc(k.appearance)}</div>
      <div class="item-meta">Видели · ${esc(charNamesList(k.seen_by))}</div>
      <details style="margin-top:8px"><summary style="cursor:pointer;color:var(--accent)">Смысл, доступ и история</summary>
        <p>${esc(k.meaning||'Смысл пока не записан.')}</p>
        <div class="item-meta">Понимают смысл · ${esc(charNamesList(k.meaning_known_by))}</div>
        ${k.secret_text?`<p>🔒 ${esc(k.secret_text)}</p><div class="item-meta">${k.secret_mode==='gm_only'?'Только для ведущего':'Знают тайну · '+esc(charNamesList(k.secret_known_by))}</div>`:''}
        ${k.source_events?.length?`<div class="item-meta">Эпизоды · ${esc(k.source_events.map(n=>'#'+n).join(', '))}</div>`:''}
        ${k.source_turns?.length?`<div class="item-meta">Ходы · ${esc(k.source_turns.map(n=>'#'+n).join(', '))}</div>`:''}
        ${Object.entries(k.source_beliefs||{}).map(([actor,ref])=>`<div class="item-meta">Убеждение · ${esc(charName(actor))} · ${esc(ref)}</div>`).join('')}
        ${(k.history||[]).map(h=>`<div class="item-meta" style="border-top:1px solid var(--border);padding-top:7px">
          ${esc([h.date,ksHolder(h.holder_id,h.holder_type),ksStates[h.status],ksVis[h.visibility],h.reason].filter(Boolean).join(' · '))}</div>`).join('')}
      </details>
    </article>`;
  }).join('') || '<div class="empty">В этой подборке пока нет вещей.</div>';
}

async function ksWrite(op,body,close=false) {
  try {
    await apiPost('/panel/api/keepsakes/'+op,{...body,expected_commit:ksData.commit_id});
    if (close) closeModal();
    if (op==='save' || op==='transfer') {
      ksSearch='';
      ksFilter=body.item?.status && body.item.status!=='active'?'archive':'all';
    }
    toast(({delete:'Вещь удалена',archive:'Вещь в архиве',transfer:'Вещь передана'})[op]||'Карточка сохранена');
    await render();
  } catch(e) { toast(e.message,true); }
}

function ksDelete(id) {
  const name=ksData.items[id].name;
  if (confirm('Удалить «'+name+'» из текущей ветки вместе с карточкой и её историей? Сыгранные сцены и прежние точки памяти сохранятся.')) {
    return ksWrite('delete',{id});
  }
}

function ksPlaceInput(value) {
  return `<input id="ksPlace" list="ksPlaces" placeholder="Путь до комнаты или её точное название" value="${esc(value||'')}">
    <datalist id="ksPlaces">${ksPlaces.map(p=>`<option value="${esc(p)}"></option>`).join('')}</datalist>`;
}
function ksShowHolder() {
  const loc=ksEl('Type').value==='location';
  ksEl('ActorBox').style.display=loc?'none':'';
  ksEl('PlaceBox').style.display=loc?'':'none';
  ksEl('VisibilityBox').style.display=loc?'none':'';
}
function ksPicker(id,title,ids) {
  return `<details style="margin-bottom:10px"><summary style="cursor:pointer;margin:8px 0">${title} · ${esc(charNamesList(ids))}</summary>
    ${charPickerHtml(id,{selected:ids||[],includeProtagonist:true})}</details>`;
}

function ksEdit(id='',mode='save',index=-1) {
  const review=index>=0, k=review?cache.reviewDraft.output.step2.keepsake_updates[index]:(ksData.items[id]||{});
  const action=review?k.action:mode, full=action==='save', create=action==='add', moving=action==='transfer';
  const holder=full||create||moving, describe=full||create||action==='update';
  const location=k.holder_type==='location';
  const chosen=moving&&!review?'':(k.holder_id||(!id&&!review?PROTAGONIST_ID:''));
  openModal(`<div class="card-head"><h3>${esc(review?'Разбор · '+ksChanges[action]:moving?'Передать вещь':id?'Править вещь':'Новая вещь или метка')}</h3>
    <button class="btn sm" onclick="closeModal()">✕</button></div>
    ${full||create?`<div class="two-col">
      <label class="fld"><span>Название без спойлеров</span><input id="ksName" maxlength="160" value="${esc(k.name||'')}"></label>
      <label class="fld"><span>Тип</span><select id="ksKind">${ksOptions(ksKinds,k.kind)}</select></label>
    </div>
    <label class="fld"><span>Другие названия через запятую</span><input id="ksAliases" value="${esc((k.aliases||[]).join(', '))}"></label>`:`<p><b>${esc(k.name)}</b> · ${esc(ksHolder(k.before_holder||k.holder_id,k.before_type||k.holder_type))}</p>`}
    ${full||action==='update'?`<div class="two-col">
      <label class="fld"><span>Статус</span><select id="ksStatus">${ksOptions(ksStates,k.status)}</select></label>
      ${full?`<label class="fld"><span>Дата появления в игре, если известна</span><input id="ksDate" placeholder="ГГГГ-ММ-ДД" value="${esc(k.origin_date||'')}"></label>`:''}
    </div>`:''}
    ${holder?`<div class="two-col">
      <label class="fld"><span>Где хранится</span><select id="ksType" onchange="ksShowHolder()">
        ${ksOptions({actor:'У персонажа',location:'В локации'},location&&(!moving||review)?'location':'actor')}</select></label>
      <label class="fld" id="ksVisibilityBox"><span>Видимость</span><select id="ksVis">
        ${ksOptions({carried_hidden:ksVis.carried_hidden,worn_visible:ksVis.worn_visible},moving&&!review?'carried_hidden':k.visibility)}</select></label>
    </div>
    <div class="fld" id="ksActorBox"><span>Держатель</span>${charPickerHtml('ksHolder',{multi:false,includeProtagonist:true,selected:location?'':chosen})}</div>
    <label class="fld" id="ksPlaceBox"><span>Локация</span>${ksPlaceInput(location?chosen:'')}</label>`:''}
    ${action==='update'?`<label class="fld"><span>Видимость</span><select id="ksVis">${ksOptions({'':'Без изменений',
      ...(k.before_type==='location'?{placed:ksVis.placed}:{worn_visible:ksVis.worn_visible,carried_hidden:ksVis.carried_hidden})},k.visibility)}</select></label>`:''}
    ${moving?'<p class="item-meta">Передача меняет держателя. Все три списка знаний сохранятся.</p>':''}
    ${describe?`<label class="fld"><span>Внешность без истории и тайн</span><textarea id="ksAppearance">${esc(k.appearance||'')}</textarea></label>
      <label class="fld"><span>История и смысл</span><textarea id="ksMeaning">${esc(k.meaning||'')}</textarea></label>`:''}
    ${full?`<div class="item-meta">Каждый список задаётся отдельно. Увидеть вещь и понять её значение можно в разные дни.</div>
      ${ksPicker('ksSeen','Видели',k.seen_by)}
      ${ksPicker('ksKnow','Понимают смысл',k.meaning_known_by)}
      <label class="fld"><span>Тайна</span><textarea id="ksSecret">${esc(k.secret_text||'')}</textarea></label>
      <label class="fld"><span>Доступ к тайне</span><select id="ksMode">${ksOptions({known_only:'Только если присутствуют посвящённые',gm_only:'Только ведущему'},k.secret_mode)}</select></label>
      ${ksPicker('ksInitiated','Знают тайну',k.secret_known_by)}`:''}
    ${create||action==='seen'?ksPicker('ksNewSeen','Кто заметил',k.add_seen_by):''}
    ${review||moving?`<label class="fld"><span>Основание изменения</span><textarea id="ksReason">${esc(review?k.reason:'')}</textarea></label>`:''}
    <div class="btn-row"><button class="btn primary" id="ksSubmit">${review?'Сохранить в черновике':moving?'Передать':'Сохранить'}</button>
    <button class="btn" onclick="closeModal()">Отмена</button></div>`,true);
  for (const picker of ['ksHolder','ksSeen','ksKnow','ksInitiated','ksNewSeen']) {
    if (document.getElementById('cp_'+picker)) mountCharPicker(picker);
  }
  if (holder) ksShowHolder();
  ksEl('Submit').onclick=async()=>{
    const read=n=>ksEl(n).value.trim();
    const item=review?{...k}:id?{id}:{};
    if (full||create) Object.assign(item,{name:read('Name'),kind:read('Kind'),aliases:read('Aliases').split(',').map(s=>s.trim()).filter(Boolean)});
    if (holder) {
      item.holder_type=read('Type');
      item.holder_id=item.holder_type==='location'?read('Place'):cpVal('ksHolder');
      item.visibility=item.holder_type==='location'?'placed':read('Vis');
      if (!item.holder_id) return toast('Выбери персонажа или место.',true);
    }
    if (describe) Object.assign(item,{appearance:read('Appearance'),meaning:read('Meaning')});
    if (full||action==='update') item.status=read('Status');
    if (action==='update') item.visibility=read('Vis');
    if (full) Object.assign(item,{origin_date:read('Date'),seen_by:cpVal('ksSeen'),meaning_known_by:cpVal('ksKnow'),
      secret_text:read('Secret'),secret_mode:read('Mode'),secret_known_by:cpVal('ksInitiated')});
    if (create||action==='seen') item.add_seen_by=cpVal('ksNewSeen');
    if (moving||review) item.reason=read('Reason');
    if (!review) return ksWrite(action,moving?item:{item},true);
    const job=cache.reviewDraft, draft=structuredClone(job.output);
    draft.step2.keepsake_updates[index]=item;
    try {
      await apiPost('/panel/api/review/draft-edit',{job_id:job.id,draft});
      closeModal(); await render();
    } catch(e) { toast(e.message,true); }
  };
}

function ksReviewCard(k,index,checkbox) {
  const who=k.holder_id?ksHolder(k.holder_id,k.holder_type):'';
  const from=k.before_holder?ksHolder(k.before_holder,k.before_type):'';
  return `<div class="item-card">
    <div class="item-top"><div>${checkbox}<span class="badge purple">🗝 ${esc(ksChanges[k.action])}</span> <b>${esc(k.name)}</b></div>
    <button class="btn sm" onclick="ksEdit('','review',${index})">Править</button></div>
    <div class="item-meta">${esc([from,who,ksVis[k.visibility],ksStates[k.status]].filter(Boolean).join(' → '))}</div>
    ${k.appearance?`<p>${esc(k.appearance)}</p>`:''}
    ${k.meaning?`<p>Смысл · ${esc(k.meaning)}</p>`:''}
    ${k.add_seen_by?.length?`<p>Заметили · ${esc(charNamesList(k.add_seen_by))}</p>`:''}
    <div class="item-body">${esc(k.reason)}</div>
    <div class="item-meta">Сохранится только с галочкой. Доступ к смыслу и тайне задаётся вручную.</div>
  </div>`;
}

function ksPreview() {
  openModal(`<div class="card-head"><h3>Проверить подбор вещей</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="fld"><span>Кто в сцене вместе с героем</span>
      ${charPickerHtml('ksTest',{npcOnly:true,selected:cache.overview?.roster_info?.effective||[]})}</div>
    <label class="fld"><span>Локация</span>${ksPlaceInput(cache.overview?.place_key)}</label>
    <label class="fld"><span>Действие игрока</span><input id="ksAction"></label>
    <button class="btn primary" id="ksRun">Проверить</button>
    <p class="item-meta">Без предыдущих ходов и общего лимита промпта. Сцена и память останутся прежними.</p>
    <div id="ksResult"></div>`,true);
  mountCharPicker('ksTest');
  ksEl('Run').onclick=async()=>{
    const result=ksEl('Result');
    try {
      const r=await apiPost('/panel/api/keepsakes/preview',{expected_commit:ksData.commit_id,
        present_actors:cpVal('ksTest'),place_key:ksEl('Place').value,player_action:ksEl('Action').value});
      result.innerHTML=keepsakeTrace({keepsakes_selected:r.selected,keepsakes_budget_skipped:r.skipped,
          keepsakes_reminder_skipped:r.reminder_skipped})+
        `<h4>Ведущий</h4><div class="pre-box">${esc(r.text||'Подходящих вещей нет.')}</div>
         <h4>Арбитр</h4><div class="pre-box">${esc(r.public_text||'Открытых сведений нет.')}</div>`;
    } catch(e) { toast(e.message,true); }
  };
}
