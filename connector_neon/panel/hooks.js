/* ===================== 6. HOOKS & COMMITMENTS ===================== */
function renderHookItem(h) {
  const [stLbl, stCls] = STATUS_RU[h.status] || [h.status || 'active', ''];
  const bodyTxt = h.text || h.intent || h.what || '';
  return `
    <div class="item-card">
      <div class="item-top">
        <div>
          <span class="badge ${stCls}">${esc(stLbl)}</span>
          <span class="badge accent" style="cursor:pointer" onclick="go('characters',{charId:'${esc(h.actor_id||'')}'})">${esc(charName(h.actor_id))}</span>
          <span class="item-title" style="margin-left:6px">${esc(h.title || h.id)}</span>
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick='openHookModal(${jsAttr(h.actor_id||"")}, ${jsAttr(h)})'>✏️ Править</button>
          ${h.status !== 'resolved' ? `<button class="btn sm ok" onclick="hookAction('${esc(h.id)}','resolve')">✓ Закрыть</button>` : ''}
          ${h.status !== 'suppressed' ? `<button class="btn sm warn" onclick="hookAction('${esc(h.id)}','suppress')">⏸ Приглушить</button>` : ''}
          ${h.status !== 'active' ? `<button class="btn sm" onclick="hookAction('${esc(h.id)}','activate')">↻ Активировать</button>` : ''}
          <button class="btn sm bad" title="Удалить повод" onclick="deleteHook('${esc(h.id)}')">🗑️</button>
        </div>
      </div>
      <div class="item-body">${esc(bodyTxt)}</div>
      <div class="item-meta">
        <span>Касаний: ${h.touch_count ?? 0} / ${h.max_touches ?? 2}</span>
        <span>Cooldown: ${h.cooldown_turns ?? 6} ходов · ${h.cooldown_days ?? 1} дн.</span>
        ${h.created_day ? `<span>📅 Создан: ${esc(h.created_day)}</span>` : ''}
        ${h.expires_day ? `<span>⏳ До: ${esc(h.expires_day)}</span>` : ''}
        ${h.suppressed_reason ? `<span>Причина: ${esc(h.suppressed_reason)}</span>` : ''}
      </div>
    </div>`;
}
async function hookAction(hookId, action) {
  try {
    await apiPost('/panel/api/hooks/action', { hook_id: hookId, action });
    toast('Статус повода обновлён');
    const stMap = { resolve: 'resolved', suppress: 'suppressed', activate: 'active' };
    if (window._allHooks && currentView === 'hooks' && hooksSubtab === 'hooks') {
      const it = window._allHooks.find(h => h.id === hookId);
      if (it && stMap[action]) it.status = stMap[action];
      drawHooks();
      updateTopbar();
    } else { render(); }
  } catch (e) { toast(e.message, true); }
}
async function deleteHook(hookId) {
  try {
    await apiPost('/panel/api/hook/delete', { id: hookId });
    toast('Повод удалён');
    if (window._allHooks && currentView === 'hooks' && hooksSubtab === 'hooks') {
      window._allHooks = window._allHooks.filter(h => h.id !== hookId);
      drawHooks();
      updateTopbar();
    } else { render(); }
  } catch (e) { toast(e.message, true); }
}

function openHookModal(defaultActor='', existing={}) {
  const actor = existing.actor_id || defaultActor || '';
  const bodyTxt = existing.text || existing.intent || existing.what || '';
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править повод NPC' : 'Новый повод / инициатива NPC'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Персонаж</span>${charPickerHtml('hkActor', { multi: false, selected: actor ? [actor] : [] })}</label>
    <div class="two-col">
      <label class="fld"><span>Тип</span><select id="hkKind"><option value="initiative" ${(existing.kind||'initiative')==='initiative'?'selected':''}>Инициатива</option><option value="goal" ${existing.kind==='goal'?'selected':''}>Цель NPC</option><option value="topic" ${existing.kind==='topic'?'selected':''}>Тема разговора</option><option value="support" ${existing.kind==='support'?'selected':''}>Разговор / Support</option><option value="conflict" ${existing.kind==='conflict'?'selected':''}>Конфликт / Разбор</option><option value="urgent" ${existing.kind==='urgent'?'selected':''}>Срочное</option></select></label>
      <label class="fld"><span>Короткое название</span><input type="text" id="hkTitle" value="${esc(existing.title || '')}" placeholder="Например: Приглашение на тренировку"></label>
    </div>
    <label class="fld"><span>Суть повода</span><textarea id="hkText">${esc(bodyTxt)}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Cooldown (ходов)</span><input type="number" id="hkCt" value="${Number(existing.cooldown_turns ?? 6)}"></label>
      <label class="fld"><span>Лимит касаний</span><input type="number" id="hkMax" value="${Number(existing.max_touches ?? 2)}"></label>
    </div>
    <div class="btn-row"><button class="btn primary" onclick="saveHookForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('hkActor');
}
async function saveHookForm(existingId='') {
  try {
    await apiPost('/panel/api/hook/save', {
      id: existingId || undefined,
      actor_id: cpVal('hkActor'),
      kind: document.getElementById('hkKind').value,
      title: document.getElementById('hkTitle').value,
      text: document.getElementById('hkText').value,
      cooldown_turns: Number(document.getElementById('hkCt').value || 6),
      max_touches: Number(document.getElementById('hkMax').value || 2),
    });
    closeModal(); toast(existingId ? 'Повод обновлён' : 'Повод создан'); render();
  } catch (e) { toast(e.message, true); }
}

async function renderHooksView(app) {
  app.innerHTML = `
    <div class="subtabs">
      <button class="subtab ${hooksSubtab==='hooks'?'active':''}" onclick="hooksSubtab='hooks';render()">🎯 Поводы NPC</button>
      <button class="subtab ${hooksSubtab==='commitments'?'active':''}" onclick="hooksSubtab='commitments';render()">📌 Обязательства и обещания</button>
      <button class="subtab ${hooksSubtab==='conflicts'?'active':''}" onclick="hooksSubtab='conflicts';render()">⚡ Конфликты и трения</button>
    </div>
    <div id="hooksContent">Загрузка…</div>
  `;
  const box = document.getElementById('hooksContent');
  if (hooksSubtab === 'hooks') {
    const data = await apiGet('/panel/api/memory/hooks');
    window._allHooks = Object.entries(data.hooks || {}).map(([id, h]) => ({ ...h, id }));
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div class="btn-row">
            ${[['active','Активные'],['resolved','Закрытые'],['suppressed','Приглушённые'],['all','Все ('+window._allHooks.length+')']].map(([k,l]) =>
              `<button class="btn sm ${hooksFilter===k?'primary':''}" onclick="hooksFilter='${k}';render()">${l}</button>`
            ).join('')}
          </div>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('hooks')">✨ Предложить поводы</button>
            <button class="btn primary sm" onclick="openHookModal()">+ Новый повод</button>
          </div>
        </div>
        <div class="btn-row" style="margin-bottom:12px">
          <input type="text" id="hkSearch" value="${esc(uiFilters.hkSearch)}" placeholder="Поиск по поводам…" style="max-width:280px" oninput="uiFilters.hkSearch=this.value;drawHooks()">
          <select id="hkWhoSel" style="max-width:220px" onchange="hooksActorFilter=this.value;drawHooks()">
            <option value="">Все персонажи</option>
            ${(cache.chars || []).map(c => `<option value="${esc(c.id)}" ${hooksActorFilter===c.id?'selected':''}>${esc(c.name)}</option>`).join('')}
          </select>
        </div>
        <div id="hkList"></div>
      </div>`;
    drawHooks();
  } else if (hooksSubtab === 'conflicts') {
    const data = await apiGet('/panel/api/conflicts');
    window._allConflicts = data.conflicts || [];
    window._conflictCommit = data.commit_id;
    const actCnt = window._allConflicts.filter(c => (c.effective_status || c.status) === 'active').length;
    const hotCnt = window._allConflicts.filter(c => (c.effective_status || c.status) === 'active' && c.severity === 'hot').length;
    const coolCnt = window._allConflicts.filter(c => (c.effective_status || c.status) === 'cooling').length;
    const resCnt = window._allConflicts.filter(c => (c.effective_status || c.status) === 'resolved').length;
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div class="btn-row">
            ${[['active','Активные ('+actCnt+')'],['hot','🔥 Горячие ('+hotCnt+')'],['cooling','Остывают ('+coolCnt+')'],['resolved','Помирились ('+resCnt+')'],['all','Все ('+window._allConflicts.length+')']].map(([k,l]) =>
              `<button class="btn sm ${cflFilter===k?'primary':''}" onclick="cflFilter='${k}';render()">${l}</button>`
            ).join('')}
          </div>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('conflicts')">✨ Предложить конфликты</button>
            <button class="btn primary sm" onclick="openConflictModal()">+ Новый конфликт</button>
          </div>
        </div>
        <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
          Трение остывает за 6 игровых дней, ссора и горячий конфликт за 10. У сюжетных конфликтов таймер можно отключить.
          Пока ссора или горячий конфликт активны, бытовые разговоры между этими двумя на паузе.
          Для примирения нужно твоё подтверждение.
        </div>
        <div class="btn-row" style="margin-bottom:12px">
          <input type="text" id="cflSearch" placeholder="Поиск по конфликтам и триггерам…" style="max-width:280px" oninput="drawConflicts()">
          <select id="cflWhoSel" style="max-width:220px" onchange="cflActorFilter=this.value;drawConflicts()">
            <option value="">Все персонажи</option>
            <option value="${esc(PROTAGONIST_ID)}" ${cflActorFilter===PROTAGONIST_ID?'selected':''}>${esc(PROTAGONIST_NAME)} (PC)</option>
            ${(cache.chars || []).map(c => `<option value="${esc(c.id)}" ${cflActorFilter===c.id?'selected':''}>${esc(c.name)}</option>`).join('')}
          </select>
        </div>
        <div id="cflList"></div>
      </div>`;
    drawConflicts();
  } else {
    const data = await apiGet('/panel/api/memory/commitments');
    window._allCommitments = Object.entries((data.commitments || {}).items || {}).map(([id, v]) => ({ ...v, id }));
    const openCnt = window._allCommitments.filter(c => !['completed','played','cancelled','expired'].includes((c.status||'open').toLowerCase())).length;
    const doneCnt = window._allCommitments.filter(c => ['completed','played'].includes((c.status||'').toLowerCase())).length;
    const cancCnt = window._allCommitments.filter(c => ['cancelled','expired'].includes((c.status||'').toLowerCase())).length;
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div class="btn-row">
            ${[['open','Активные ('+openCnt+')'],['done','Выполненные ('+doneCnt+')'],['cancelled','Отменённые ('+cancCnt+')'],['all','Все ('+window._allCommitments.length+')']].map(([k,l]) =>
              `<button class="btn sm ${cmFilter===k?'primary':''}" onclick="cmFilter='${k}';render()">${l}</button>`
            ).join('')}
          </div>
          <button class="btn primary sm" onclick="openCommitmentModal()">+ Новое обязательство</button>
        </div>
        <div class="btn-row" style="margin-bottom:12px">
          <input type="text" id="cmSearch" value="${esc(uiFilters.cmSearch)}" placeholder="Поиск по обещаниям…" style="max-width:260px" oninput="uiFilters.cmSearch=this.value;drawCommitments()">
          <select id="cmWhoSel" style="max-width:210px" onchange="cmActorFilter=this.value;drawCommitments()">
            <option value="">Все персонажи</option>
            ${(cache.chars || []).map(c => `<option value="${esc(c.id)}" ${cmActorFilter===c.id?'selected':''}>${esc(c.name)}</option>`).join('')}
          </select>
          <select id="cmSortSel" style="max-width:190px" onchange="cmSort=this.value;drawCommitments()">
            <option value="due" ${cmSort==='due'?'selected':''}>Сортировка: по сроку</option>
            <option value="newest" ${cmSort==='newest'?'selected':''}>Сортировка: сначала новые</option>
            <option value="status" ${cmSort==='status'?'selected':''}>Сортировка: по статусу</option>
          </select>
        </div>
        <div id="cmList"></div>
      </div>`;
    drawCommitments();
  }
}

function drawHooks() {
  const q = (document.getElementById('hkSearch')?.value || '').trim().toLowerCase();
  const filtered = (window._allHooks || []).filter(h => {
    if (hooksFilter !== 'all') {
      if (hooksFilter === 'active' && !(h.status === 'active' || h.status === 'touched')) return false;
      if (hooksFilter !== 'active' && h.status !== hooksFilter) return false;
    }
    if (hooksActorFilter && h.actor_id !== hooksActorFilter) return false;
    if (q && !(h.title||'').toLowerCase().includes(q) && !(h.text||'').toLowerCase().includes(q) && !charName(h.actor_id).toLowerCase().includes(q)) return false;
    return true;
  });
  document.getElementById('hkList').innerHTML = filtered.length ? filtered.slice(0, 100).map(renderHookItem).join('') : '<div class="empty">В этом фильтре поводов нет</div>';
}

function drawCommitments() {
  const q = (document.getElementById('cmSearch')?.value || '').trim().toLowerCase();
  const items = (window._allCommitments || []).filter(cm => {
    const st = (cm.status || 'open').toLowerCase();
    if (cmFilter === 'open' && ['completed','played','cancelled','expired'].includes(st)) return false;
    if (cmFilter === 'done' && !['completed','played'].includes(st)) return false;
    if (cmFilter === 'cancelled' && !['cancelled','expired'].includes(st)) return false;
    const whoList = cm.promised_to || cm.who || [];
    if (cmActorFilter && !whoList.includes(cmActorFilter)) return false;
    const body = cm.text || cm.summary || cm.reminder || cm.what || cm.deed || '';
    const title = cm.title || '';
    return !q || body.toLowerCase().includes(q) || title.toLowerCase().includes(q) || charNamesList(whoList).toLowerCase().includes(q);
  }).slice();

  items.sort((a, b) => {
    if (cmSort === 'due') {
      const da = a.due || a.comes || a.deadline || '9999-99-99';
      const db = b.due || b.comes || b.deadline || '9999-99-99';
      return String(da).localeCompare(String(db));
    }
    if (cmSort === 'newest') {
      return String(b.updated_at || b.created_at || b.id).localeCompare(String(a.updated_at || a.created_at || a.id));
    }
    return String(a.status || 'open').localeCompare(String(b.status || 'open'));
  });

  document.getElementById('cmList').innerHTML = items.length ? items.map(cm => {
    const title = cm.title || (cm.kind === 'boomerang' ? 'Отложенное последствие' : 'Обязательство');
    const body = cm.text || cm.summary || cm.reminder || cm.what || cm.deed || '';
    const who = charNamesList(cm.promised_to || cm.who || []);
    const due = cm.due || cm.comes || cm.deadline || '';
    const isDone = cm.status === 'completed' || cm.status === 'played';
    const isCanc = cm.status === 'cancelled' || cm.status === 'expired';
    return `
    <div class="item-card">
      <div class="item-top">
        <div>
          <span class="badge ${isDone?'ok':(isCanc?'bad':'warn')}">${esc(isDone ? 'Выполнено' : (isCanc ? 'Отменено' : 'Активно'))}</span>
          <span class="badge accent">${esc(cm.kind === 'boomerang' ? 'Бумеранг' : 'Обещание')}</span>
          <span class="item-title" style="margin-left:6px">${esc(title)}</span>
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick='openCommitmentModal(${jsAttr(cm)})'>✏️ Править</button>
          <button class="btn sm ${isDone?'':'ok'}" onclick="toggleCommitment('${esc(cm.id)}','${isDone?'open':'completed'}')">
            ${isDone ? '↻ Открыть снова' : '✓ Выполнено'}
          </button>
          ${!isCanc ? `<button class="btn sm bad" onclick="toggleCommitment('${esc(cm.id)}','cancelled')">✕ Отменить</button>` : ''}
        </div>
      </div>
      <div class="item-body">${esc(body)}</div>
      <div class="item-meta">
        ${who !== '—' ? `<span>Участники: ${esc(who)}</span>` : ''}
        ${(cm.date || cm.game_date || cm.created_day) ? `<span>📅 От: ${esc(cm.date || cm.game_date || cm.created_day)}</span>` : ''}
        ${due ? `<span>⏰ Срок: ${esc(due)}</span>` : ''}
        ${isDone && cm.completed_day ? `<span>✓ Закрыто: ${esc(cm.completed_day)}</span>` : ''}
        ${cm.linked_event_id ? `<span>Связано с эпизодом #${cm.linked_event_id}</span>` : ''}
      </div>
    </div>`;
  }).join('') : '<div class="empty">В этом фильтре обязательств нет</div>';
}

function openCommitmentModal(existing={}) {
  const body = existing.text || existing.summary || existing.reminder || existing.what || existing.deed || '';
  const due = existing.due || existing.comes || existing.deadline || '';
  const created = existing.date || existing.game_date || existing.created_day || '';
  const who = existing.promised_to || existing.who || [];
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править обязательство' : 'Новое обязательство'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Название (необязательно)</span><input type="text" id="cmTitle" value="${esc(existing.title || '')}"></label>
      <label class="fld"><span>Тип</span><select id="cmKind"><option value="promise" ${(existing.kind||'promise')==='promise'?'selected':''}>Обещание</option><option value="boomerang" ${existing.kind==='boomerang'?'selected':''}>Бумеранг / последствие</option></select></label>
    </div>
    <label class="fld"><span>Что обещано / что должно произойти</span><textarea id="cmText">${esc(body)}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Дата создания (YYYY-MM-DD)</span><input type="text" id="cmDate" value="${esc(created)}" placeholder="1180-06-01"></label>
      <label class="fld"><span>Срок (YYYY-MM-DD)</span><input type="text" id="cmDead" value="${esc(due)}" placeholder="1180-06-05"></label>
    </div>
    <label class="fld"><span>Статус</span><select id="cmSt"><option value="open" ${(existing.status||'open')==='open'?'selected':''}>Открыто</option><option value="completed" ${existing.status==='completed'||existing.status==='played'?'selected':''}>Выполнено</option><option value="cancelled" ${existing.status==='cancelled'?'selected':''}>Отменено</option></select></label>
    <label class="fld"><span>Участники</span>${charPickerHtml('cmWho', { multi: true, selected: who })}</label>
    <div class="btn-row"><button class="btn primary" onclick="saveCommitmentForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('cmWho');
}
async function saveCommitmentForm(existingId='') {
  try {
    await apiPost('/panel/api/commitment/save', {
      id: existingId || undefined,
      title: document.getElementById('cmTitle').value,
      kind: document.getElementById('cmKind').value,
      text: document.getElementById('cmText').value,
      date: document.getElementById('cmDate').value,
      due: document.getElementById('cmDead').value,
      status: document.getElementById('cmSt').value,
      promised_to: cpVal('cmWho'),
    });
    closeModal(); toast(existingId ? 'Обязательство обновлено' : 'Обязательство добавлено'); render();
  } catch (e) { toast(e.message, true); }
}
async function toggleCommitment(id, status) {
  try {
    await apiPost('/panel/api/commitment/save', { id, status });
    toast('Статус обновлён');
    if (window._allCommitments) {
      const it = window._allCommitments.find(c => c.id === id);
      if (it) it.status = status;
      drawCommitments();
      updateTopbar();
    } else { render(); }
  } catch (e) { toast(e.message, true); }
}

function drawConflicts() {
  const wrap = document.getElementById('cflList');
  if (!wrap) return;
  const q = (document.getElementById('cflSearch')?.value || '').trim().toLowerCase();
  const who = document.getElementById('cflWhoSel')?.value || cflActorFilter || '';
  const items = (window._allConflicts || []).filter(c => {
    const est = c.effective_status || c.status || 'active';
    if (cflFilter === 'hot' ? est !== 'active' || c.severity !== 'hot' : cflFilter !== 'all' && est !== cflFilter) return false;
    if (who && c.actor_a !== who && c.actor_b !== who) return false;
    if (q) {
      const blob = [c.summary, c.trigger, charName(c.actor_a), charName(c.actor_b)].join(' ').toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });
  const sevMeta = {
    hot: ['🔥 Горячий', 'bad'],
    rift: ['⚡ Ссора', 'bad'],
    tension: ['🧊 Трение', 'warn'],
  };
  const stMeta = {
    active: ['Активен', 'ok'],
    cooling: ['Остывает', 'warn'],
    resolved: ['Помирились', ''],
  };
  wrap.innerHTML = items.length ? items.map(c => {
    const sm = sevMeta[c.severity] || sevMeta.tension;
    const est = c.effective_status || c.status || 'active';
    const stm = stMeta[est] || stMeta.active;
    return `
      <div class="item-card" style="${est==='active' && c.severity==='hot' ? 'border-color:var(--bad)' : ''}">
        <div class="item-top">
          <div>
            <span class="badge ${sm[1]}">${sm[0]}</span>
            <span class="badge accent" style="margin-left:4px">${esc(charName(c.actor_a))}</span>
            <span style="margin:0 4px">↔</span>
            <span class="badge purple">${esc(charName(c.actor_b))}</span>
            <span class="badge ${stm[1]}" style="margin-left:4px">${stm[0]}</span>
            ${c.persistent ? '<span class="badge purple">Без автоохлаждения</span>' : ''}
          </div>
          <div class="btn-row">
            ${est==='active'?`<button class="btn sm" onclick='quickConflictUpdate(${jsAttr(c)}, {status:"cooling"})'>Остудить</button>`:''}
            ${est==='cooling'?`<button class="btn sm" onclick='quickConflictUpdate(${jsAttr(c)}, {status:"active"})'>↺ Возобновить</button>`:''}
            ${est !== 'resolved' && c.severity !== 'hot' ? `<button class="btn sm" title="Обострить до горячего" onclick='quickConflictUpdate(${jsAttr(c)}, {severity:"hot",status:"active"})'>🔥 Горячий</button>` : ''}
            ${est !== 'resolved' ? `<button class="btn sm" title="Помирились / закрыть" onclick='quickConflictUpdate(${jsAttr(c)}, {status:"resolved"})'>🤝 Помирились</button>` : `<button class="btn sm" onclick='quickConflictUpdate(${jsAttr(c)}, {status:"active"})'>↺ Возобновить</button>`}
            <button class="btn sm" title="Править" onclick='openConflictModal(${jsAttr(c)})'>✏️</button>
            <button class="btn sm danger" title="Удалить" onclick='deleteConflict(${jsAttr(c.id)})'>🗑️</button>
          </div>
        </div>
        <div class="item-body" style="font-size:13px">${esc(c.summary || '')}</div>
        <div class="item-meta">
          ${c.trigger ? `<span>🔥 Триггер: ${esc(c.trigger)}</span>` : ''}
          ${c.opened_on ? `<span>📅 Открыт: ${esc(c.opened_on)}</span>` : ''}
          ${c.last_touched_on && c.last_touched_on !== c.opened_on ? `<span>Обновлён: ${esc(c.last_touched_on)}</span>` : ''}
          ${est==='active' && c.idle_days!=null && c.cool_after_days!=null ? `<span>До охлаждения · ${c.cool_after_days-c.idle_days} дн.</span>` : ''}
          ${c.auto_cooled ? `<span>Остыл за давностью · ${c.idle_days} дн. без изменений</span>` : ''}
          ${c.evidence ? `<span>«${esc(c.evidence)}»</span>` : ''}
        </div>
      </div>`;
  }).join('') : '<div class="empty">Конфликтов по текущему фильтру нет — добавь вручную или нажми «✨ Предложить конфликты»</div>';
}

function openConflictModal(existing={}) {
  const c = existing;
  openModal(`
    <div class="card-head"><h3>${c.id ? '✏️ Править конфликт' : '+ Новый конфликт / трение'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <div class="fld"><span>Сторона A</span>${charPickerHtml('cflA', { multi: false, includeProtagonist: true, selected: c.actor_a ? [c.actor_a] : [] })}</div>
      <div class="fld"><span>Сторона B</span>${charPickerHtml('cflB', { multi: false, includeProtagonist: true, selected: c.actor_b ? [c.actor_b] : [] })}</div>
    </div>
    <div class="two-col" style="margin-top:8px">
      <label class="fld"><span>Острота</span>
        <select id="cflSev">
          <option value="tension" ${(c.severity||'tension')==='tension'?'selected':''}>🧊 Трение (холодок, 6 дн. до остывания)</option>
          <option value="rift" ${c.severity==='rift'?'selected':''}>⚡ Ссора / разрыв (глушит бытовые поводы пары, 10 дн.)</option>
          <option value="hot" ${c.severity==='hot'?'selected':''}>🔥 Горячий конфликт (могут сцепиться на глазах игрока!)</option>
        </select>
      </label>
      <label class="fld"><span>Сохранённый статус</span>
        <select id="cflSt">
          <option value="active" ${(c.status||'active')==='active'?'selected':''}>Активен</option>
          <option value="cooling" ${c.status==='cooling'?'selected':''}>Остывает</option>
          <option value="resolved" ${c.status==='resolved'?'selected':''}>Помирились / закрыт</option>
        </select>
      </label>
    </div>
    ${c.auto_cooled ? '<p class="item-meta">Сейчас конфликт остыл по таймеру. Если отключить таймер, он снова станет активным.</p>' : ''}
    <label style="display:flex;align-items:center;gap:8px;margin:10px 0">
      <input type="checkbox" id="cflPersistent" style="width:auto" ${c.persistent?'checked':''}>
      Не остужать автоматически
    </label>
    <label class="fld"><span>Суть конфликта / трения</span><textarea id="cflSum" style="min-height:80px" placeholder="Например: Байлет вырезала отряд Шез — та держит на неё старую злость, даже учась рядом">${esc(c.summary || '')}</textarea></label>
    <label class="fld"><span>Триггер (от чего вспыхивает)</span><input type="text" id="cflTrig" value="${esc(c.trigger || '')}" placeholder="Например: упоминание погибшего отряда Шез, приказов Пепельного Демона, наёмничьих боёв"></label>
    <div class="btn-row">
      <button class="btn primary" onclick="saveConflictForm('${esc(c.id || '')}')">Сохранить</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `, true);
  mountCharPicker('cflA');
  mountCharPicker('cflB');
}

async function saveConflictForm(existingId='') {
  try {
    await apiPost('/panel/api/conflict/save', {
      expected_commit: window._conflictCommit,
      id: existingId || undefined,
      actor_a: cpVal('cflA'),
      actor_b: cpVal('cflB'),
      severity: document.getElementById('cflSev').value,
      status: document.getElementById('cflSt').value,
      persistent: document.getElementById('cflPersistent').checked,
      summary: document.getElementById('cflSum').value,
      trigger: document.getElementById('cflTrig').value,
    });
    closeModal(); toast('Конфликт сохранён'); render();
  } catch (e) { toast(e.message, true); }
}

async function quickConflictUpdate(c, patch) {
  try {
    await apiPost('/panel/api/conflict/save', {
      id:c.id, actor_a:c.actor_a, actor_b:c.actor_b, expected_commit:window._conflictCommit, ...patch
    });
    toast('Статус конфликта обновлён');
    await render();
  } catch (e) { toast(e.message, true); }
}

async function deleteConflict(id) {
  if (!id || !confirm('Удалить конфликт?')) return;
  try {
    await apiPost('/panel/api/conflict/delete', { id });
    toast('Конфликт удалён');
    await render();
  } catch (e) { toast(e.message, true); }
}
