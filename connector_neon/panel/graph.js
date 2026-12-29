/* ===================== 11. STORYLINES, GRAPH & LLM SCREENWRITER ===================== */
const SW_TASK_LABELS = {
  skeleton: 'Шаг 1: Скелет сцен',
  detail: 'Шаг 2: Проработка битов',
  build: 'Полная сборка (1 шаг)',
  revise: 'Перестройка по сыгранному',
  close: 'Подведение итога',
};

let storyReadyOnly = false;
async function renderStoryGraphView(app) {
  const data = await apiGet('/panel/api/story/graph');
  cache.story = data;
  const linesMap = data.lines || {};
  const lines = Object.values(linesMap);
  if (storyLineFilter !== 'all' && !linesMap[storyLineFilter]) {
    storyLineFilter = 'all';
  }
  const selLine = storyLineFilter !== 'all' ? linesMap[storyLineFilter] : null;
  const allNodes = Object.values(data.nodes || {});
  const scoped = allNodes.filter(n => {
    if (storyLineFilter !== 'all' && n.line_id !== storyLineFilter) return false;
    if (storyKindFilter !== 'all' && n.kind !== storyKindFilter) return false;
    return true;
  });

  const ready = scoped.filter(n => n.ready);
  const filtered = storyReadyOnly ? ready : scoped;
  const selLineNodes = selLine ? allNodes.filter(n => n.line_id === selLine.id) : [];
  const selHasSkeletonOnly = selLineNodes.some(n => n.status !== 'completed' && n.status !== 'cancelled' && !(n.beats || []).length);

  app.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div class="btn-row">
          <select style="width:240px" onchange="storyLineFilter=this.value;render()">
            <option value="all" ${storyLineFilter==='all'?'selected':''}>Все линейки (${lines.length})</option>
            ${lines.map(l => `<option value="${esc(l.id)}" ${storyLineFilter===l.id?'selected':''}>${esc(l.title)}</option>`).join('')}
          </select>
          <select style="width:140px" onchange="storyKindFilter=this.value;render()">
            <option value="all" ${storyKindFilter==='all'?'selected':''}>Все типы</option>
            <option value="scene" ${storyKindFilter==='scene'?'selected':''}>Сцена (scene)</option>
            <option value="plot" ${storyKindFilter==='plot'?'selected':''}>Сюжет (plot)</option>
            <option value="support" ${storyKindFilter==='support'?'selected':''}>Support</option>
          </select>
          <button class="btn sm ${storyMode==='graph'?'primary':''}" onclick="storyMode='graph';render()">🗺️ Граф</button>
          <button class="btn sm ${storyMode==='list'?'primary':''}" onclick="storyMode='list';render()">📋 Список</button>
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick="openLineModal()">+ Линейка</button>
          <button class="btn sm" onclick="openNodeModal()">+ Узел</button>
          <button class="btn primary sm" onclick="openScreenwriterModal()">✨ LLM-сценарист</button>
        </div>
      </div>
      <div class="btn-row" style="margin-bottom:8px">
        <button class="btn sm ${storyReadyOnly?'primary':''}" aria-pressed="${storyReadyOnly}" onclick="storyReadyOnly=!storyReadyOnly;render()">Готовы к запуску (${ready.length})</button>
        <select style="width:auto" aria-label="Режим запуска" onchange="storyWrite(this,'settings',{mode:this.value},${data.commit_id})">
          <option value="suggest" ${data.mode==='suggest'?'selected':''}>Подсказывать</option>
          <option value="auto_armed" ${data.mode==='auto_armed'?'selected':''}>Автозапуск взведённых</option>
        </select>
        <span class="item-meta">${data.mode==='auto_armed'?'Если все участники в сцене и нет активного узла, Писатель сразу получит замысел и биты узла. Режиссёр запускается вручную.':'Взведённые узлы идут первыми. Запускаешь ты.'}</span>
      </div>
      ${selLine ? `
        <div class="item-card" style="margin-top:8px;margin-bottom:8px;background:var(--bg2)">
          <div class="item-top">
            <div>
              <span class="badge accent">Линейка</span>
              <span class="item-title" style="margin-left:6px">${esc(selLine.title)}</span>
              <span id="storyLineNodesCount" style="font-size:12px;color:var(--muted);margin-left:8px">(${selLineNodes.length} узл.)</span>
            </div>
            <div class="btn-row">
              ${selHasSkeletonOnly ? `<button class="btn sm primary" onclick="openScreenwriterModal('detail')">✨ Шаг 2: Проработать биты</button>` : ''}
              <button class="btn sm" onclick='openLineModal(${jsAttr(selLine)})'>✏️ Править линейку</button>
              <button class="btn sm purple" onclick='openQuestFromGraphModal("line",${jsAttr(selLine.id)},${jsAttr(selLine.title)})'>📜 В живой квест</button>
              <button class="btn sm bad" onclick='deleteStoryLine(${jsAttr(selLine.id)},${jsAttr(selLine.title)})'>🗑️ Удалить линейку</button>
            </div>
          </div>
          ${selLine.brief ? `<div class="item-body" style="font-size:12.5px;margin-top:4px">${esc(selLine.brief)}</div>` : ''}
          ${(selLine.people || []).length ? `<div class="item-meta"><span>Участники линейки: ${esc(charNamesList(selLine.people))}</span></div>` : ''}
        </div>
      ` : ''}
      <div style="font-size:12px;color:var(--muted)">Узлов показано: <b id="storyShownCount">${filtered.length}</b> из <span id="storyTotalCount">${allNodes.length}</span> · Перетаскивай карточки на графе — позиции сохраняются автоматически без коммитов памяти.</div>
    </div>

    ${storyMode === 'graph' ? '<div id="graphWrap" class="graph-wrap"><div id="graphStage" class="graph-stage"><svg id="graphSvg" class="graph-svg"></svg></div></div>' : renderStoryList(filtered, linesMap)}
    ${(data.drafts || []).filter(d => d.status === 'ready').length ? renderScreenwriterDrafts(data.drafts.filter(d => d.status === 'ready'), linesMap) : ''}
  `;
  if (storyMode === 'graph') mountStoryGraph(filtered, (data.board && data.board.positions) || {});
}

function renderStoryList(nodes, linesMap) {
  if (!nodes.length) return '<div class="card"><div class="empty">Узлов в этом фильтре нет</div></div>';
  return '<div class="card">' + nodes.map(n => {
    const beats = n.beats || [];
    const outcomes = n.outcomes || [];
    const reqs = n.requires || [];
    return `
      <div class="item-card" data-node-id="${esc(n.id)}">
        <div class="item-top">
          <div>
            <span class="badge ${n.status==='active'?'accent':(n.status==='completed'?'ok':(n.ready?'ok':'warn'))}">${esc(n.status)}</span>
            ${n.armed&&n.status==='prepared'?'<span class="badge warn">Взведён</span>':''}
            <span class="badge purple">${esc(n.kind)}${n.rank ? ' ' + esc(n.rank) : ''}</span>
            <span class="badge">${beats.length ? beats.length + ' бит.' : 'скелет'}</span>
            <span class="item-title" style="margin-left:6px">${esc(n.title)}</span>
          </div>
          <div class="btn-row">
            ${n.status === 'prepared' ? `<button class="btn sm" onclick='storyWrite(this,"node/arm",{node_id:${jsAttr(n.id)},armed:${!n.armed}},${cache.story.commit_id})'>${n.armed?'Снять взвод':'Взвести'}</button>` : ''}
            ${n.status !== 'active' && n.status !== 'completed' ? `<button class="btn sm primary" onclick='setNodeStatus(${jsAttr(n.id)},"active")'>▶ Запустить</button>` : ''}
            ${n.status === 'active' ? `<button class="btn sm" onclick='setNodeStatus(${jsAttr(n.id)},"paused")'>⏸ Пауза</button>` : ''}
            ${n.status !== 'completed' ? `<button class="btn sm ok" onclick='openCompleteNodeModal(${jsAttr(n)})'>✓ Завершить</button>` : ''}
            <button class="btn sm" onclick='openNodeModal(${jsAttr(n)})'>✏️ Править</button>
            <button class="btn sm purple" onclick='openQuestFromGraphModal("node",${jsAttr(n.id)},${jsAttr(n.title)})'>📜 В квест</button>
            <button class="btn sm bad" onclick='deleteStoryNode(${jsAttr(n.id)},${jsAttr(n.title)})'>🗑️</button>
          </div>
        </div>
        ${n.premise ? `<div class="item-body" style="font-size:13px">${esc(n.premise)}</div>` : ''}
        ${beats.length ? `<ul style="margin:6px 0 6px 18px;font-size:12.5px;color:var(--fg)">${beats.map(b => `<li>${esc(b.text || b)}</li>`).join('')}</ul>` : ''}
        ${n.boundaries ? `<div style="font-size:12px;color:var(--warn);margin-top:4px">🛡️ Границы агентности: ${esc(n.boundaries)}</div>` : ''}
        ${outcomes.length ? `<div style="font-size:12px;color:var(--muted);margin-top:4px">🔀 Исходы: ${outcomes.map(o => `<span class="badge" style="margin-right:4px">${esc(o.label)} (${esc(o.id)})</span>`).join('')}</div>` : ''}
        <div class="item-meta">
          <span>Линейка: ${esc((linesMap[n.line_id] || {}).title || '—')}</span>
          <span>ID: <code>${esc(n.id)}</code></span>
          ${reqs.length ? `<span>После: ${reqs.map(r => esc(r.id) + (r.outcome ? ':' + esc(r.outcome) : '')).join(', ')}</span>` : ''}
          ${(n.participants || []).length ? `<span>Участники: ${esc(charNamesList(n.participants))}</span>` : ''}
          ${n.outcome ? `<span>Исход: <b>${esc(n.outcome)}</b></span>` : ''}
          ${n.status==='completed' ? `<span>Завершён · ${esc(n.completed_at||'дата неизвестна')}</span>` : ''}
          ${n.progress ? `<span>Сыграно · ${esc(n.progress)}</span>` : ''}
          ${n.snoozed_until_day && n.snoozed_until_day>=cache.story.current_day ? '<span>Отложен до завтра</span>' : ''}
        </div>
      </div>
    `;
  }).join('') + '</div>';
}

function mountStoryGraph(nodes, savedPos) {
  const stage = document.getElementById('graphStage');
  const svg = document.getElementById('graphSvg');
  if (!stage || !svg) return;
  if (window._graphDragAbort) {
    try { window._graphDragAbort.abort(); } catch (e) {}
  }
  const ac = new AbortController();
  window._graphDragAbort = ac;

  const visible = nodes;
  const pos = {};
  visible.forEach((n, idx) => {
    if (savedPos[n.id]) pos[n.id] = { x: savedPos[n.id].x, y: savedPos[n.id].y };
    else pos[n.id] = { x: 36 + (idx % 4) * 275, y: 36 + Math.floor(idx / 4) * 165 };
  });
  let maxX = 1100, maxY = 640;
  Object.values(pos).forEach(p => { maxX = Math.max(maxX, p.x + 280); maxY = Math.max(maxY, p.y + 190); });
  stage.style.width = maxX + 'px';
  stage.style.height = maxY + 'px';

  function drawEdges() {
    const linesHtml = [];
    const curNodes = (cache.story && cache.story.nodes) || {};
    const liveVis = visible.filter(n => curNodes[n.id]);
    const visSet = new Set(liveVis.map(n => n.id));
    liveVis.forEach(n => {
      const liveN = curNodes[n.id] || n;
      (liveN.requires || []).forEach(r => {
        if (!visSet.has(r.id)) return;
        const p1 = pos[r.id], p2 = pos[n.id];
        if (!p1 || !p2) return;
        const x1 = p1.x + 215, y1 = p1.y + 48, x2 = p2.x, y2 = p2.y + 48, cx = (x1 + x2) / 2;
        const dashed = (liveN.relative_to && liveN.relative_to.id === r.id) ? 'stroke-dasharray="6,4"' : '';
        linesHtml.push(`<path d="M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}" stroke="#58a6ff" stroke-width="2" fill="none" ${dashed} opacity="0.65" />`);
        if (r.outcome) {
          const lx = (x1 + x2) / 2, ly = (y1 + y2) / 2 - 6;
          linesHtml.push(`<text x="${lx}" y="${ly}" fill="#8b949e" font-size="10" text-anchor="middle">${esc(r.outcome)}</text>`);
        }
      });
    });
    svg.innerHTML = linesHtml.join('');
  }
  window._storyRedrawEdges = drawEdges;

  visible.forEach(n => {
    const div = document.createElement('div');
    const stClass = n.status === 'active' ? 'st-active' : (n.status === 'completed' ? 'st-completed' : (n.ready ? 'st-ready' : 'st-waiting'));
    const bCount = (n.beats || []).length;
    div.className = 'gnode ' + stClass;
    div.dataset.nodeId = n.id;
    div.style.left = pos[n.id].x + 'px';
    div.style.top = pos[n.id].y + 'px';
    div.innerHTML = `
      <div style="display:flex;justify-content:space-between;gap:4px">
        <span class="badge purple">${esc(n.kind)}${n.rank?' '+esc(n.rank):''}</span>
        <span class="badge ${bCount?'':'warn'}">${bCount ? bCount + ' бит.' : 'скелет'}</span>
      </div>
      <div class="gnode-title">${n.armed&&n.status==='prepared'?'⏳ ':''}${esc(n.title)}</div>
      <div class="btn-row" style="margin-top:6px">
        ${n.status!=='active'&&n.status!=='completed' ? `<button class="btn sm primary" onclick='event.stopPropagation();setNodeStatus(${jsAttr(n.id)},"active")' title="Запустить">▶</button>` : ''}
        ${n.status==='prepared' ? `<button class="btn sm" title="${n.armed?'Снять взвод':'Взвести'}" onclick='event.stopPropagation();storyWrite(this,"node/arm",{node_id:${jsAttr(n.id)},armed:${!n.armed}},${cache.story.commit_id})'>${n.armed?'★':'☆'}</button>` : ''}
        <button class="btn sm" onclick='event.stopPropagation();openNodeModal(${jsAttr(n)})' title="Править">✏️</button>
        ${n.status!=='completed' ? `<button class="btn sm ok" onclick='event.stopPropagation();openCompleteNodeModal(${jsAttr(n)})' title="Завершить">✓</button>` : ''}
        <button class="btn sm bad" onclick='event.stopPropagation();deleteStoryNode(${jsAttr(n.id)},${jsAttr(n.title)})' title="Удалить узел">🗑️</button>
      </div>`;
    let dragging = false, ox = 0, oy = 0;
    div.addEventListener('mousedown', (e) => {
      if (e.target.tagName === 'BUTTON') return;
      dragging = true; ox = e.clientX - pos[n.id].x; oy = e.clientY - pos[n.id].y;
    });
    window.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      pos[n.id].x = Math.max(12, e.clientX - ox);
      pos[n.id].y = Math.max(12, e.clientY - oy);
      div.style.left = pos[n.id].x + 'px';
      div.style.top = pos[n.id].y + 'px';
      drawEdges();
    }, { signal: ac.signal });
    window.addEventListener('mouseup', () => {
      if (!dragging) return;
      dragging = false;
      apiPost('/panel/api/story/board', { positions: { ...(savedPos || {}), ...pos } }).catch(() => {});
    }, { signal: ac.signal });
    stage.appendChild(div);
  });
  drawEdges();
}

async function setNodeStatus(nodeId, status, outcome='') {
  try {
    const snapshot = currentView==='story_graph' ? cache.story : cache.liveScene;
    const r = await apiPost('/panel/api/story/node/status', { node_id: nodeId, status, outcome, expected_commit:snapshot.commit_id });
    unlockedNotice(r);
    toast(status === 'active' ? 'Узел запущен в живую сцену!' : 'Статус узла обновлён');
    if (status === 'active') go('live_scene'); else render();
  } catch (e) { toast(e.message, true); }
}

async function deleteStoryNode(nodeId, title='') {
  if (!confirm(`Удалить узел «${title || nodeId}»? Зависимости на него у других узлов будут очищены.`)) return;
  try {
    await apiPost('/panel/api/story/node/delete', { node_id: nodeId });
    closeModal();
    toast('Узел удалён');
    render();
  } catch (e) { toast(e.message, true); }
}

async function deleteStoryLine(lineId, title='') {
  if (!confirm(`Удалить линейку «${title || lineId}» вместе со всеми её узлами и черновиками?`)) return;
  try {
    const r = await apiPost('/panel/api/story/line/delete', { line_id: lineId });
    if (storyLineFilter === lineId) storyLineFilter = 'all';
    closeModal();
    toast(`Линейка удалена (узлов: ${r.removed_nodes || 0})`);
    render();
  } catch (e) { toast(e.message, true); }
}

function openCompleteNodeModal(node) {
  openModal(`
    <div class="card-head"><h3>Завершить узел: ${esc(node.title)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="item-meta">Игровая дата · ${esc((currentView==='story_graph'?cache.story.current_day:cache.overview.story_day)||'неизвестна, останется пустой')}</div>
    ${storyOutcomeField('cnOut',node)}
    <div class="btn-row"><button class="btn primary" onclick='setNodeStatus(${jsAttr(node.id)},"completed",document.getElementById("cnOut").value);closeModal()'>Завершить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}

function openLineModal(l={}) {
  const isEdit = Boolean(l && l.id);
  openModal(`
    <div class="card-head"><h3>${isEdit ? 'Редактировать линейку' : 'Новая сюжетная линейка'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название линейки</span><input type="text" id="nlTitle" value="${esc(l.title || '')}" placeholder="Например: Восстание Лонато"></label>
    <label class="fld"><span>Замысел / бриф (для LLM-сценариста)</span><textarea id="nlBrief" rows="4">${esc(l.brief || '')}</textarea></label>
    <label class="fld"><span>Ключевые персонажи</span>${charPickerHtml('nlPeople', { multi: true, selected: l.people || [] })}</label>
    <div class="btn-row">
      <button class="btn primary" onclick="saveLineForm('${esc(l.id || '')}')">${isEdit ? 'Сохранить' : 'Создать'}</button>
      ${isEdit ? `<button class="btn bad" onclick='deleteStoryLine(${jsAttr(l.id)},${jsAttr(l.title || '')})'>🗑️ Удалить линейку</button>` : ''}
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  mountCharPicker('nlPeople');
}
function openNewLineModal() { openLineModal({}); }
async function saveLineForm(existingId='') {
  try {
    const r = await apiPost('/panel/api/story/line/save', {
      id: existingId || undefined,
      title: document.getElementById('nlTitle').value,
      brief: document.getElementById('nlBrief').value,
      people: cpVal('nlPeople'),
    });
    if (r.line_id) storyLineFilter = r.line_id;
    closeModal(); toast(existingId ? 'Линейка обновлена' : 'Линейка создана'); render();
  } catch (e) { toast(e.message, true); }
}

function openNodeModal(n={}) {
  const lines = Object.values((cache.story && cache.story.lines) || {});
  const beatsText = (n.beats || []).map(b => b.text || b).join('\n');
  const defLine = n.line_id !== undefined ? n.line_id : (storyLineFilter !== 'all' ? storyLineFilter : '');
  const defKind = n.kind || 'scene';
  openModal(`
    <div class="card-head"><h3>${n.id ? 'Редактировать узел' : 'Новый сюжетный узел'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Линейка</span><select id="ndLine"><option value="">Без линейки</option>${lines.map(l => `<option value="${esc(l.id)}" ${defLine===l.id?'selected':''}>${esc(l.title)}</option>`).join('')}</select></label>
      <label class="fld"><span>Тип</span><select id="ndKind"><option value="scene" ${defKind==='scene'?'selected':''}>Сцена (scene)</option><option value="plot" ${defKind==='plot'?'selected':''}>Сюжет (plot)</option><option value="support" ${defKind==='support'?'selected':''}>Support</option></select></label>
    </div>
    <label class="fld"><span>Название узла</span><input type="text" id="ndTitle" value="${esc(n.title || '')}"></label>
    <label class="fld"><span>Ситуация / замысел (premise)</span><textarea id="ndPrem" rows="3">${esc(n.premise || '')}</textarea></label>
    <label class="fld"><span>Биты сцены (внешние события и давление NPC, по одному на строку)</span><textarea id="ndBeats" rows="4">${esc(beatsText)}</textarea></label>
    <label class="fld"><span>Границы агентности (boundaries — что нельзя решать за игрока)</span><textarea id="ndBound" rows="2">${esc(n.boundaries || '')}</textarea></label>
    <label class="fld"><span>Участники</span>${charPickerHtml('ndPart', { multi: true, includeProtagonist: true, selected: n.participants || [] })}</label>
    <label class="fld"><span>Подходящие места через запятую</span><input id="ndPlaces" value="${esc((n.place_hints||[]).join(', '))}"></label>
    <div class="two-col">
      <label class="fld"><span>С даты</span><input id="ndStart" placeholder="ГГГГ-ММ-ДД" value="${esc(n.starts_at||'')}"></label>
      <label class="fld"><span>По дату включительно</span><input id="ndEnd" placeholder="ГГГГ-ММ-ДД" value="${esc(n.ends_at||'')}"></label>
    </div>
    <label class="fld"><span>Дней после прошлого узла линейки</span><input id="ndCooldown" type="number" min="0" value="${esc(n.cooldown_days||0)}"></label>
    <div class="btn-row">
      <button class="btn primary" onclick="saveNodeForm('${esc(n.id || '')}')">Сохранить</button>
      ${n.id ? `<button class="btn bad" onclick='deleteStoryNode(${jsAttr(n.id)},${jsAttr(n.title || '')})'>🗑️ Удалить узел</button>` : ''}
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  mountCharPicker('ndPart');
}
function editedNodeBeats(original, text) {
  if (!original.length) return text;
  if (text === original.map(b => b.text || b).join('\n')) return original;
  // A line edit must not erase the criteria or pins of other, unchanged steps.
  const unused = original.slice();
  const ids = new Set(original.map(b => b.id));
  let next = 1;
  return text.split('\n').map(s => s.trim()).filter(Boolean).map(line => {
    const index = unused.findIndex(b => b.text === line);
    if (index >= 0) return unused.splice(index, 1)[0];
    while (ids.has('b' + next)) next++;
    return {id:'b' + next++, text:line};
  });
}
async function saveNodeForm(existingId) {
  try {
    const original = cache.story?.nodes?.[existingId]?.beats || [];
    const text = document.getElementById('ndBeats').value;
    await apiPost('/panel/api/story/node/save', {
      id: existingId || undefined,
      line_id: document.getElementById('ndLine').value,
      kind: document.getElementById('ndKind').value,
      title: document.getElementById('ndTitle').value,
      premise: document.getElementById('ndPrem').value,
      beats: editedNodeBeats(original, text),
      boundaries: document.getElementById('ndBound').value,
      participants: cpVal('ndPart'),
      place_hints: document.getElementById('ndPlaces').value.split(','),
      starts_at: document.getElementById('ndStart').value.trim(),
      ends_at: document.getElementById('ndEnd').value.trim(),
      cooldown_days: document.getElementById('ndCooldown').value,
    });
    closeModal(); toast('Узел сохранён'); render();
  } catch (e) { toast(e.message, true); }
}

function swDefaultTaskForLine(lineId) {
  const allNodes = Object.values((cache.story && cache.story.nodes) || {});
  const lNodes = allNodes.filter(n => n.line_id === lineId);
  if (!lNodes.length) return 'skeleton';
  const hasOpenEmptyBeats = lNodes.some(n => n.status !== 'completed' && n.status !== 'cancelled' && !(n.beats || []).length);
  return hasOpenEmptyBeats ? 'detail' : 'revise';
}
function syncSwTaskDefault() {
  const lEl = document.getElementById('swLine');
  const tEl = document.getElementById('swTask');
  if (lEl && tEl) tEl.value = swDefaultTaskForLine(lEl.value);
}

function openScreenwriterModal(forcedTask='') {
  const lines = Object.values((cache.story && cache.story.lines) || {});
  if (!lines.length) { toast('Сначала создай сюжетную линейку', true); return; }
  const defLine = (storyLineFilter !== 'all' && lines.some(l => l.id === storyLineFilter)) ? storyLineFilter : lines[0].id;
  const defTask = forcedTask || swDefaultTaskForLine(defLine);
  openModal(`
    <div class="card-head"><h3>✨ LLM-сценарист (2 шага · Draft + Dry-Run)</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Сюжетная линейка</span><select id="swLine" onchange="syncSwTaskDefault()">${lines.map(l => `<option value="${esc(l.id)}" ${l.id===defLine?'selected':''}>${esc(l.title)}</option>`).join('')}</select></label>
    <label class="fld"><span>Режим работы</span><select id="swTask">
      <option value="skeleton" ${defTask==='skeleton'?'selected':''}>Шаг 1: Скелет сцен и развилок (4–6 узлов, без битов)</option>
      <option value="detail" ${defTask==='detail'?'selected':''}>Шаг 2: Проработать биты и границы агентности</option>
      <option value="revise" ${defTask==='revise'?'selected':''}>Перестроить открытые узлы по сыгранному</option>
      <option value="close" ${defTask==='close'?'selected':''}>Подвести итог и записать хронику</option>
      <option value="build" ${defTask==='build'?'selected':''}>Быстро: полная сборка за 1 шаг</option>
    </select></label>
    <label class="fld"><span>Пожелания / акцент (опционально)</span><textarea id="swHint" rows="3" placeholder="Например: 5 сцен, акцент на трении между Димитрием и Феликсом, дать возможность мирного исхода..."></textarea></label>
    <div style="font-size:12px;color:var(--muted);margin-bottom:12px">Сценарист получает карточки персонажей, отношения, активные конфликты, недавние события и предпосылку кампании. Сначала строится черновик и проверяется валидатором — в память ничего не запишется без твоего подтверждения.</div>
    <div class="btn-row"><button class="btn primary" id="btnSwRun" onclick="runScreenwriter()">Запустить сценариста</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function runScreenwriter() {
  const btn = document.getElementById('btnSwRun');
  if (btn) { btn.disabled = true; btn.textContent = 'Генерация черновика…'; }
  try {
    const lid = document.getElementById('swLine').value;
    await apiPost('/panel/api/story/screenwriter/run', {
      line_id: lid,
      task: document.getElementById('swTask').value,
      hint: (document.getElementById('swHint') || {}).value || '',
    });
    storyLineFilter = lid;
    closeModal(); toast('Черновик сценариста готов!'); render();
  } catch (e) { toast(e.message, true); if (btn) { btn.disabled = false; btn.textContent = 'Запустить сценариста'; } }
}

function renderScreenwriterDrafts(drafts, linesMap={}) {
  return drafts.map(d => {
    const lineTitle = (linesMap[d.line_id] || {}).title || d.line_id;
    const taskLabel = SW_TASK_LABELS[d.task] || d.task;
    const ops = (d.draft && d.draft.ops) || [];
    return `
      <div class="card" style="border-color:var(--purple);margin-top:16px">
        <div class="card-head">
          <div>
            <h3>✨ Черновик: ${esc(lineTitle)}</h3>
            <div style="font-size:12px;color:var(--muted)">${esc(taskLabel)} · <code>${esc(d.id)}</code></div>
          </div>
          <div class="btn-row">
            <button class="btn primary sm" onclick="takeScreenwriterDraft('${esc(d.id)}','${esc(d.task)}')">✓ Принять отмеченные</button>
            <button class="btn bad sm" onclick="discardScreenwriterDraft('${esc(d.id)}')">✕ Отклонить</button>
          </div>
        </div>
        ${d.draft && d.draft.summary ? `<div style="margin-bottom:10px;font-size:13.5px">${esc(d.draft.summary)}</div>` : ''}
        ${ops.map(o => {
          const raw = o.raw || {};
          const after = (o.result && o.result.after) || raw.node || raw.patch || {};
          const title = after.title || (raw.node && raw.node.title) || raw.node_id || raw.text || '';
          const nid = after.id || raw.node_id || (raw.node && raw.node.id) || '';
          const beats = after.beats || (raw.node && raw.node.beats) || (raw.patch && raw.patch.beats) || [];
          const outcomes = after.outcomes || (raw.node && raw.node.outcomes) || (raw.patch && raw.patch.outcomes) || [];
          const reqs = after.requires || (raw.node && raw.node.requires) || [];
          const parts = after.participants || (raw.node && raw.node.participants) || (raw.patch && raw.patch.participants) || [];
          const prem = after.premise || (raw.node && raw.node.premise) || (raw.patch && raw.patch.premise) || '';
          const bound = after.boundaries || (raw.node && raw.node.boundaries) || (raw.patch && raw.patch.boundaries) || '';
          return `
            <div class="item-card" style="opacity:${o.ok ? '1' : '0.7'}">
              <div class="item-top">
                <label style="display:flex;align-items:center;gap:8px;cursor:${o.ok?'pointer':'not-allowed'}">
                  <input type="checkbox" class="swOpPick_${esc(d.id)}" value="${o.index}" ${o.ok ? 'checked' : 'disabled'}>
                  <span class="badge ${o.ok?'ok':'bad'}">${o.ok ? 'OK' : 'Ошибка: ' + esc(o.error)}</span>
                  <span class="badge accent">${esc(raw.op || '?')}</span>
                  ${after.kind ? `<span class="badge purple">${esc(after.kind)}</span>` : ''}
                  <span class="item-title">${esc(title)}</span>
                  ${nid ? `<code style="font-size:11px;color:var(--muted)">${esc(nid)}</code>` : ''}
                </label>
              </div>
              ${prem ? `<div class="item-body" style="font-size:13px;margin-top:4px">${esc(prem)}</div>` : ''}
              ${beats.length ? `<ul style="margin:6px 0 6px 24px;font-size:12.5px">${beats.map(b => `<li>${esc(b.text || b)}</li>`).join('')}</ul>` : (raw.op === 'add' ? '<div style="font-size:11.5px;color:var(--muted);margin-top:4px">Биты пустые (заполнятся на Шаге 2)</div>' : '')}
              ${bound ? `<div style="font-size:12px;color:var(--warn);margin-top:4px">🛡️ Границы: ${esc(bound)}</div>` : ''}
              <div class="item-meta" style="margin-top:4px">
                ${parts.length ? `<span>Участники: ${esc(charNamesList(parts))}</span>` : ''}
                ${reqs.length ? `<span>После: ${reqs.map(r => esc(r.id) + (r.outcome ? ':' + esc(r.outcome) : '')).join(', ')}</span>` : ''}
                ${outcomes.length ? `<span>Исходы: ${outcomes.map(x => esc(x.label || x.id)).join(' / ')}</span>` : ''}
              </div>
            </div>
          `;
        }).join('')}
      </div>
    `;
  }).join('');
}
async function takeScreenwriterDraft(draftId, task='') {
  const boxes = Array.from(document.querySelectorAll('.swOpPick_' + draftId));
  const picks = boxes.filter(b => b.checked).map(b => Number(b.value));
  if (!picks.length) { toast('Не выбрано ни одной операции', true); return; }
  try {
    const r = await apiPost('/panel/api/story/screenwriter/take', { draft_id: draftId, picks });
    if (task === 'skeleton') {
      toast('Скелет применён (точка #' + r.commit_id + '). Можно подправить узлы и запустить Шаг 2 (биты)!');
    } else {
      toast('Черновик применён (точка #' + r.commit_id + ')');
    }
    render();
  } catch (e) { toast(e.message, true); }
}
async function discardScreenwriterDraft(draftId) {
  try {
    await apiPost('/panel/api/story/screenwriter/discard', { draft_id: draftId });
    toast('Черновик отклонён');
    render();
  } catch (e) { toast(e.message, true); }
}
