/* ===================== 10. TRACE ===================== */
async function renderTraceView(app) {
  const data = await apiGet('/panel/api/trace?limit=20');
  const items = data.traces || [];
  traceChoices = items.map(it=>({id:it.call_id,seq:it.seq,available:!!it.trace?.sent_to_writer}));
  app.innerHTML = `
    <div class="card">
      <div class="card-head"><h2>Что ушло ведущему (последние ходы)</h2><button class="btn sm" onclick="render()">↻ Обновить</button></div>
      ${items.length ? items.map(it => {
        const tr = it.trace || {};
        const pct = tr.max_chars ? Math.min(100, Math.round((tr.total_chars || 0) * 100 / tr.max_chars)) : 0;
        const blocked = tr.blocked_hooks || [];
        return `
          <div class="item-card">
            <div class="item-top">
              <div><span class="badge accent">Ход #${it.seq}</span> <b>${esc(it.place_key || '—')}</b></div>
              <div class="btn-row">
                <span class="badge ${it.status==='ok'?'ok':'bad'}">${esc(it.status)}</span>
                ${tr.sent_to_writer?`<button class="btn sm" onclick='openTraceDiff(${jsAttr(it.call_id)})'>Сравнить с родителем</button>`:''}
                <button class="btn sm primary" onclick="openCallDetailModal('${esc(it.call_id)}')">📤 Открыть промпт</button>
              </div>
            </div>
            ${tr.total_chars ? `
              <div style="font-size:12.5px;color:var(--muted)">Контекст: <b>${tr.total_chars}</b> / ${tr.max_chars} симв. (${pct}%) · Эпизодов: ${tr.episodes_selected ?? 0}</div>
              ${traceBudget(tr)}
              ${tracePreflight(tr)}
              ${traceXray(tr)}
              ${loreTrace(tr)}
              ${keepsakeTrace(tr)}
              ${rumorsTrace(tr)}
              ${questsTrace(tr)}
              ${storyTrace(tr)}
              <div class="item-meta">
                <span>В фокусе: ${esc(charNamesList(tr.spotlight_focused || []))}</span>
                ${(tr.spotlight_background || []).length ? `<span>На фоне: ${esc(charNamesList(tr.spotlight_background))}</span>` : ''}
                ${(tr.mentioned_offscene || []).length ? `<span>Упомянуты вне сцены: <b>${esc(charNamesList(tr.mentioned_offscene))}</b></span>` : ''}
                ${(tr.trimmed_sections || []).length ? `<span style="color:var(--warn)">Сжато по бюджету: ${esc(tr.trimmed_sections.join(', '))}</span>` : ''}
              </div>
              ${blocked.length ? `<div style="margin-top:8px;font-size:12px;"><b>Отсеянные поводы:</b> ${blocked.map(b => `<span class="chip">${esc(charName(b.actor_id))}: ${esc(REASON_RU[b.reason] || b.reason)}</span>`).join('')}</div>` : ''}
            ` : '<div class="item-meta"><span>Импортированный ход (до Neon-трейсинга)</span></div>'}
          </div>`;
      }).join('') : '<div class="empty">Ходов пока нет</div>'}
    </div>
  `;
}

let traceChoices = [];
const traceLabels = {
  stable:'Постоянный блок', addresses:'Обращения к герою', ensemble:'Ансамбль', calendar:'Календарь', episodes:'Эпизоды',
  lore:'Лор', keepsakes:'Вещи и метки', knowledge:'Знания', recaps:'Итоги сцен', mentioned_offscene:'Вне сцены',
  protagonist_facts:'Факты героя', epistemic_boundary:'Граница знаний', world_clocks:'Часы мира', commitments:'Обещания',
  bonds:'Связи', reputation:'Репутация', offscreen:'За кадром', rumors:'Слухи', quests:'Квесты'
};

function traceBudget(tr) {
  const cache=tr.cache_stats || {};
  const parts={stable:tr.stable_chars, ...tr.section_chars};
  const colors=['#629ef8','#51c5ae','#f5b860','#bd91ff','#e489aa','#8ec66b'];
  const segments=Object.entries(parts).filter(([,n])=>n>0);
  const label=([k,n])=>(traceLabels[k] || k)+' · '+n.toLocaleString('ru-RU');
  const bar=tr.section_chars ? `
    <div style="display:flex;gap:1px;height:7px;overflow:hidden;border-radius:4px;margin:9px 0 6px">
      ${segments.map((p,i)=>`<span style="flex:${p[1]};background:${colors[i%colors.length]}" title="${esc(label(p))}"></span>`).join('')}
    </div>
    <div class="item-meta">${segments.map((p,i)=>`<span><b style="color:${colors[i%colors.length]}">●</b> ${esc(label(p))}</span>`).join('')}</div>`
    : `<div class="bar"><div style="width:${Math.min(100,100*(tr.total_chars||0)/(tr.max_chars||1))}%"></div></div>`;
  return bar+`<div class="item-meta" style="margin-bottom:10px">
    <span class="badge accent">${cache.cache_hit_pct==null?'Кэш · нет данных':`Кэш ${cache.cache_hit_pct}% · ${cache.cached_tokens} из ${cache.prompt_tokens}`}</span>
    ${cache.cache_write_tokens!=null?`<span>Записано в кэш · ${cache.cache_write_tokens}</span>`:''}
    ${cache.stable_same_as_prev!=null?`<span class="badge ${cache.stable_same_as_prev?'ok':'warn'}">Постоянный блок ${cache.stable_same_as_prev?'совпадает с родителем':'изменился'}</span>`:''}
    ${tr.stable_hash?`<code>${esc(tr.stable_hash)}</code>`:''}
  </div>`;
}

function tracePreflight(tr) {
  const pf = tr && tr.preflight;
  if (!pf) return '';
  const warns = pf.warnings || [];
  const badgeCls = pf.status === 'alert' ? 'danger' : (pf.status === 'warn' ? 'warn' : 'ok');
  const label = pf.status === 'alert'
    ? `🚨 Предполётный линтер: крит. замечаний (${warns.length})`
    : pf.status === 'warn'
      ? `⚠️ Предполётный линтер: замечаний ${warns.length}`
      : '🛫 Предполётный линтер: чисто';
  const ef = pf.epistemic_filtered || {};
  const meta = `Фактов героя: ${Number(pf.pc_facts_sent || 0)} · Эпизодов: ${Number(pf.episodes_sent || 0)} · Отфильтровано эпистемикой (знания/обяз./рекапы): ${Number(ef.knowledge||0)}/${Number(ef.commitments||0)}/${Number(ef.recaps||0)}`;
  if (!warns.length) {
    return `<div class="item-card" style="padding:8px 12px;margin:8px 0">
      <span class="badge ok">${label}</span>
      <span style="font-size:12px;color:var(--muted);margin-left:8px">${meta}</span>
    </div>`;
  }
  return `<details class="item-card" style="margin:8px 0" ${pf.status==='alert'?'open':''}>
    <summary style="cursor:pointer;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <span class="badge ${badgeCls}">${label}</span>
      <span style="font-size:12px;color:var(--muted)">${meta}</span>
    </summary>
    <div style="margin-top:8px;display:flex;flex-direction:column;gap:6px">
      ${warns.map(w => `
        <div style="padding:6px 8px;border-radius:6px;background:var(--bg);border-left:3px solid ${w.severity==='high'?'var(--bad)':w.severity==='medium'?'var(--warn)':'var(--accent)'};font-size:12.5px">
          <div><b>${esc(w.title || w.code)}</b></div>
          <div style="color:var(--muted);margin-top:2px">${esc(w.detail || '')}</div>
        </div>
      `).join('')}
    </div>
  </details>`;
}

function traceXray(tr) {
  const x = tr.episode_xray;
  if (!x) return '';
  const sel = tr.selector || {};
  const catalog = sel.candidate_ids;
  const ids = xs => xs?.length ? xs.map(i=>'#'+Number(i)).join(', ') : 'нет';
  const mode = {live:'активен',shadow:'тень, без влияния на баллы',off:'выключен'}[sel.mode] || 'нет данных';
  const groups = [['selected','Отобраны'],['runner_up','За чертой'],['cold_dropped','Остыли']];
  if (x.budget_dropped) groups.unshift(['budget_dropped','Сняты по бюджету']);
  return `<details class="item-card" style="margin:10px 0">
    <summary style="cursor:pointer;font-weight:600">🔬 Рентген отбора эпизодов</summary>
    <div class="item-meta">Доступно ${x.total_readable} · скрыто фильтрами ${x.total_epistemic_hidden} · отсечено по давности ${x.total_cold}</div>
    ${catalog ? `<div class="item-body">Подборщик · ${mode}${sel.fallback?' · ошибка, использован локальный поиск':''}${sel.skipped==='budget'?' · не хватило места для кандидатов':''}</div>
      ${catalog.length ? `<details class="item-meta"><summary>Кандидатов ${catalog.length} · ходов истории ${Number(sel.history_turns)} · ${Number(sel.input_chars).toLocaleString('ru-RU')} симв.</summary>${ids(catalog)}</details>
      <div class="item-meta">Выбор модели · ${ids(sel.picked_ids)}</div>` : ''}
      <div class="item-meta">Арбитр · ${tr.arbiter_called ? ids(tr.arbiter_episode_ids) : 'без вызова'}</div>
      <div class="item-meta">Писатель · ${ids(x.selected_ids)}</div>` : ''}
    <div class="subtabs" style="margin:12px 0">
      ${groups.map(([k,name],i)=>`<button class="subtab ${!i?'active':''}" onclick="showXrayGroup(this,${i})">${name} · ${x[k].length}</button>`).join('')}
    </div>
    ${groups.map(([k],i)=>`<div data-xray-group ${i?'hidden':''}>
      ${k==='selected' && x.selected_ids.length>x[k].length?`<p>Показаны первые ${x[k].length} из ${x.selected_ids.length}.</p>`:''}
      ${k==='cold_dropped'?'<p class="item-meta">До 6 ближайших к порогу 20%. Балл показан до отсечения.</p>':''}
      ${k==='budget_dropped'?'<p class="item-meta">Раздел целиком исключён из промпта.</p>':''}
      ${x[k].map(h=>`<div style="border-top:1px solid var(--border);padding:10px 0">
        <div class="btn-row">
          <b>${h.kind==='arc'?'Арка':'Эпизод'} #${esc(h.id)}</b> ${esc(h.date)}
          <span class="badge accent">${h.status==='pinned'?'📌 Закреплён':'Итог '+h.final_score}</span>
          ${h.important?'<span class="badge warn">⭐ Важное</span>':''}
          ${h.selector_boost?'<span class="badge purple">Селектор</span>':''}
          ${tr.arbiter_episode_ids?.includes(h.id)?'<span class="badge accent">Арбитр</span>':''}
          ${h.tied_to_topic?'<span class="badge ok">По теме</span>':''}
        </div>
        <div class="item-body" style="margin-top:5px">${esc(h.snippet)}</div>
        <div class="item-meta">
          <span>Слова +${h.lexical}</span><span>Имена +${h.name_bonus}</span>
          <span>Участники +${h.actor_overlap}</span><span>MiniLM ${Number(h.semantic.toFixed(3))}${h.selector_boost && h.selector_bonus == null?' → 1,5':''} × 4</span>
          ${h.topic_bonus ? `<span>Редкие слова +${h.topic_bonus}</span>` : ''}
          ${h.scene_bonus ? `<span>Сцена +${h.scene_bonus}</span>` : ''}
          ${h.selector_bonus ? `<span>Подборщик +${h.selector_bonus} после учёта давности</span>` : ''}
          <span>Тепло ${h.warmth==null?'—':(100*h.warmth).toFixed(1)+'%'}</span>
          ${h.status==='pinned'?'<span>Вне рейтинга</span>':''}
        </div>
        ${['runner_up','cold_dropped'].includes(k) && Number.isInteger(h.id)?`<div class="btn-row" style="margin-top:6px">
          <button class="btn sm" onclick="flagXray(this,${h.id},'pinned')">📌 Закрепить</button>
          ${h.important?'':`<button class="btn sm" onclick="flagXray(this,${h.id},'important')">⭐ Важное</button>`}
        </div>`:''}
      </div>`).join('') || '<p class="item-meta">Нет эпизодов в этой группе.</p>'}
    </div>`).join('')}
  </details>`;
}

function showXrayGroup(btn, idx) {
  const box=btn.closest('details');
  box.querySelectorAll('.subtab').forEach((el,i)=>el.classList.toggle('active',i===idx));
  box.querySelectorAll('[data-xray-group]').forEach((el,i)=>el.hidden=i!==idx);
}

// One fresh head per burst. Each write must use its predecessor's committed head.
let xrayWrites = Promise.resolve();
let pendingXrayWrites = 0;
function flagXray(btn, event_id, flag) {
  if (btn.disabled) return xrayWrites;
  btn.disabled=true;
  const first = pendingXrayWrites++ === 0;
  xrayWrites = xrayWrites.then(async previous => {
    const expected = first ? (await updateTopbar())?.active_commit : previous;
    if (!Number.isSafeInteger(expected)) throw new Error('Не удалось проверить точку памяти. Повтори попытку.');
    const result = await apiPost('/panel/api/episode/flag',{event_id,flag,value:true,expected_commit:expected});
    setTopbarCommit(result.commit_id);
    btn.textContent='✓ Для будущих ходов';
    return result.commit_id;
  }).catch(async e => {
    toast(e.message,true);
    btn.disabled=false;
    return (await updateTopbar())?.active_commit;
  }).finally(() => { pendingXrayWrites--; });
  return xrayWrites;
}

function diffLines(title, text) {
  if (!text) return '';
  const lines=text.split('\n').map(l=>`<span style="color:${l.startsWith('+')?'var(--ok)':l.startsWith('-')?'var(--bad)':'inherit'}">${esc(l)}</span>`);
  return `<details class="item-card"><summary style="cursor:pointer">${title}</summary>
    <pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:45vh;overflow:auto">${lines.join('\n')}</pre></details>`;
}

function diffCard(title, data, name) {
  if (!data) return `<div class="item-meta">${title} · в старой записи нет этих данных</div>`;
  const lines=[['added','+','ok'],['removed','−','bad'],['changed','↻','warn']].map(([key,icon,color])=>
    (data[key]||[]).map(v=>`<div style="margin:4px 0;color:var(--${color})">${icon} ${esc(name(v))}</div>`).join('')
  ).join('');
  const moves=(data.shifted||[]).map(v=>`<div>↔ ${esc(charName(v.id))} · ${v.to==='focused'?'в фокус':'на фон'}</div>`).join('');
  return `<div class="item-card"><b>${title}</b> <span class="badge">Общих · ${data.kept_count}</span>${lines+ moves || '<div class="item-meta">Состав прежний</div>'}</div>`;
}

async function openTraceDiff(b,a='') {
  openModal(`<div class="card-head"><h3>Сравнение контекста</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>С каким ходом сравнить</span><select id="diffBase"><option value="">По истории · родитель хода</option></select></label>
    <div id="diffContent">Загрузка…</div>`,true);
  const box=document.getElementById('diffContent'), select=document.getElementById('diffBase');
  try {
    if (!traceChoices.length || !traceChoices.some(x=>x.id===b)) {
      const r=await apiGet('/panel/api/trace?limit=20');
      traceChoices=r.traces.map(it=>({id:it.call_id,seq:it.seq,available:!!it.trace?.sent_to_writer}));
    }
    for (const it of traceChoices) if (it.id!==b && it.available) select.add(new Option('Ход #'+it.seq,it.id));
    select.value=a;
    select.onchange=()=>openTraceDiff(b,select.value);
    const d=await apiGet('/panel/api/trace/diff?'+new URLSearchParams({a,b}));
    const deltas=Object.entries(d.section_deltas||{}).filter(([,v])=>v).map(([k,v])=>
      `<span class="chip">${esc(traceLabels[k]||k)} ${v>0?'+':''}${v}</span>`).join('');
    box.innerHTML=`<div class="btn-row" style="margin-bottom:12px">
        <b>#${d.a.seq} → #${d.b.seq}</b><span class="badge">${d.is_parent?'По истории':'Ручное сравнение'}</span>
        ${d.is_parent && d.b.gap?`<span class="badge warn">Пропущено ходов · ${d.b.gap}</span>`:''}
        <span class="badge ${d.stable_changed?'warn':'ok'}">Постоянный блок ${d.stable_changed?'изменился':'совпадает'}</span>
      </div>
      <div style="margin-bottom:12px">${d.section_deltas?(deltas||'Объём разделов прежний'):'Для старых ходов нет разбивки по разделам'}</div>
      ${diffCard('Состав сцены',d.roster_diff,charName)}
      ${diffCard('Эпизоды',d.episodes_diff,v=>'#'+v.id+' '+v.snippet)}
      ${diffCard('Лор',d.lore_diff,v=>v.title+' · '+(v.secret_included?'с тайной':'открытый слой'))}
      ${diffCard('Вещи и метки',d.keepsakes_diff,ksTraceLabel)}
      ${diffCard('Слухи мира',d.rumors_diff,rmTraceLabel)}
      ${diffCard('Квесты',d.quests_diff,v=>v.title+(v.triggered_clues_count?' · улик: '+v.triggered_clues_count:''))}
      ${diffCard('Поводы',d.hooks_diff,String)}
      ${diffLines('Изменения постоянного блока',d.stable_diff)}
      ${diffLines('Изменения контекста хода',d.turn_block_diff)}`;
  } catch(e) { box.textContent=e.message; }
}
