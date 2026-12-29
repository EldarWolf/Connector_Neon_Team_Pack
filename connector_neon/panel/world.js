async function renderWorldView(app) {
  app.innerHTML = `
    <div class="subtabs">
      <button class="subtab ${worldSubtab==='episodes'?'active':''}" onclick="worldSubtab='episodes';render()">📖 Эпизоды</button>
      <button class="subtab ${worldSubtab==='lore'?'active':''}" onclick="worldSubtab='lore';render()">📖 Лор мира</button>
      <button class="subtab ${worldSubtab==='offscreen'?'active':''}" onclick="worldSubtab='offscreen';render()">🌙 За кадром</button>
      <button class="subtab ${worldSubtab==='calendar'?'active':''}" onclick="worldSubtab='calendar';render()">📅 Календарь</button>
      <button class="subtab ${worldSubtab==='locations'?'active':''}" onclick="worldSubtab='locations';render()">📍 Локации</button>
      <button class="subtab ${worldSubtab==='clocks'?'active':''}" onclick="worldSubtab='clocks';render()">⏳ Часы мира</button>
      <button class="subtab ${worldSubtab==='knowledge'?'active':''}" onclick="worldSubtab='knowledge';render()">🔐 Секреты мира</button>
      <button class="subtab ${worldSubtab==='rumors'?'active':''}" onclick="worldSubtab='rumors';render()">💬 Слухи мира</button>
      <button class="subtab ${worldSubtab==='letters'?'active':''}" onclick="worldSubtab='letters';render()">✉️ Письма</button>
    </div>
    <div id="worldContent">Загрузка…</div>
  `;
  const box = document.getElementById('worldContent');

  if (worldSubtab === 'lore') {
    await renderLore(box);
  } else if (worldSubtab === 'episodes') {
    const data = await apiGet('/panel/api/memory/episodes');
    window._allEpisodes = (data.events || []).slice().reverse();
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div class="btn-row" style="flex:1">
            <input type="text" id="epSearch" value="${esc(uiFilters.epSearch)}" placeholder="Поиск по эпизодам (${window._allEpisodes.length})…" style="max-width:280px" oninput="uiFilters.epSearch=this.value;drawEpisodes()">
            <select id="epWho" style="max-width:190px" onchange="uiFilters.epWho=this.value;drawEpisodes()">
              <option value="">Все персонажи</option>
              ${(cache.chars || []).map(c => `<option value="${esc(c.id)}" ${uiFilters.epWho===c.id?'selected':''}>${esc(c.name)}</option>`).join('')}
            </select>
            <select id="epOnly" style="max-width:170px" onchange="uiFilters.epOnly=this.value;drawEpisodes()">
              <option value="all" ${uiFilters.epOnly==='all'?'selected':''}>Все эпизоды</option>
              <option value="important" ${uiFilters.epOnly==='important'?'selected':''}>⭐ Только важные</option>
              <option value="pinned" ${uiFilters.epOnly==='pinned'?'selected':''}>📌 Закреплённые</option>
            </select>
          </div>
          <button class="btn primary sm" onclick="openEpisodeModal()">+ Добавить эпизод</button>
        </div>
        <div id="epList"></div>
      </div>`;
    drawEpisodes();
  } else if (worldSubtab === 'offscreen') {
    const living = await apiGet('/panel/api/living-world');
    window._livingData = living;
    window._offGenActors = window._offGenActors || [];
    window._offGenMode = window._offGenMode || 'mix';
    window._offGenHint = window._offGenHint || '';
    window._offGenLoc = window._offGenLoc || '';
    box.innerHTML = `
      <div class="card" style="border-color:color-mix(in srgb, var(--purple) 45%, var(--border))">
        <div class="card-head">
          <div>
            <h3>✨ Генератор событий за кадром</h3>
            <div style="font-size:12.5px;color:var(--muted);margin-top:2px">Выбери персонажей — модель получит их досье, цели, текущие дела, отношения между собой и локации, и придумает, что происходит вне поля зрения ${esc(PROTAGONIST_NAME)}.</div>
          </div>
          <button class="btn sm" onclick="openSuggestJobsModal()">📋 Прошлые черновики</button>
        </div>
        <div class="btn-row" style="margin-bottom:8px">
          <button class="btn sm" onclick="offscreenPresetActors('scene')">★ Из текущей сцены</button>
          <button class="btn sm" onclick="offscreenPresetActors('lives')">🌿 С активными фокусами</button>
          <button class="btn sm" onclick="offscreenPresetActors('random')">🎲 3 случайных NPC</button>
          <button class="btn sm" onclick="offscreenPresetActors('clear')">✕ Очистить выбор</button>
        </div>
        <div class="fld">
          <span>Персонажи, которые отправятся в предложку (можно оставить пустым — тогда модель возьмёт активные нити мира)</span>
          ${charPickerHtml('offActors', { multi: true, selected: window._offGenActors })}
        </div>
        <div class="two-col" style="margin-top:8px">
          <label class="fld">
            <span>Что генерировать</span>
            <select id="offMode" onchange="window._offGenMode=this.value">
              <option value="mix" ${window._offGenMode==='mix'?'selected':''}>Смешанно (события + нити + находки)</option>
              <option value="happenings" ${window._offGenMode==='happenings'?'selected':''}>🌙 Только события за кадром</option>
              <option value="threads" ${window._offGenMode==='threads'?'selected':''}>🧵 Только сюжетные нити и интриги</option>
              <option value="finds" ${window._offGenMode==='finds'?'selected':''}>🔍 Только находки и зацепки на локациях</option>
            </select>
          </label>
          <label class="fld">
            <span>Локация (необязательно)</span>
            <input type="text" id="offLoc" value="${esc(window._offGenLoc)}" oninput="window._offGenLoc=this.value" placeholder="Например: Библиотека, Конюшни, Зал советов…">
          </label>
        </div>
        <label class="fld" style="margin-top:6px">
          <span>Пожелание / вектор (необязательно)</span>
          <textarea id="offHint" style="min-height:54px" oninput="window._offGenHint=this.value" placeholder="Например: тайный разговор после тренировки, конфликт интересов, потерянная записка…">${esc(window._offGenHint)}</textarea>
        </label>
        <div class="btn-row" style="margin-top:8px">
          <button class="btn primary" id="btnOffGen" onclick="runOffscreenGenerator()">✨ Сгенерировать за кадром</button>
        </div>
        <div id="offDraftBox" style="margin-top:12px"></div>
      </div>
      <div id="offListsBox"></div>`;
    mountCharPicker('offActors');
    if (window._offGenDraft) {
      drawSuggesterDraft(window._offGenDraft, document.getElementById('offDraftBox'), {
        cbClass: 'offSugPick',
        acceptFn: `acceptOffscreenDraft('${esc(window._offGenDraft.job_id)}')`,
        discardFn: `discardOffscreenDraft('${esc(window._offGenDraft.job_id)}')`,
      });
    }
    drawOffscreenLists();
  } else if (worldSubtab === 'calendar') {
    const cal = await apiGet('/panel/api/calendar');
    const clk = cal.clock || {};
    const anc = cal.anchor || {};
    const entries = cal.entries || [];
    box.innerHTML = `
      <div class="two-col">
        <div class="card">
          <div class="card-head"><h3>Игровые часы и день недели</h3><button class="btn sm" onclick='openAnchorModal(${JSON.stringify(clk.date||'')}, ${Number(anc.weekday ?? 0)})'>✏️ Якорь дня недели</button></div>
          <div style="font-size:18px;font-weight:700;color:var(--accent);margin-bottom:6px">${esc(clk.human || clk.date || '—')} ${esc(clk.time || '')}</div>
          <div style="font-size:12.5px;color:var(--muted)">Вчера: ${esc(clk.yesterday || '—')} · Завтра: ${esc(clk.tomorrow || '—')}</div>
        </div>
        <div class="card">
          <div class="card-head"><h3>Повестка (уходит ведущему)</h3></div>
          ${(cal.agenda || []).length ? cal.agenda.map(ln => `<div class="item-card" style="padding:8px 10px;margin-bottom:6px;font-size:13px">${esc(ln)}</div>`).join('') : '<div class="empty" style="padding:16px">Ближайших событий в окне напоминания нет</div>'}
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <h3>События календаря (${entries.length})</h3>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('calendar')">✨ Предложить</button>
            <button class="btn primary sm" onclick="openCalendarEntryModal()">+ Добавить событие</button>
          </div>
        </div>
        ${entries.length ? entries.map(e => `
          <div class="item-card">
            <div class="item-top">
              <div>
                <span class="badge ${e.status==='off'?'':'ok'}">${esc(e.status || 'active')}</span>
                <span class="badge accent">${esc(e.kind || 'other')}</span>
                <span class="badge purple">${esc(e.repeat || 'once')}</span>
                <span class="item-title" style="margin-left:6px">${esc(e.title)}</span>
              </div>
              <div class="btn-row">
                <button class="btn sm" onclick='openCalendarEntryModal(${jsAttr(e)})'>✏️ Править</button>
                <button class="btn sm" onclick="toggleCalEntry('${esc(e.id)}','${e.status==='off'?'active':'off'}')">${e.status==='off'?'Включить':'Выключить'}</button>
              </div>
            </div>
            ${e.text ? `<div class="item-body" style="font-size:13px">${esc(e.text)}</div>` : ''}
            <div class="item-meta">
              ${e.date ? `<span>📅 ${esc(e.date)}</span>` : ''}
              ${e.day ? `<span>День месяца: ${e.day}</span>` : ''}
              ${e.notice ? `<span>Напомнить за ${e.notice} дн.</span>` : ''}
              ${(e.who || []).length ? `<span>Кто: ${esc(charNamesList(e.who))}</span>` : ''}
            </div>
          </div>
        `).join('') : '<div class="empty">Записей календаря пока нет</div>'}
      </div>`;
  } else if (worldSubtab === 'locations') {
    const loc = await apiGet('/panel/api/locations');
    window._allLocations = loc.items || [];
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <input type="text" id="locSearch" value="${esc(uiFilters.locSearch)}" placeholder="Поиск по каталогу локаций (${window._allLocations.length})…" style="max-width:340px" oninput="uiFilters.locSearch=this.value;drawLocations()">
          <button class="btn primary sm" onclick="openLocationModal()">+ Добавить место</button>
        </div>
        <div style="font-size:12px;color:var(--muted);margin-bottom:10px">Мир: <b>${esc(loc.world || '—')}</b> · Регион: <b>${esc(loc.region || '—')}</b> · Канонизация дублей AIR активна автоматически.</div>
        <div id="locList"></div>
      </div>`;
    drawLocations();
  } else if (worldSubtab === 'clocks') {
    await renderDayClocks(box);
  } else if (worldSubtab === 'knowledge') {
    const data = await apiGet('/panel/api/memory/knowledge');
    window._allSecrets = Object.entries((data.knowledge || {}).items || {}).map(([id, v]) => ({ ...v, id }));
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <input type="text" id="secSearch" value="${esc(uiFilters.secSearch)}" placeholder="Поиск по секретам мира (${window._allSecrets.length})…" style="max-width:320px" oninput="uiFilters.secSearch=this.value;drawSecrets()">
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('secrets')">✨ Предложить секрет</button>
            <button class="btn primary sm" onclick="openKnowledgeModal()">+ Добавить секрет</button>
          </div>
        </div>
        <div id="secList"></div>
      </div>`;
    drawSecrets();
  } else if (worldSubtab === 'rumors') {
    await renderRumors(box);
  } else if (worldSubtab === 'letters') {
    const data = await apiGet('/panel/api/memory/letters');
    const items = Object.entries(data.letters || {}).map(([id, v]) => ({ ...v, id }));
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>Письма (${items.length})</h3>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('letters')">✨ Предложить письмо</button>
            <button class="btn primary sm" onclick="openLetterModal()">+ Новое письмо</button>
          </div>
        </div>
        ${items.map(l => {
          const sender = l.from || l.sender || '?';
          const recip = l.to_name || l.to || PROTAGONIST_NAME;
          const body = l.text || l.gist || l.said || '';
          return `
          <div class="item-card">
            <div class="item-top">
              <span class="item-title">${esc(charName(sender))} → ${esc(charName(recip))}</span>
              <div class="btn-row">
                <span class="badge accent">${esc(l.status || 'delivered')}</span>
                <button class="btn sm" onclick='openLetterModal(${jsAttr(l)})'>✏️ Править</button>
              </div>
            </div>
            <div class="item-body">${esc(body)}</div>
            ${l.date ? `<div class="item-meta"><span>📅 ${esc(l.date)}</span></div>` : ''}
          </div>`;
        }).join('') || '<div class="empty">Писем нет</div>'}
      </div>`;
  }
}

function drawSecrets() {
  const q = (document.getElementById('secSearch')?.value || '').trim().toLowerCase();
  const items = (window._allSecrets || []).filter(k => !q || (k.title||'').toLowerCase().includes(q) || (k.text||k.truth||'').toLowerCase().includes(q));
  document.getElementById('secList').innerHTML = items.slice(0, 80).map(k => {
    const title = k.title || '';
    const body = k.text || k.truth || k.summary || '';
    const stakes = k.stakes || '';
    const clues = Array.isArray(k.clues) ? k.clues : [];
    const foundCnt = clues.filter(c => c && (c.found || c.found_on)).length;
    return `
    <div class="item-card">
      <div class="item-top">
        <div>
          <span class="badge ${k.visibility==='secret'?'bad':(k.visibility==='public'?'ok':'purple')}">${esc(k.visibility || 'restricted')}</span>
          ${k.owner ? `<span class="badge accent">${esc(charName(k.owner))}</span>` : ''}
          ${clues.length ? `<span class="badge ${foundCnt===clues.length?'ok':'warn'}">🔍 Улик: ${foundCnt} из ${clues.length}</span>` : ''}
          ${title ? `<span class="item-title" style="margin-left:6px">${esc(title)}</span>` : ''}
        </div>
        <div class="btn-row">
          <span style="font-size:12px;color:var(--muted)">Знают: ${esc(charNamesList(k.known_by || []))}</span>
          <button class="btn sm" onclick='openKnowledgeModal(${jsAttr(k)})'>✏️ Править</button>
        </div>
      </div>
      <div class="item-body">${esc(body)}</div>
      ${stakes ? `<div class="item-meta"><span>Ставки: ${esc(stakes)}</span></div>` : ''}
      ${clues.length ? `<div style="margin-top:8px">
        ${clues.map(cl => {
          const isFound = !!(cl.found || cl.found_on);
          return `<label class="clue-row" style="cursor:pointer">
            <input type="checkbox" ${isFound?'checked':''} onchange="toggleSecretClue('${esc(k.id)}','${esc(cl.id)}',this.checked)" style="width:auto;margin-top:2px">
            <span style="${isFound?'text-decoration:line-through;opacity:.75':''}">${esc(cl.text || cl.title || cl.id)}${cl.found_on ? ` <span class="badge ok">найдено ${esc(cl.found_on)}</span>` : ''}</span>
          </label>`;
        }).join('')}
      </div>` : ''}
    </div>`;
  }).join('') || '<div class="empty">Секретов не найдено</div>';
}

async function toggleSecretClue(secretId, clueId, found) {
  try {
    await apiPost('/panel/api/secret/clue', { secret_id: secretId, clue_id: clueId, found });
    toast(found ? 'Улика отмечена найденной' : 'Отметка улики снята');
    const sec = (window._allSecrets || []).find(s => s.id === secretId);
    const cl = sec && (sec.clues || []).find(c => c.id === clueId);
    if (cl) { cl.found = found; cl.found_on = found ? (cl.found_on || 'отмечено') : ''; drawSecrets(); updateTopbar(); }
    else { render(); }
  } catch (e) { toast(e.message, true); }
}
async function toggleFind(findId, found) {
  try {
    await apiPost('/panel/api/find/toggle', { find_id: findId, found });
    toast(found ? 'Находка отмечена найденной' : 'Отметка находки снята');
    const off = window._livingData && window._livingData.offscreen;
    const f = off && (off.finds || []).find(x => x.id === findId);
    if (f) { f.found = found; f.status = found ? 'found' : 'active'; drawOffscreenLists(); updateTopbar(); }
    else { render(); }
  } catch (e) { toast(e.message, true); }
}

function offscreenPresetActors(mode) {
  let ids = [];
  if (mode === 'scene') {
    ids = ((cache.overview && cache.overview.roster_info && cache.overview.roster_info.effective) || [])
      .filter(id => id && id !== PROTAGONIST_ID);
  } else if (mode === 'lives') {
    const lives = (window._livingData && window._livingData.lives) || [];
    ids = lives.filter(l => (l.status || 'active') === 'active' && l.actor_id && l.actor_id !== PROTAGONIST_ID)
      .slice(0, 6).map(l => l.actor_id);
  } else if (mode === 'random') {
    const pool = (cache.chars || []).map(c => c.id).filter(id => id && id !== PROTAGONIST_ID);
    for (let i = pool.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [pool[i], pool[j]] = [pool[j], pool[i]];
    }
    ids = pool.slice(0, 3);
  } else {
    ids = [];
  }
  window._offGenActors = [...new Set(ids)];
  if (_pickers.offActors) {
    _pickers.offActors.selected = window._offGenActors.slice();
    mountCharPicker('offActors');
  }
}

async function runOffscreenGenerator() {
  const btn = document.getElementById('btnOffGen');
  const actors = _pickers.offActors ? cpVal('offActors') : [];
  window._offGenActors = actors;
  const focus_mode = document.getElementById('offMode')?.value || 'mix';
  const location = document.getElementById('offLoc')?.value || '';
  const hint = document.getElementById('offHint')?.value || '';
  window._offGenMode = focus_mode;
  window._offGenLoc = location;
  window._offGenHint = hint;
  if (btn) { btn.disabled = true; btn.textContent = 'Модель придумывает события…'; }
  try {
    const res = await apiPost('/panel/api/suggest/run', {
      kind: 'offscreen',
      actor_ids: actors,
      focus_mode,
      location,
      hint,
    });
    window._offGenDraft = res.draft || {};
    drawSuggesterDraft(window._offGenDraft, document.getElementById('offDraftBox'), {
      cbClass: 'offSugPick',
      acceptFn: `acceptOffscreenDraft('${esc(window._offGenDraft.job_id)}')`,
      discardFn: `discardOffscreenDraft('${esc(window._offGenDraft.job_id)}')`,
    });
    toast('Черновик событий готов — отметь нужные и прими');
  } catch (e) { toast('Ошибка генерации: ' + e.message, true); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '✨ Сгенерировать за кадром'; } }
}

async function discardOffscreenDraft(jobId) {
  try {
    await apiPost('/panel/api/suggest/discard', { job_id: jobId });
    window._offGenDraft = null;
    const box = document.getElementById('offDraftBox');
    if (box) box.innerHTML = '';
    toast('Черновик отклонён');
  } catch (e) { toast(e.message, true); }
}

async function acceptOffscreenDraft(jobId) {
  const picks = [...document.querySelectorAll('.offSugPick:checked')].map(el => Number(el.value));
  if (!picks.length) { toast('Отметь хотя бы один пункт', true); return; }
  try {
    const r = await apiPost('/panel/api/suggest/accept', { job_id: jobId, indices: picks });
    window._offGenDraft = null;
    const box = document.getElementById('offDraftBox');
    if (box) box.innerHTML = '';
    toast('Принято в мир за кадром (точка #' + r.commit_id + ')');
    await refreshOffscreenLists();
  } catch (e) { toast(e.message, true); }
}

async function refreshOffscreenLists() {
  window._livingData = await apiGet('/panel/api/living-world');
  drawOffscreenLists();
  updateTopbar();
}

function drawOffscreenLists() {
  const wrap = document.getElementById('offListsBox');
  if (!wrap) return;
  const off = (window._livingData && window._livingData.offscreen) || {};
  const haps = off.happenings || [];
  const threads = off.threads || [];
  const finds = off.finds || [];

  const renderActorsChips = (arr) => (Array.isArray(arr) && arr.length)
    ? arr.map(a => `<span class="badge accent">${esc(charName(a))}</span>`).join(' ')
    : '';

  const renderHapCard = (raw) => {
    const h = typeof raw === 'string' ? { id: '', title: '', text: raw, actors: [] } : raw;
    const actors = Array.isArray(h.actors) ? h.actors : (h.actor_id ? [h.actor_id] : []);
    return `
      <div class="item-card" data-hap-id="${esc(h.id || '')}">
        <div class="item-top">
          <div>
            <span class="badge ${(h.status||'active')==='active'?'ok':''}">${esc(h.status || 'active')}</span>
            ${h.title ? `<span class="item-title" style="margin-left:6px">${esc(h.title)}</span>` : ''}
            ${renderActorsChips(actors)}
          </div>
          <div class="btn-row">
            <button class="btn sm" title="Править" onclick='openOffscreenModal("happening", ${jsAttr(h)})'>✏️</button>
            <button class="btn sm" title="Превратить в слух мира" onclick='promoteOffscreenToRumor(${jsAttr(h)})'>💬 В слухи</button>
            <button class="btn sm danger" title="Удалить" onclick='deleteOffscreenItem("happening", ${jsAttr({ id: h.id || "", text: h.text || h.summary || "" })})'>🗑️</button>
          </div>
        </div>
        <div class="item-body" style="font-size:13px">${esc(h.text || h.summary || '')}</div>
        ${(h.visible_trace || h.location || h.date) ? `<div class="item-meta">
          ${h.location ? `<span>📍 ${esc(h.location)}</span>` : ''}
          ${h.date ? `<span>📅 ${esc(h.date)}</span>` : ''}
          ${h.visible_trace ? `<span>👁 След: ${esc(h.visible_trace)}</span>` : ''}
        </div>` : ''}
      </div>`;
  };

  wrap.innerHTML = `
    <div class="card">
      <div class="two-col">
        <div>
          <div class="card-head" style="margin-bottom:8px">
            <h4 style="margin:0">🌙 События за кадром (${haps.length})</h4>
            <button class="btn sm primary" onclick="openOffscreenModal('happening')">+ Добавить</button>
          </div>
          ${haps.length ? haps.slice().reverse().map(renderHapCard).join('') : '<div class="empty" style="padding:14px">Пока тихо — выбери персонажей выше и нажми «Сгенерировать»</div>'}

          <div class="card-head" style="margin-top:16px;margin-bottom:8px">
            <h4 style="margin:0">🧵 Сюжетные нити (${threads.length})</h4>
            <button class="btn sm primary" onclick="openOffscreenModal('thread')">+ Добавить</button>
          </div>
          ${threads.length ? threads.map(t => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  <span class="badge ${(t.status||'active')==='active'?'ok':''}">${esc(t.status || 'active')}</span>
                  <span class="item-title" style="margin-left:6px">${esc(t.title || t.id)}</span>
                  ${renderActorsChips(t.actors || [])}
                </div>
                <div class="btn-row">
                  <button class="btn sm" title="Править" onclick='openOffscreenModal("thread", ${jsAttr(t)})'>✏️</button>
                  <button class="btn sm" title="В слухи мира" onclick='promoteOffscreenToRumor(${jsAttr(t)})'>💬 В слухи</button>
                  <button class="btn sm danger" title="Удалить" onclick='deleteOffscreenItem("thread", ${jsAttr({ id: t.id })})'>🗑️</button>
                </div>
              </div>
              <div class="item-body" style="font-size:13px">${esc(t.text || t.summary || '')}</div>
              ${(t.visible_trace || t.location || t.date) ? `<div class="item-meta">
                ${t.location ? `<span>📍 ${esc(t.location)}</span>` : ''}
                ${t.date ? `<span>📅 ${esc(t.date)}</span>` : ''}
                ${t.visible_trace ? `<span>👁 След: ${esc(t.visible_trace)}</span>` : ''}
              </div>` : ''}
            </div>`).join('') : '<div class="empty" style="padding:14px">Нитей пока нет</div>'}
        </div>
        <div>
          <div class="card-head" style="margin-bottom:8px">
            <h4 style="margin:0">🔍 Находки и зацепки на локациях (${finds.length})</h4>
            <button class="btn sm primary" onclick="openOffscreenModal('find')">+ Добавить</button>
          </div>
          ${finds.length ? finds.map(f => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  <span class="badge ${f.found?'ok':'warn'}">${f.found ? 'Найдено' : 'Ждёт игрока'}</span>
                  <span class="item-title" style="margin-left:6px">${esc(f.title || f.id)}</span>
                  ${renderActorsChips(f.actors || [])}
                </div>
                <div class="btn-row">
                  <button class="btn sm" onclick="toggleFind('${esc(f.id)}', ${!f.found})">${f.found ? 'Снять' : '✓ Найдено'}</button>
                  <button class="btn sm" title="Править" onclick='openOffscreenModal("find", ${jsAttr(f)})'>✏️</button>
                  <button class="btn sm" title="В слухи мира" onclick='promoteOffscreenToRumor(${jsAttr(f)})'>💬 В слухи</button>
                  <button class="btn sm danger" title="Удалить" onclick='deleteOffscreenItem("find", ${jsAttr({ id: f.id })})'>🗑️</button>
                </div>
              </div>
              <div class="item-body" style="font-size:13px">${esc(f.text || f.description || '')}</div>
              ${(f.visible_trace || f.location || f.date) ? `<div class="item-meta">
                ${f.location ? `<span>📍 ${esc(f.location)}</span>` : ''}
                ${f.date ? `<span>📅 ${esc(f.date)}</span>` : ''}
                ${f.visible_trace ? `<span>👁 След: ${esc(f.visible_trace)}</span>` : ''}
              </div>` : ''}
            </div>`).join('') : '<div class="empty" style="padding:14px">Находок пока нет</div>'}
        </div>
      </div>
    </div>`;
}

function openOffscreenModal(subtype, item=null) {
  const d = item || {};
  const labels = { happening: 'Событие за кадром', thread: 'Сюжетная нить', find: 'Находка / зацепка на локации' };
  const initActors = Array.isArray(d.actors) ? d.actors : (d.actor_id ? [d.actor_id] : []);
  openModal(`
    <div class="card-head"><h3>${d.id ? '✏️ Править' : '+ Добавить'}: ${esc(labels[subtype] || subtype)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Заголовок</span><input type="text" id="omTitle" value="${esc(d.title || '')}"></label>
    <label class="fld"><span>Что произошло / суть</span><textarea id="omText" style="min-height:86px">${esc(d.text || d.summary || d.description || '')}</textarea></label>
    <div class="fld"><span>Участники (NPC)</span>${charPickerHtml('omActors', { multi: true, selected: initActors })}</div>
    <div class="two-col" style="margin-top:8px">
      <label class="fld"><span>Локация</span><input type="text" id="omLoc" value="${esc(d.location || '')}" placeholder="Где произошло или где лежит зацепка"></label>
      <label class="fld"><span>Дата (ГГГГ-ММ-ДД)</span><input type="text" id="omDate" value="${esc(d.date || '')}" placeholder="Авто (сегодня)"></label>
    </div>
    <label class="fld"><span>Видимый след (как игрок может заметить косвенно)</span><input type="text" id="omTrace" value="${esc(d.visible_trace || '')}" placeholder="Например: у Феликса перевязана рука, а на столе лежит чужой конверт"></label>
    <label class="fld"><span>Статус</span>
      <select id="omStatus">
        <option value="active" ${(d.status||'active')==='active'?'selected':''}>Активно (влияет на сцены)</option>
        <option value="resolved" ${d.status==='resolved'?'selected':''}>Завершено / архив</option>
      </select>
    </label>
    <div class="btn-row">
      <button class="btn primary" onclick="saveOffscreenModal('${esc(subtype)}', '${esc(d.id || '')}', ${!!d.found})">Сохранить</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `, true);
  mountCharPicker('omActors');
}

async function saveOffscreenModal(subtype, itemId, found) {
  try {
    await apiPost('/panel/api/offscreen/save', {
      subtype,
      id: itemId,
      title: document.getElementById('omTitle').value,
      text: document.getElementById('omText').value,
      actors: cpVal('omActors'),
      location: document.getElementById('omLoc').value,
      date: document.getElementById('omDate').value,
      visible_trace: document.getElementById('omTrace').value,
      status: document.getElementById('omStatus').value,
      found: !!found,
    });
    closeModal();
    toast('Сохранено');
    await refreshOffscreenLists();
  } catch (e) { toast(e.message, true); }
}

async function deleteOffscreenItem(subtype, ref) {
  if (!confirm('Удалить запись из «За кадром»?')) return;
  try {
    await apiPost('/panel/api/offscreen/delete', { subtype, id: ref.id || '', text: ref.text || '' });
    toast('Удалено');
    await refreshOffscreenLists();
  } catch (e) { toast(e.message, true); }
}

async function promoteOffscreenToRumor(item) {
  const actors = Array.isArray(item.actors) ? item.actors.filter(Boolean) : (item.actor_id ? [item.actor_id] : []);
  try {
    await apiPost('/panel/api/offscreen/to-rumor', {
      title: item.title || '',
      text: item.text || item.summary || item.description || '',
      visible_trace: item.visible_trace || '',
      actors,
    });
    toast('Добавлено в «💬 Слухи мира»');
    updateTopbar();
  } catch (e) { toast(e.message, true); }
}

function drawEpisodes() {
  const q = (document.getElementById('epSearch')?.value || '').trim().toLowerCase();
  const who = document.getElementById('epWho')?.value || '';
  const only = document.getElementById('epOnly')?.value || uiFilters.epOnly || 'all';
  const list = (window._allEpisodes || []).filter(e => {
    if (q && !(e.text || e.summary || '').toLowerCase().includes(q)) return false;
    if (who && !(e.known_by || []).includes(who)) return false;
    if (only === 'important' && !e.important) return false;
    if (only === 'pinned' && !e.pinned) return false;
    return true;
  });
  document.getElementById('epList').innerHTML = list.slice(0, 60).map(e => {
    const w = e.warmth_pct;
    const wBadge = w === null || w === undefined ? '' : `<span class="badge ${w>=55?'ok':(w>=20?'warn':'bad')}">${w>=55?'🔥':(w>=20?'🌡️':'❄️')} ${w}%</span>`;
    return `
    <div class="item-card">
      <div class="item-top">
        <div>
          ${e.date || e.game_date ? `<span class="badge accent">${esc(e.date || e.game_date)}</span>` : ''}
          ${wBadge}
          ${e.important ? `<span class="badge warn">⭐ Важное (≥55%)</span>` : ''}
          ${e.pinned ? `<span class="badge purple">📌 Закреплено</span>` : ''}
          ${e.secret ? `<span class="badge bad">Секрет</span>` : ''}
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick='openEpisodeModal(${jsAttr(e)})'>✏️ Править</button>
          <button class="btn sm ${e.important?'warn':''}" title="Не остывает ниже 55%" onclick="toggleEpisodeFlag(${e.id},'important',${!e.important})">⭐</button>
          <button class="btn sm ${e.pinned?'primary':''}" title="Всегда в контексте" onclick="toggleEpisodeFlag(${e.id},'pinned',${!e.pinned})">📌</button>
        </div>
      </div>
      <div class="item-body clamp3" onclick="this.classList.toggle('open')">${esc(e.text || e.summary || '')}</div>
      <div class="item-meta"><span>Знают: ${esc((e.known_by || []).length ? charNamesList(e.known_by) : 'все')}</span></div>
    </div>`;
  }).join('') || '<div class="empty">Эпизоды не найдены</div>';
}

async function toggleEpisodeFlag(eventId, flag, value) {
  try {
    await apiPost('/panel/api/episode/flag', { event_id: eventId, flag, value });
    toast(flag === 'important' ? (value ? 'Отмечено важным (пол 55%)' : 'Снята отметка важного') : (value ? 'Эпизод закреплён' : 'Эпизод откреплён'));
    const ev = (window._allEpisodes || []).find(e => Number(e.id) === Number(eventId));
    if (ev) {
      ev[flag] = value;
      if (flag === 'important' && value && ev.warmth_pct != null && ev.warmth_pct < 55) ev.warmth_pct = 55;
      drawEpisodes();
      updateTopbar();
    } else { render(); }
  } catch (e) { toast(e.message, true); }
}

function drawLocations() {
  const q = (document.getElementById('locSearch')?.value || '').trim().toLowerCase();
  const list = (window._allLocations || []).filter(l => !q || l.name.toLowerCase().includes(q) || l.path.toLowerCase().includes(q) || (l.aliases||[]).some(a=>a.toLowerCase().includes(q)));
  document.getElementById('locList').innerHTML = list.map(l => `
    <div class="item-card" style="margin-left:${Math.min(4, l.depth || 0) * 18}px;opacity:${l.status==='planned'?'0.55':'1'}">
      <div class="item-top" style="margin-bottom:3px">
        <div><span class="badge ${l.status==='planned'?'':'ok'}">${l.status==='planned'?'запланировано':'активно'}</span><span class="item-title" style="margin-left:6px">${esc(l.name)}</span></div>
        <button class="btn sm" onclick='openLocationModal(${jsAttr(l)})'>✏️ Править</button>
      </div>
      <div style="font-size:11.5px;color:var(--muted);word-break:break-word">${esc(l.path)}</div>
      ${(l.aliases || []).length ? `<div class="item-meta"><span>Алиасы: ${esc(l.aliases.join(', '))}</span></div>` : ''}
    </div>
  `).join('') || '<div class="empty">Локации не найдены</div>';
}

function openAnchorModal(curDate, curWd) {
  const days = ['Понедельник','Вторник','Среда','Четверг','Пятница','Суббота','Воскресенье'];
  openModal(`
    <div class="card-head"><h3>Якорь дня недели</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Дата (YYYY-MM-DD)</span><input type="text" id="ancDate" value="${esc(curDate)}"></label>
    <label class="fld"><span>День недели для этой даты</span><select id="ancWd">${days.map((d,i)=>`<option value="${i}" ${i===curWd?'selected':''}>${d}</option>`).join('')}</select></label>
    <div class="btn-row"><button class="btn primary" onclick="saveAnchor()">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function saveAnchor() {
  try { await apiPost('/panel/api/calendar/anchor', { date: document.getElementById('ancDate').value, weekday: Number(document.getElementById('ancWd').value) }); closeModal(); toast('Якорь сохранён'); render(); }
  catch (e) { toast(e.message, true); }
}

function openCalendarEntryModal(existing={}) {
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править событие календаря' : 'Новое событие календаря'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название</span><input type="text" id="ceTitle" value="${esc(existing.title || '')}" placeholder="Например: День рождения Байлет"></label>
    <div class="two-col">
      <label class="fld"><span>Тип</span><select id="ceKind"><option value="birthday" ${existing.kind==='birthday'?'selected':''}>День рождения</option><option value="feast" ${existing.kind==='feast'?'selected':''}>Праздник</option><option value="study" ${existing.kind==='study'?'selected':''}>Занятия</option><option value="duty" ${existing.kind==='duty'?'selected':''}>Дежурство</option><option value="mission" ${existing.kind==='mission'?'selected':''}>Миссия</option><option value="other" ${(!existing.kind||existing.kind==='other')?'selected':''}>Другое</option></select></label>
      <label class="fld"><span>Повтор</span><select id="ceRep"><option value="once" ${(!existing.repeat||existing.repeat==='once')?'selected':''}>Один раз</option><option value="yearly" ${existing.repeat==='yearly'?'selected':''}>Ежегодно</option><option value="monthly" ${existing.repeat==='monthly'?'selected':''}>Ежемесячно</option><option value="weekly" ${existing.repeat==='weekly'?'selected':''}>Еженедельно</option></select></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Дата (YYYY-MM-DD или MM-DD)</span><input type="text" id="ceDate" value="${esc(existing.date || '')}" placeholder="1180-06-20"></label>
      <label class="fld"><span>Напомнить за (дней)</span><input type="number" id="ceNot" value="${Number(existing.notice ?? 3)}"></label>
    </div>
    <label class="fld"><span>С кем связано</span>${charPickerHtml('ceWho', { multi: true, selected: existing.who || [] })}</label>
    <label class="fld"><span>Заметка</span><textarea id="ceText" style="min-height:56px">${esc(existing.text || '')}</textarea></label>
    <div class="btn-row"><button class="btn primary" onclick="saveCalEntry('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('ceWho');
}
async function saveCalEntry(existingId='') {
  try {
    await apiPost('/panel/api/calendar/entry', {
      id: existingId || undefined,
      title: document.getElementById('ceTitle').value,
      kind: document.getElementById('ceKind').value,
      repeat: document.getElementById('ceRep').value,
      date: document.getElementById('ceDate').value,
      notice: Number(document.getElementById('ceNot').value || 0),
      who: cpVal('ceWho'),
      text: document.getElementById('ceText').value,
    });
    closeModal(); toast(existingId ? 'Событие обновлено' : 'Событие добавлено'); render();
  } catch (e) { toast(e.message, true); }
}
async function toggleCalEntry(id, status) {
  try { await apiPost('/panel/api/calendar/entry', { id, status }); toast('Статус события обновлён'); render(); }
  catch (e) { toast(e.message, true); }
}

function openLocationModal(existing={}) {
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править место в каталоге' : 'Новое место в каталоге'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Каноническое название</span><input type="text" id="lnName" value="${esc(existing.name || '')}" placeholder="Например: Южный балкон"></label>
    <label class="fld"><span>Алиасы (через запятую)</span><input type="text" id="lnAli" value="${esc((existing.aliases || []).join(', '))}" placeholder="балкон, южная галерея"></label>
    <label class="fld"><span>Статус</span><select id="lnSt"><option value="existing" ${(existing.status||'existing')!=='planned'?'selected':''}>Активно</option><option value="planned" ${existing.status==='planned'?'selected':''}>Запланировано</option></select></label>
    <div class="btn-row"><button class="btn primary" onclick="saveLocNode('${esc(existing.id || '')}','${esc(existing.parent_id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function saveLocNode(existingId='', parentId='') {
  try {
    await apiPost('/panel/api/locations/save', {
      id: existingId || undefined,
      parent_id: parentId || undefined,
      name: document.getElementById('lnName').value,
      aliases: document.getElementById('lnAli').value.split(',').map(s=>s.trim()).filter(Boolean),
      status: document.getElementById('lnSt').value,
    });
    closeModal(); toast(existingId ? 'Локация обновлена' : 'Локация добавлена'); render();
  } catch (e) { toast(e.message, true); }
}


function openEpisodeModal(existing={}) {
  const isEdit = existing && existing.id !== undefined && existing.id !== null;
  const vis = existing.visibility || (existing.secret ? 'secret' : 'public');
  openModal(`
    <div class="card-head"><h3>${isEdit ? ('Править эпизод #' + existing.id) : 'Новый эпизод памяти'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Что произошло</span><textarea id="epText" style="min-height:110px">${esc(existing.text || existing.summary || '')}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Дата (YYYY-MM-DD)</span><input type="text" id="epDate" value="${esc(existing.date || existing.game_date || '')}"></label>
      <label class="fld"><span>Видимость</span><select id="epVis"><option value="public" ${vis==='public'?'selected':''}>Публичный</option><option value="restricted" ${vis==='restricted'?'selected':''}>Ограниченный</option><option value="secret" ${vis==='secret'?'selected':''}>Секрет</option></select></label>
    </div>
    <label class="fld"><span>Кто знает</span>${charPickerHtml('epKnown', { multi: true, includeProtagonist: true, selected: isEdit ? (existing.known_by || []) : [PROTAGONIST_ID] })}</label>
    <div class="btn-row"><button class="btn primary" onclick="saveEpisodeForm(${isEdit ? Number(existing.id) : 'null'})">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('epKnown');
}
async function saveEpisodeForm(existingId=null) {
  try {
    const url = existingId !== null ? '/panel/api/episode/edit' : '/panel/api/episode/add';
    await apiPost(url, {
      id: existingId !== null ? existingId : undefined,
      text: document.getElementById('epText').value,
      date: document.getElementById('epDate').value,
      visibility: document.getElementById('epVis').value,
      known_by: cpVal('epKnown'),
    });
    closeModal(); toast(existingId !== null ? 'Эпизод обновлён' : 'Эпизод добавлен'); render();
  } catch (e) { toast(e.message, true); }
}

function openKnowledgeModal(existing={}) {
  const vis = existing.visibility || 'secret';
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править секрет мира' : 'Новый секрет мира'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название (необязательно)</span><input type="text" id="knTitle" value="${esc(existing.title || '')}"></label>
    <label class="fld"><span>Текст секрета / правда</span><textarea id="knText">${esc(existing.text || existing.truth || existing.summary || '')}</textarea></label>
    <label class="fld"><span>Ставки (что случится, если вскроется)</span><input type="text" id="knStakes" value="${esc(existing.stakes || '')}"></label>
    <label class="fld"><span>Видимость</span><select id="knVis"><option value="secret" ${vis==='secret'?'selected':''}>Секрет</option><option value="restricted" ${vis==='restricted'?'selected':''}>Ограниченный</option><option value="public" ${vis==='public'?'selected':''}>Публичный</option></select></label>
    <label class="fld"><span>Кто знает</span>${charPickerHtml('knWho', { multi: true, includeProtagonist: true, selected: existing.known_by || [] })}</label>
    <div class="btn-row"><button class="btn primary" onclick="saveKnowledgeForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('knWho');
}
async function saveKnowledgeForm(existingId='') {
  try {
    await apiPost('/panel/api/knowledge/save', {
      id: existingId || undefined,
      title: document.getElementById('knTitle').value,
      text: document.getElementById('knText').value,
      stakes: document.getElementById('knStakes').value,
      visibility: document.getElementById('knVis').value,
      known_by: cpVal('knWho'),
    });
    closeModal(); toast(existingId ? 'Секрет обновлён' : 'Секрет сохранён'); render();
  } catch (e) { toast(e.message, true); }
}

function openLetterModal(existing={}) {
  const fromVal = existing.from || existing.sender || '';
  const toVal = existing.to_name || existing.to || PROTAGONIST_NAME;
  const bodyVal = existing.text || existing.gist || existing.said || '';
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править письмо' : 'Новое письмо'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>От кого</span><input type="text" id="ltFrom" value="${esc(fromVal)}"></label>
      <label class="fld"><span>Кому</span><input type="text" id="ltTo" value="${esc(toVal)}"></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Дата (YYYY-MM-DD)</span><input type="text" id="ltDate" value="${esc(existing.date || '')}"></label>
      <label class="fld"><span>Статус</span><select id="ltSt"><option value="delivered" ${(existing.status||'delivered')==='delivered'?'selected':''}>Доставлено</option><option value="unread" ${existing.status==='unread'?'selected':''}>Не прочитано</option><option value="answered" ${existing.status==='answered'?'selected':''}>Отвечено</option><option value="sent" ${existing.status==='sent'?'selected':''}>Отправлено</option></select></label>
    </div>
    <label class="fld"><span>Текст письма</span><textarea id="ltText">${esc(bodyVal)}</textarea></label>
    <div class="btn-row"><button class="btn primary" onclick="saveLetterForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function saveLetterForm(existingId='') {
  try {
    await apiPost('/panel/api/letter/save', {
      id: existingId || undefined,
      from: document.getElementById('ltFrom').value,
      to: document.getElementById('ltTo').value,
      date: document.getElementById('ltDate').value,
      status: document.getElementById('ltSt').value,
      text: document.getElementById('ltText').value,
    });
    closeModal(); toast(existingId ? 'Письмо обновлено' : 'Письмо сохранено'); render();
  } catch (e) { toast(e.message, true); }
}
