/* Story suggestions share the snapshot already fetched by updateTopbar. */
let storyBusy = false;
function storyBanner(s=cache.overview) {
  const items = s?.matching_story_nodes || [];
  if (!items.length) return '';
  const playing = s.active_story_nodes?.[0];
  return `<section class="card" id="storyMatches">
    <div class="card-head"><h3>Подходящие узлы для этой сцены</h3>
      <span class="badge">${s.story_mode==='auto_armed'?'Автозапуск взведённых':'Подсказки'} · ${items.length}</span></div>
    ${playing ? `<p class="item-meta">Сейчас идёт «${esc(playing.title)}». Чтобы начать другой узел, поставь этот на паузу или заверши его.</p>` : ''}
    ${items.map(n => `<div class="item-card" data-match="${esc(n.id)}">
      <div class="item-top"><div>
        <span class="item-title">${esc(n.title)}</span>
        ${n.line_title ? `<span class="item-meta">${esc(n.line_title)}</span>` : ''}
        ${n.rank ? `<span class="badge">${esc(n.rank)}</span>` : ''}
      </div>
      <div class="btn-row">
        ${playing ? '' : `<button class="btn sm primary" onclick='storyWrite(this,"node/activate-live",{node_id:${jsAttr(n.id)}},${s.active_commit})'>▶ Активировать</button>
        <button class="btn sm" onclick='storyWrite(this,"node/activate-live",{node_id:${jsAttr(n.id)},run_director:true},${s.active_commit})'>🎬 Активировать + Режиссёр</button>`}
        <button class="btn sm" ${s.story_day?'':'disabled title="Нужна игровая дата"'} onclick='storyWrite(this,"node/snooze",{node_id:${jsAttr(n.id)}},${s.active_commit})'>⏸ До завтра</button>
      </div></div>
      <div class="item-meta"><span class="badge ${n.full_match?'ok':'warn'}">${esc(n.reason)}</span>
        ${n.missing.length ? `<span>Нет в сцене · ${esc(charNamesList(n.missing))}</span>` : ''}</div>
      ${n.premise?`<div class="item-body" title="${esc(n.premise)}">${esc(n.premise)}</div>`:''}
    </div>`).join('')}
  </section>`;
}

async function storyWrite(control, op, body, expected) {
  if (storyBusy) return;
  storyBusy = true;
  control.disabled = true;
  if (body.run_director) control.textContent = 'Режиссёр готовит сцену…';
  try {
    const r = await apiPost('/panel/api/story/' + op, {...body, expected_commit:expected});
    if (cache.overview) cache.overview.active_commit = r.commit_id;
    if (op === 'node/activate-live') {
      toast('Активирован узел «' + r.title + '»');
      go('live_scene');
    } else {
      toast(op==='node/snooze' ? 'Подсказка отложена до следующего игрового дня' : 'Настройки графа сохранены');
      await render();
    }
  } catch (e) {
    toast(e.message, true);
    await render();
  } finally { storyBusy = false; control.disabled = false; }
}

function unlockedNotice(r) {
  if (r.unlocked?.length) toast('Теперь доступны · ' + r.unlocked.map(n => n.title).join(', '));
}

function storyTrace(tr) {
  if (!tr?.active_node_id && !tr?.auto_activated_node) return '';
  const plan = Number.isInteger(tr.auto_node_beats)
    ? ' · Без Режиссёра · ' + (tr.auto_node_beats ? 'Биты узла · ' + tr.auto_node_beats : 'Узел без битов')
    : tr.auto_director_fallback ? ' · Режиссёр недоступен, использованы биты узла' : '';
  return `<div class="item-meta"><span class="badge accent">${tr.auto_activated_node?'Автозапуск':'Активный узел'}</span>
    ${esc(tr.active_node_id || tr.auto_activated_node)}${plan}</div>`;
}

function storyOutcomeField(id, node) {
  const options = node.outcomes || [];
  return `<label class="fld"><span>Исход</span>${options.length ?
    `<select id="${id}">${options.map(o => `<option value="${esc(o.id)}" ${o.id===node.outcome?'selected':''}>${esc(o.label)}</option>`).join('')}</select>` :
    `<textarea id="${id}" rows="2" placeholder="Чем завершилась сцена">${esc(node.outcome||'')}</textarea>`}</label>`;
}

function storyReviewCard(n, i, check) {
  const action = {active:'Записать продвижение', paused:'Поставить на паузу', completed:'Завершить'}[n.suggested_status];
  const outcome = n.outcomes?.find(o => o.id===n.outcome)?.label || n.outcome;
  return `<div class="item-card" data-review-node="${esc(n.node_id)}">
    <div class="item-top"><label>${check}<b>${esc(action)} · ${esc(n.title)}</b></label>
    <button class="btn sm" onclick="editStoryProposal(${i})">✎ Править</button></div>
    ${outcome?`<div class="item-body">Исход · ${esc(outcome)}</div>`:''}
    ${n.progress?`<div class="item-body">${esc(n.progress)}</div>`:''}
    <div class="item-meta">${esc(n.reason)}</div>
  </div>`;
}

function editStoryProposal(i) {
  const n = cache.reviewDraft.output.step2.story_node_updates[i];
  openModal(`<div class="card-head"><h3>${esc(n.title)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    ${n.suggested_status==='completed'?storyOutcomeField('proposalOutcome',n):''}
    <label class="fld"><span>Что сыграно</span><textarea id="proposalProgress">${esc(n.progress)}</textarea></label>
    <label class="fld"><span>Основание в сцене</span><textarea id="proposalReason">${esc(n.reason)}</textarea></label>
    <button class="btn primary" onclick="saveStoryProposal(${i})">Сохранить в черновике</button>`);
}

async function saveStoryProposal(i) {
  const job = cache.reviewDraft;
  const draft = structuredClone(job.output);
  const n = draft.step2.story_node_updates[i];
  n.outcome = document.getElementById('proposalOutcome')?.value.trim() || '';
  n.progress = document.getElementById('proposalProgress').value.trim();
  n.reason = document.getElementById('proposalReason').value.trim();
  if (!n.reason || n.suggested_status==='completed' && !n.outcome || n.suggested_status==='active' && !n.progress)
    return toast('Нужны основание и результат сцены.', true);
  try {
    await apiPost('/panel/api/review/draft-edit', {job_id:job.id, draft});
    closeModal(); toast('Предложение обновлено'); render();
  } catch (e) { toast(e.message, true); }
}
