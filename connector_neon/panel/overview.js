/* ===================== 1. OVERVIEW ===================== */
async function renderOverview(app) {
  const dayBanner = await dayTickBanner();
  const s = cache.overview || await apiGet('/panel/api/state');
  const c = s.counts || {};
  const savedScene = s.scene || {};
  const loc = s.place_key || savedScene.location || 'Не задано';
  const ri = s.roster_info || { in_game: [], effective: savedScene.present || [], manual_added: [], manual_removed: [], has_overrides: false };

  app.innerHTML = `
    ${dayBanner}
    <div id="storySuggestionSlot">${storyBanner(s)}</div>
    <div class="stats-grid">
      <div class="stat-card" onclick="go('characters')"><div class="stat-num">${c.characters ?? 0}</div><div class="stat-lbl">Досье NPC</div></div>
      <div class="stat-card" onclick="go('characters')"><div class="stat-num">${c.beliefs ?? 0}</div><div class="stat-lbl">Убеждения</div></div>
      <div class="stat-card" onclick="go('hooks')"><div class="stat-num">${c.hooks_active ?? 0} <span style="font-size:14px;color:var(--muted)">/ ${c.hooks_total ?? 0}</span></div><div class="stat-lbl">Активные поводы</div></div>
      <div class="stat-card" onclick="go('world',{subtab:'episodes'})"><div class="stat-num">${c.episodes ?? 0}</div><div class="stat-lbl">Эпизоды памяти</div></div>
      <div class="stat-card" onclick="go('world',{subtab:'rumors'})"><div class="stat-num">${c.rumors ?? 0}</div><div class="stat-lbl">Слухи мира</div></div>
      <div class="stat-card" onclick="go('hooks',{subtab:'commitments'})"><div class="stat-num">${c.commitments ?? 0}</div><div class="stat-lbl">Обязательства</div></div>
    </div>

    <div class="two-col">
      <div class="card">
        <div class="card-head">
          <h2>Текущая сцена</h2>
          <div class="btn-row">
            ${storyLengthSelectHtml(s.story_length_mode)}
            <button class="btn sm primary" onclick="go('live_scene')">🎬 Живая сцена</button>
            <button class="btn sm" onclick="openSceneEditor()">✏️ Локация и теги</button>
          </div>
        </div>
        <div style="margin-bottom:8px;"><span class="badge accent">Локация</span> <b>${esc(loc)}</b></div>
        ${savedScene.clock ? `<div style="margin-bottom:10px;"><span class="badge">Время</span> ${esc(savedScene.clock)}</div>` : ''}
        ${renderRosterStrip(ri, loc)}
      </div>

      <div class="card">
        <div class="card-head">
          <h2>Последние разборы</h2>
          <button class="btn primary sm" onclick="go('review')">Перейти к разбору</button>
        </div>
        ${(s.recent_jobs || []).length ? s.recent_jobs.map(j => `
          <div class="item-card" style="margin-bottom:8px;cursor:pointer" onclick="go('review')">
            <div class="item-top">
              <span class="item-title">${esc(j.id)}</span>
              <span class="badge ${j.status==='accepted'?'ok':(j.status==='draft'?'warn':(j.status==='failed'?'bad':''))}">${esc(j.status)}</span>
            </div>
            <div class="item-meta"><span>Точка #${j.commit_id}</span><span>${esc(j.created_at)}</span></div>
          </div>
        `).join('') : '<div class="empty">Разборов ещё не запускалось</div>'}
      </div>
    </div>
  `;
}

function openSceneEditor() {
  const sc = (cache.overview && cache.overview.scene) || {};
  openModal(`
    <div class="card-head"><h3>Редактор базовой сцены</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Локация</span><input type="text" id="scLoc" value="${esc(sc.location || '')}"></label>
    <label class="fld"><span>Игровое время</span><input type="text" id="scClock" value="${esc(sc.clock || '')}"></label>
    <label class="fld"><span>Присутствующие NPC (фоллбэк, если нет заголовка AIR)</span>${charPickerHtml('scPres', { multi: true, selected: sc.present || [] })}</label>
    <label class="fld"><span>Теги обстановки (lecture, formal, combat, private)</span><input type="text" id="scTags" value="${esc((sc.context_tags || []).join(', '))}"></label>
    <div class="btn-row"><button class="btn primary" onclick="saveScene()">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('scPres');
}
async function saveScene() {
  try {
    await apiPost('/panel/api/scene/update', {
      location: document.getElementById('scLoc').value,
      clock: document.getElementById('scClock').value,
      present: cpVal('scPres'),
      context_tags: document.getElementById('scTags').value.split(',').map(s=>s.trim()).filter(Boolean),
    });
    closeModal(); toast('Сцена обновлена'); render();
  } catch (e) { toast(e.message, true); }
}
