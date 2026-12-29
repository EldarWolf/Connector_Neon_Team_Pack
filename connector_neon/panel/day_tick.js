/* Operator-controlled world clocks and the persistent morning review. */
const dayCategories={threat:'Угроза',politics:'Политика',personal:'Личное',expedition:'Экспедиция',mystery:'Тайна'};
const dayStatuses={active:'В работе',paused:'Пауза',done:'Завершены',cancelled:'Отменены'};
const dayKinds={tick:'Часы',arm:'Взвести узел',letter:'Входящее письмо',rumor:'Новый слух',
  rumor_spread:'Распространение слуха',rumor_expire:'Угасший слух (архив)',
  rumor_mutate:'Испорченный телефон',rumor_promote:'В репутацию',offscreen:'За кадром'};
const dayEl=id=>document.getElementById('dt'+id);
const dayGet=()=>apiGet('/panel/api/day-tick/status');
const dayOptions=(options,value)=>Object.entries(options).map(([v,title])=>
  `<option value="${esc(v)}" ${v===value?'selected':''}>${esc(title)}</option>`).join('');
const dayClose='<button class="btn sm" onclick="closeModal()">✕</button>';
let dayData, dayLater='';

async function dayTickBanner() {
  try {
    const s=await apiGet('/panel/api/day-tick/status?banner=1');
    if (!s.target_day || dayLater===s.target_day+'@'+s.commit_id) return '';
    const counts=[`Шагов часов · ${s.steps}`,`В календаре · ${s.agenda}`,`Обязательств · ${s.due}`];
    if (s.rumors) counts.push(`Слухов · ${s.rumors}`);
    if (s.quest_notices) counts.push(`Квесты · ${s.quest_notices}`);
    return `<section class="card" id="dtBanner" style="border-color:var(--warn);background:var(--warn-soft)">
      <div class="item-top"><div><b style="color:var(--warn)">🌅 ${s.continuing?'Остались изменения':s.days_passed>1?'Прошло дней · '+s.days_passed:'Наступил новый день'} · ${esc(s.date_label)}</b>
      <div class="item-meta">${counts.join(' &nbsp; ')}</div></div>
      <div class="btn-row"><button class="btn warn" onclick="openDayTick()">${s.has_draft?'Открыть черновик':'Прокрутить тик дня'}</button>
      <button class="btn sm" onclick='dayLater=${jsAttr(s.target_day+'@'+s.commit_id)};dayEl("Banner").remove()'>Позже</button></div></div></section>`;
  } catch(e) { return `<div class="item-meta">Тик дня · ${esc(e.message)}</div>`; }
}

function dayCard(c,index) {
  const effects=c.on_complete, node=dayData.nodes.find(n=>n.id===effects.arm_node_id);
  const active=c.status==='active', paused=c.status==='paused';
  const next=c.milestones.find(m=>m.at>c.filled);
  const last=c.milestones.filter(m=>m.at<=c.filled).at(-1);
  return `<article class="item-card" data-clock="${esc(c.id)}">
    <div class="item-top"><div><span class="badge ${active?'ok':''}">${dayStatuses[c.status]}</span>
      <span class="badge">${dayCategories[c.category]}</span>
      ${!c.visible_to_writer?'<span class="badge purple">Только оператор</span>':''}
      <h3 style="margin:8px 0">${esc(c.title)}</h3></div>
      <div class="btn-row">
        <button class="btn sm" onclick="dayClockWrite(${index},'tick',-1)" ${!(active||c.status==='done')||!c.filled?'disabled':''}>−1</button>
        <button class="btn sm primary" onclick="dayClockWrite(${index},'tick',1)" ${!active||c.filled===c.segments?'disabled':''}>+1</button>
        ${active||paused?`<button class="btn sm" onclick="dayClockWrite(${index},'pause')">${paused?'Возобновить':'Пауза'}</button>`:''}
        <button class="btn sm" onclick="openClockModal(${index})">Править</button>
        <button class="btn sm bad" onclick="dayClockWrite(${index},'delete')">Удалить</button>
      </div>
    </div>
    <div class="btn-row"><span style="font-size:19px;color:var(--accent);letter-spacing:3px">${'●'.repeat(c.filled)}${'○'.repeat(c.segments-c.filled)}</span>
      <b>${c.filled}/${c.segments}</b><span class="item-meta">${c.step_days?'Шаг каждые '+c.step_days+' дн.':'Вручную'}${c.last_tick_day?' · Отсчёт от '+esc(c.last_tick_day):''}</span>
    </div>
    ${c.description?`<p>${esc(c.description)}</p>`:''}
    ${last?`<div class="item-meta">Достигнуто · ${esc(last.note)}</div>`:''}
    ${next?`<div class="item-meta">Веха ${next.at}/${c.segments} · ${esc(next.note)}</div>`:''}
    ${effects.arm_node_id?`<div class="item-meta">→ ${node?.armed?'Взведён':node?.status==='prepared'?'Взвести при заполнении':'Проверь узел'} · ${esc(node?.title||effects.arm_node_id)}</div>`:''}
    ${effects.note?`<div class="item-meta">При заполнении · ${esc(effects.note)}</div>`:''}
    ${c.source_events?.length?`<div class="item-meta">Эпизоды · ${esc(c.source_events.map(id=>'#'+id).join(', '))}</div>`:''}
  </article>`;
}

async function renderDayClocks(box) {
  const s=await dayGet();
  if (!box.isConnected) return;
  dayData=s;
  const plan=s.draft||s.change;
  box.innerHTML=`<section class="card"><div class="card-head"><div><h3>⏳ Часы мира</h3>
      <div class="item-meta">Игровая дата · ${esc(s.current_day||'не задана')} &nbsp; Последний тик · ${esc(s.last_day_tick||'пока нет')}</div></div>
      <div class="btn-row">
        <button class="btn warn" id="dtOpen" onclick="openDayTick()" ${s.available?'':'disabled'}>🌅 ${s.draft?'Открыть черновик':s.change?.continuing?'Разобрать остаток':'Тик нового дня'}</button>
        <button class="btn sm purple" onclick="openSuggestModal('world_clocks')">✨ Предложить часы</button>
        <button class="btn primary sm" onclick="openClockModal()">+ Новые часы</button>
      </div></div>
    <p class="item-meta">${s.blocked?'Дата раньше обработанного тика. Проверь текущую точку памяти.':plan?
      `${esc(plan.from_day)} → ${esc(plan.to_day)} · Шагов часов · ${plan.clocks_due.length} · Изменений · ${plan.items.length}`:
      s.available?'Первый тик задаст дату отсчёта.':'Ждём следующую игровую дату.'}</p>
    ${s.clocks.map(dayCard).join('')||'<div class="empty">Добавь часы для первого фонового процесса.</div>'}
    <h3>Последние тики</h3>
    ${[...s.history].reverse().map(h=>`<details class="item-card"><summary style="cursor:pointer">${esc(h.day)} · Принято ${h.applied.length} · Осталось ${h.remaining} · Пропущено ${h.skipped}</summary>
      ${h.applied.map(a=>`<div class="item-meta">${esc(a.date)} · ${dayKinds[a.kind]} · ${esc(a.title)}</div>`).join('')}</details>`).join('')||'<div class="item-meta">Нет записей</div>'}</section>`;
}

async function dayClockWrite(index,op,delta,patch={}) {
  const c=dayData.clocks[index];
  if (op==='delete'&&!confirm(`Удалить часы «${c.title}»? Уже принятые последствия сохранятся.`)) return;
  const body={id:c?.id,delta,...patch,expected_commit:dayData.commit_id};
  const send=async selection=>{
    const buttons=[...document.querySelectorAll('[data-clock] button:enabled,#dtSave:enabled')];
    buttons.forEach(btn=>btn.disabled=true);
    try {
      const r=await apiPost('/panel/api/memory/clock/'+op,{...body,...selection});
      if (r.status==='preview') return showDayPreview(r,send);
      closeModal();toast('Часы обновлены · #'+r.commit_id);await render();
    } catch(e) {toast(e.message,true)}
    finally {buttons.forEach(btn=>btn.disabled=false)}
  };
  await send({});
}

function openClockModal(index=-1) {
  const c=dayData.clocks[index]||{filled:0,segments:4,step_days:3,milestones:[],on_complete:{}}, e=c.on_complete;
  const field=(id,label,v='',type='text',extra='')=>`<label class="fld"><span>${label}</span><input id="dt${id}" value="${esc(v)}" type="${type}" ${extra}></label>`;
  const area=(id,label,v)=>`<label class="fld"><span>${label}</span><textarea rows="2" id="dt${id}">${esc(v)}</textarea></label>`;
  openModal(`<div class="card-head"><h3>${c.id?'Править часы':'Новые часы'}</h3>${dayClose}</div>
    <form id="dtForm">
    ${field('Title','Название',c.title,'text','required maxlength="100"')}
    <div class="two-col">
      <label class="fld"><span>Категория</span><select id="dtKind">${dayOptions(dayCategories,c.category)}</select></label>
      <label class="fld"><span>Статус</span><select id="dtStatus">${dayOptions(dayStatuses,c.status)}</select></label>
    </div>
    <div class="two-col">
      ${field('Seg','Всего делений',c.segments,'number','min="2" max="12" required')}
      ${field('Fill','Заполнено',c.filled,'number','min="0" max="12" required')}
      ${field('Step','Шаг в днях · 0 для ручного управления',c.step_days,'number','min="0" max="30" required')}
      <label><input id="dtVisible" type="checkbox" style="width:auto" ${c.visible_to_writer!==false?'checked':''}> Показывать Ведущему</label>
    </div>
    ${area('Description','Описание',c.description)}
    ${area('Milestones','Вехи · по одной на строку, например «2 | Прибыл посланник»',c.milestones.map(m=>m.at+' | '+m.note).join('\n'))}
    <h3>При заполнении</h3>
    <label class="fld"><span>Предложить взвести узел без запуска сцены</span><select id="dtNode">
      <option value="">Без привязки</option>${dayData.nodes.filter(n=>n.status==='prepared'||n.id===e.arm_node_id)
        .map(n=>`<option value="${esc(n.id)}" ${n.id===e.arm_node_id?'selected':''}>${esc(n.title)} · ${esc(n.id)}</option>`).join('')}</select></label>
    ${field('Note','Подсказка оператору',e.note)}
    ${area('Rumor','Предложить слух',e.rumor_text)}
    ${field('Sender','Предложить письмо от кого',e.letter_from)}
    ${area('Letter','Текст письма · можно дописать при тике',e.letter_text)}
    <div class="btn-row"><button class="btn primary" id="dtSave">Сохранить</button>
    <button class="btn" type="button" onclick="closeModal()">Отмена</button></div></form>`,true);
  dayEl('Form').onsubmit=evt=>{
    evt.preventDefault();
    const read=k=>dayEl(k).value.trim();
    const milestones=read('Milestones').split('\n').filter(l=>l.trim()).map(line=>{
      const [n,...rest]=line.split('|');return {at:Number(n.trim()),note:rest.join('|').trim()};
    });
    dayClockWrite(index,'save',undefined,{title:read('Title'),category:read('Kind'),status:read('Status'),
      filled:Number(read('Fill')),segments:Number(read('Seg')),step_days:Number(read('Step')),description:read('Description'),
      visible_to_writer:dayEl('Visible').checked,milestones,on_complete:{arm_node_id:read('Node'),note:read('Note'),
        rumor_text:read('Rumor'),letter_from:read('Sender'),letter_text:read('Letter')}});
  };
}

async function openDayTick() {
  try {
    const s=await dayGet();
    if (s.draft) return showDayPreview(s.draft);
    if (!s.available) return toast('За текущую дату нет доступных изменений.');
    const plan=s.change;
    const opt=(key,label)=>`<label style="display:block;margin:10px 0"><input type="checkbox" id="dt${key}" style="width:auto"> ${label}</label>`;
    openModal(`<div class="card-head"><h3>🌅 Тик дня · ${esc(s.date_label)}</h3>${dayClose}</div>
      ${s.current_day!==s.target_day?`<p>Игра уже на ${esc(s.current_day)}. Обрабатываем по 31 дню за раз.</p>`:''}
      ${plan?.continuing?`<p>Осталось изменений · ${plan.items.length}. Сохранённые предложения откроются без повторной генерации.</p>`:`
      <p>Календарь, обязательства и часы рассчитываются локально. Каждый отмеченный ниже пункт вызовет модель один раз на весь период.</p>
      ${opt('Offscreen','События за кадром · до трёх')}
      ${opt('Letters','Входящая почта · до двух писем')}
      ${opt('Rumors','Новые монастырские слухи · до двух')}
      ${opt('RumorMutations',`Испорченный телефон · мутации слухов (кандидатов: ${Number(s.eligible_rumor_mutations||0)})`)}
      <details style="margin:15px 0"><summary style="cursor:pointer">Настроить шаги часов на этот период</summary>
      ${s.clocks.map((c,i)=>c.status!=='active'?'':`<label class="fld"><span>${esc(c.title)}</span>
        <select id="dtOverride${i}"><option value="">По расписанию</option><option value="0">Пропустить</option>
        <option value="1">Один шаг в последний день</option></select></label>`).join('')}</details>`}
      <p class="item-meta">Изменения попадут в память только после принятия.</p>
      <button class="btn primary" id="dtRun">${plan?.continuing?'Открыть остаток':'Собрать черновик'}</button>`);
    const btn=dayEl('Run');
    btn.onclick=async()=>{
      const overrides={};
      s.clocks.forEach((c,i)=>{const value=dayEl('Override'+i)?.value;if(value) overrides[c.id]=Number(value)});
      btn.disabled=true;
      try {
        const draft=await apiPost('/panel/api/day-tick/run',{target_day:s.target_day,expected_commit:s.commit_id,
          include_offscreen:!!dayEl('Offscreen')?.checked,include_letters:!!dayEl('Letters')?.checked,
          include_rumors:!!dayEl('Rumors')?.checked,
          include_rumor_mutations:!!dayEl('RumorMutations')?.checked,clock_overrides:overrides});
        if (btn.isConnected&&document.getElementById('modalBg').classList.contains('open')) showDayPreview(draft);
        else {toast('Черновик дня сохранён');await render()}
      } catch(e) {toast(e.message,true)} finally {btn.disabled=false}
    };
  } catch(e) {toast(e.message,true)}
}

function showDayPreview(d,manualSave=null) {
  const rows=d.items;
  const rowHtml=(r,i)=>{
    const text=r.kind==='tick'?`${r.title} · ${r.filled-1} → ${r.filled}/${r.segments}`:
      r.kind==='arm'?r.text:
      r.kind==='rumor_promote'?`${r.title} → ${r.circle_label||r.circle_id}`:
      r.sender||r.title||'';
    const editable=['letter','offscreen','rumor','rumor_mutate','rumor_promote'].includes(r.kind);
    const defaultChecked=r.default_selected!==undefined?!!r.default_selected:
      ['tick','arm','rumor_spread','rumor_expire'].includes(r.kind);
    const hintParts=[r.milestone,r.note,r.actors?.length?charNamesList(r.actors):'',r.location,r.visible_trace];
    if (r.kind==='rumor_spread' && r.text) hintParts.push(r.text);
    if (r.kind==='rumor_expire' && r.age_days!=null) hintParts.push(`Возраст: ${r.age_days} из ${r.fade_days} дн. · ${r.text||''}`);
    if (r.kind==='rumor_mutate' && r.original_text) hintParts.push(`Было: ${r.original_text}`);
    if (r.kind==='rumor' && r.circles?.length) hintParts.push(`Круги: ${r.circles.join(', ')}`);
    const hint=hintParts.filter(Boolean).join(' · ');
    const needs=r.requires.map(key=>rows.find(t=>t.id===key)).filter(Boolean);
    return `<div class="item-card"><label><input class="dtPick" data-index="${i}" style="width:auto" type="checkbox"
      ${defaultChecked?'checked':''}> <span class="badge accent">${dayKinds[r.kind]||r.kind}</span> <b>${esc(text)}</b></label>
      ${hint?`<div class="item-body">${esc(hint)}</div>`:''}
      ${needs.length?`<div class="item-meta">Зависит от · ${esc(needs.map(x=>x.title+' '+x.date).join(', '))}</div>`:''}
      ${editable?`<textarea id="dtText${i}" placeholder="Введи текст перед принятием" style="min-height:76px;margin-top:8px">${esc(r.text)}</textarea>`:''}</div>`;
  };
  const perDay=(d.days||[]).map(day=>{
    const changes=rows.map((r,i)=>r.date===day.date?rowHtml(r,i):'').join('');
    return changes||day.agenda.length||day.date===d.to_day?`<h3>${esc(day.date)}</h3>
      ${day.agenda.map(a=>`<p>${esc(a)}</p>`).join('')}${changes}`:'';
  }).join('');
  openModal(`<div class="card-head"><h3>${manualSave?'Заполнение часов':`🌅 Тик дня · ${esc(d.from_day)} → ${esc(d.to_day)}`}</h3>${dayClose}</div>
    ${(d.quest_notices||[]).length?`<div class="item-card" style="border-color:var(--accent)"><b>📜 Напоминания по квестам (${d.quest_notices.length})</b>${d.quest_notices.map(qn=>`<div class="item-meta" style="margin-top:4px;justify-content:space-between;align-items:center"><span><span class="badge ${qn.kind==='deadline_overdue'?'bad':(qn.kind==='deadline_today'?'warn':'accent')}">${esc(qn.title)}</span> ${esc(qn.message)}</span><button class="btn sm" onclick='closeModal();go("quests",{questId:${jsAttr(qn.quest_id)}})'>Открыть</button></div>`).join('')}</div>`:''}
    ${(d.commitments||[]).map(c=>`<div class="item-card"><span class="badge ${c.overdue?'warn':'accent'}">${c.overdue?'Просрочено':'Срок сегодня'} · ${esc(c.due)}</span>
      ${esc(charNamesList(c.promised_to))}<div class="item-body">${esc(c.text)}</div></div>`).join('')}
    ${manualSave?`<p>${esc(d.note)}</p><p>Часы завершатся. Отметь нужные последствия.</p>${rows.map(rowHtml).join('')}`:perDay}
    ${!rows.length?'<p>Изменений нет. Можно отметить период обработанным.</p>':''}
    ${!manualSave&&rows.length?`<p class="item-meta">Неотмеченные изменения останутся для следующего просмотра.</p>
    <label><input type="checkbox" id="dtFinish" style="width:auto"> Завершить период и пропустить всё неотмеченное</label>`:''}
    <div class="btn-row" style="margin-top:16px">
      <button class="btn primary" id="dtApply">${manualSave?'Завершить часы':rows.length?'Применить выбранное':'Завершить период'}</button>
      ${manualSave?'':'<button class="btn bad" id="dtDiscard">Отклонить черновик</button>'}
      <button class="btn" onclick="closeModal()">${manualSave?'Отмена':'Позже'}</button>
    </div>`,true);
  const picks=[...document.querySelectorAll('#modalBox .dtPick')];
  function toggle(i,value) {
    picks[i].checked=value;
    rows.forEach((r,j)=>{
      if ((value&&rows[i].requires.includes(r.id))||(!value&&r.requires.includes(rows[i].id))) toggle(j,value);
    });
  }
  picks.forEach((p,i)=>p.onchange=()=>toggle(i,p.checked));
  const submit=async op=>{
    const selected=[],edits={};
    picks.forEach((p,i)=>{
      if (!p.checked) return;
      selected.push(rows[i].id);
      if (dayEl('Text'+i)) edits[rows[i].id]=dayEl('Text'+i).value;
    });
    const finish=!!dayEl('Finish')?.checked;
    if (op==='apply'&&finish&&selected.length<rows.length&&!confirm('Пропустить оставшиеся изменения за этот период?')) return;
    const buttons=[dayEl('Apply'),dayEl('Discard')].filter(Boolean);
    buttons.forEach(b=>b.disabled=true);
    try {
      if (manualSave) return await manualSave({selected,edits});
      const result=await apiPost('/panel/api/day-tick/'+op,{job_id:d.job_id,expected_commit:d.commit_id,selected,edits,finish});
      closeModal();dayLater='';
      toast(op==='apply'?'Тик принят · #'+result.commit_id:'Черновик отклонён, память без изменений');
      await render();
    } catch(e) {toast(e.message,true)} finally {buttons.forEach(b=>b.disabled=false)}
  };
  dayEl('Apply').onclick=()=>submit('apply');
  if (!manualSave) dayEl('Discard').onclick=()=>submit('discard');
}
