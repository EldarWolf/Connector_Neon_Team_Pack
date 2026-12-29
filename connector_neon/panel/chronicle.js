/* Read-only. The review selection, model inputs and campaign state never enter this export. */
async function nextChroniclePage(cursor, stillOpen, onSkip) {
  while (stillOpen()) {
    const data=await apiGet('/panel/api/chronicle'+(cursor==null?'':'?before='+cursor));
    if (!stillOpen()) return null;
    if (data.before!=null && cursor!=null && data.before>=cursor) throw new Error('Не удалось перейти к более ранним ходам.');
    if (data.turns.length || data.before==null) return data;
    cursor=data.before;
    onSkip();
  }
  return null;
}

async function openChronicle() {
  openModal(`
    <div class="card-head"><h3>Отрывок хроники</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <p>Только текст подтверждённых ходов, включая ручные правки. Отменённые и неподтверждённые версии пропущены.</p>
    <div class="btn-row" style="margin-bottom:10px">
      <button class="btn sm" id="chronOlder">Загрузить предыдущие ходы</button>
      <span class="item-meta" id="chronCount"></span>
    </div>
    <div class="two-col">
      <label class="fld"><span>С хода</span><select style="min-width:0;width:100%" id="chronFrom"></select></label>
      <label class="fld"><span>По ход включительно</span><select style="min-width:0;width:100%" id="chronTo"></select></label>
    </div>
    <label class="fld"><span>Название главы, если нужно</span><input id="chronTitle" maxlength="160" placeholder="Без названия"></label>
    <div class="item-meta" id="chronStats" style="margin-bottom:8px"></div>
    <textarea id="chronPreview" readonly style="width:100%;height:34vh;line-height:1.55;font-family:Georgia,serif;font-size:16px"></textarea>
    <div class="btn-row" style="margin-top:12px">
      <button class="btn primary" id="chronCopy" disabled>Скопировать текст</button>
      <button class="btn" id="chronSave" disabled>Скачать .md</button>
    </div>`,true);
  const el=id=>document.getElementById('chron'+id);
  const from=el('From'), to=el('To'), heading=el('Title'), preview=el('Preview');
  const stats=el('Stats'), count=el('Count'), older=el('Older'), copy=el('Copy'), save=el('Save');
  let turns=[], before=null;

  function redraw() {
    const chosen=turns.filter(t=>t.seq>=Number(from.value) && t.seq<=Number(to.value));
    const pieces=[];
    if (heading.value.trim()) pieces.push('# '+heading.value.trim());
    let lastDay='';
    for (const t of chosen) {
      const day=t.game_clock.slice(0,10);
      if (day && day!==lastDay) pieces.push('## '+day);
      if (lastDay && !day) pieces.push('## Без даты');
      lastDay=day;
      pieces.push(t.story);
    }
    preview.value=chosen.length ? pieces.join('\n\n') : '';
    preview.scrollTop=0;
    stats.textContent=chosen.length
      ? 'Ходов · '+chosen.length+'   /   с ручной правкой · '+chosen.filter(t=>t.edited).length+'   /   знаков · '+preview.value.length.toLocaleString('ru')
      : 'Нет подтверждённых ходов в этом диапазоне.';
    copy.disabled=save.disabled=!chosen.length;
  }

  async function loadPage() {
    older.disabled=true;
    count.textContent='Загрузка…';
    try {
      const data=await nextChroniclePage(before,
        ()=>older.isConnected && older.closest('.modal-bg.open'),
        ()=>{ count.textContent='Ищу более ранние подтверждённые ходы…'; });
      if (!data) return;
      const first=from.value, last=to.value;
      turns=[...data.turns.reverse(),...turns];
      before=data.before;
      for (const sel of [from,to]) {
        sel.replaceChildren();
        for (const t of turns) sel.add(new Option('#'+t.seq+' · '+(t.game_clock || 'без даты')+' · '+t.place_key,t.seq));
      }
      from.value=first || String(turns.at(-3)?.seq ?? turns[0]?.seq ?? '');
      to.value=last || String(turns.at(-1)?.seq ?? '');
      older.hidden=before==null;
      count.textContent='Загружено ходов · '+turns.length+(data.turns.length?'':' · Больше подтверждённых ходов нет');
      redraw();
    } catch (e) { count.textContent=e.message; }
    finally { older.disabled=false; }
  }

  from.onchange=()=>{if (+from.value>+to.value) to.value=from.value; redraw();};
  to.onchange=()=>{if (+to.value<+from.value) from.value=to.value; redraw();};
  heading.oninput=redraw;
  older.onclick=loadPage;
  copy.onclick=async()=>{
    try { await navigator.clipboard.writeText(preview.value); toast('Отрывок скопирован'); }
    catch { preview.focus(); preview.select(); toast('Текст выделен. Нажми Ctrl+C.'); }
  };
  save.onclick=()=>{
    const url=URL.createObjectURL(new Blob([preview.value+'\n'],{type:'text/markdown;charset=utf-8'}));
    const link=document.createElement('a');
    link.download='chronicle-'+from.value+'-'+to.value+'.md';
    link.href=url;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  };
  await loadPage();
}
