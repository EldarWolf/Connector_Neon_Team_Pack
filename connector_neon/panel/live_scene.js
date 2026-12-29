/* ===================== 2. LIVE SCENE (DIRECTOR + CORRECTOR + BEATS + NPC_STATE) ===================== */
function directorRunInfo(dm) {
  if (!dm) return '';
  const lines = [];
  if (dm.elapsed_seconds != null) {
    const stats = [`${Number(dm.elapsed_seconds).toLocaleString('ru-RU')} с`];
    if (dm.llm_calls) {
      stats.push(`Вызовов LLM · ${Number(dm.llm_calls)}`);
      stats.push(dm.total_usd == null ? 'Полная цена неизвестна' : `Всего $${Number(dm.total_usd).toFixed(5)}`);
    }
    lines.push(stats.join(' · '));
  }
  if (dm.prompt_tokens != null) {
    const cached = dm.cached_tokens == null ? '' : ` · из кэша ${Number(dm.cached_tokens).toLocaleString('ru-RU')}`;
    lines.push(`Вход Режиссёра · ${Number(dm.prompt_tokens).toLocaleString('ru-RU')} токенов${cached}`);
  }
  if (dm.skipped_beats?.length) {
    const skipped = dm.skipped_beats.map(b => `№${Number(b.index)} (${esc(b.reason)})`).join(', ');
    lines.push(`<span style="color:var(--warn)">Принято новых битов · ${Number(dm.accepted_beats)}. Пропущены ${skipped}</span>`);
  }
  return lines.length ? `<div class="muted" style="margin-top:5px">${lines.join('<br>')}</div>` : '';
}

async function renderLiveSceneView(app) {
  const [sc,dayBanner] = await Promise.all([apiGet('/panel/api/live-scene'),dayTickBanner()]);
  cache.liveScene = sc;
  const beats = sc.beats || [];
  const actors = sc.actors || [];
  const ir = sc.initiative_rhythm || {};
  const node = sc.active_node;
  const ri = sc.roster_info || {};
  const dm = sc.director_meta || null;
  const cm = sc.corrector_meta || null;
  const due = sc.due_today || [];

  app.innerHTML = `
    ${dayBanner}
    <div id="storySuggestionSlot">${storyBanner()}</div>
    <div class="card">
      <div class="card-head">
        <div>
          <h2>🎬 Живая сцена: ${esc(sc.place_key || 'Текущая локация')}</h2>
          <div style="font-size:12.5px;color:var(--muted);margin-top:4px;">
            Отметок корректора: <b>${sc.marks_count || 0}</b> ·
            Ритм инициативы: <span class="badge ${ir.ready_for_slot?'ok':'warn'}">${ir.ready_for_slot ? 'Слот готов' : ('Дыхание ' + ir.turns_since_last + '/' + ir.breathing_turns)}</span>
            ${sc.resolved ? '<span class="badge ok">Сцена завершена</span>' : ''}
          </div>
        </div>
        <div class="btn-row">
          ${storyLengthSelectHtml(sc.story_length_mode)}
          <select style="width:155px" title="Фиксированный шаг времени хода (meta.time_passed)" onchange="setTurnMinutes(this.value)">
            <option value="auto" ${sc.turn_minutes==null?'selected':''}>⏱ По ситуации</option>
            <option value="1" ${sc.turn_minutes===1?'selected':''}>⏱ 1 мин / ход</option>
            <option value="2" ${sc.turn_minutes===2?'selected':''}>⏱ 2 мин / ход</option>
            <option value="5" ${sc.turn_minutes===5?'selected':''}>⏱ 5 мин / ход</option>
            <option value="15" ${sc.turn_minutes===15?'selected':''}>⏱ 15 мин / ход</option>
            <option value="30" ${sc.turn_minutes===30?'selected':''}>⏱ 30 мин / ход</option>
            <option value="60" ${sc.turn_minutes===60?'selected':''}>⏱ 60 мин / ход</option>
          </select>
          <button class="btn primary sm" id="btnDir" onclick="runDirectorNow()">🎬 Собрать режиссёром</button>
          <button class="btn sm ${sc.auto_director_enabled!==false?'ok':''}" id="btnAutoDirToggle" title="Автоматически запускать фонового режиссёра в сценах без плана (1+ NPC)" onclick="toggleAutoDirectorQuick()">🤖 Авто-режиссёр: ${sc.auto_director_enabled!==false?'ВКЛ':'ВЫКЛ'}</button>
          <button class="btn sm accent" id="btnRoadEv" onclick="openRoadEventModal()">🎲 Событие в пути</button>
          <button class="btn sm purple" id="btnCtxAudit" onclick="runSceneContextAudit()">🔍 Ревизор контекста</button>
          <button class="btn sm ok" id="btnCorr" onclick="runCorrectorNow()">📖 Прочитать ход сейчас</button>
          <button class="btn sm warn" onclick="closeLiveSceneAndReview()">✓ Закрыть и разобрать</button>
          <button class="btn sm" onclick="go('story_graph')">🗺️ Граф</button>
        </div>
      </div>

      <div id="sceneAuditSlot">${renderSceneContextAuditCard()}</div>
      ${renderLiveSceneQuestsCard(sc)}

      <div class="two-col" style="margin-bottom:12px">
        <div class="item-card" style="margin-bottom:0">
          <div style="font-size:12px;color:var(--muted);font-weight:600">Режиссёр сцены (план и биты) ${dm?.auto_mode ? '<span class="badge accent">Авто</span>' : ''} ${sc.auto_director_running ? '<span class="badge warn">⏳ Авто-режиссёр собирает план…</span>' : ''}</div>
          <div style="font-size:13px;margin-top:4px">${dm ? `Последний запуск: <b>${esc(dm.at || dm.updated_at || 'выполнен')}</b> ${dm.model ? `(${esc(dm.model)})` : ''}` : 'Ещё не запускался для этой сцены — нажми «Собрать режиссёром» или запусти сюжетный узел.'}</div>
          ${dm?.last_error ? `<div style="color:var(--bad);margin-top:4px">${esc(dm.last_error)}</div>` : ''}
          ${directorRunInfo(dm)}
          ${dm?.episode_ids ? `<div class="muted" style="margin-top:5px">Ходов в истории · ${dm.recent_seqs.length} · Эпизодов · ${dm.episode_ids.length}
            ${dm.pending_seq ? `<br>Ход №${esc(dm.pending_seq)} отдельно, ждёт подтверждения AIR` : ''}
            ${dm.selector?.fallback ? '<br>Подборщик недоступен, использован локальный поиск' : dm.selector?.mode === 'live' ? `<br>Подборщик выбрал эпизодов · ${dm.selector.picked_ids.length}` : ''}
            ${dm.trimmed?.length ? '<br>Часть контекста сокращена по лимиту' : ''}</div>` : ''}
        </div>
        <div class="item-card" style="margin-bottom:0">
          <div style="font-size:12px;color:var(--muted);font-weight:600">Корректор (читает сыгранные ходы)</div>
          <div style="font-size:13px;margin-top:4px">${cm ? `Последний разбор: <b>${esc(cm.at || cm.updated_at || 'выполнен')}</b> · ход ${esc(cm.turn_seq || cm.last_call_id || cm.call_id || '—')}` : 'Ждёт следующего хода или ручного нажатия «Прочитать ход сейчас».'}</div>
          ${cm?.summary ? `<div style="margin-top:6px">${esc(cm.summary)}</div>` : ''}
          ${cm?.reason ? `<div style="margin-top:6px">${esc(cm.reason)}</div>` : ''}
          ${cm?.plan_locked ? '<div style="color:var(--muted)">Повторный разбор или ход до создания плана. Биты без изменений.</div>' : ''}
          ${cm?.changed_beats?.length ? `<div>Обновлено будущих шагов · ${cm.changed_beats.length}</div>` : ''}
          ${cm?.also_closed?.length ? `<div>Закрыто вне очереди · ${cm.also_closed.length}</div>` : ''}
          ${cm?.appended_beats?.length ? `<div>Добавлено новых шагов · ${cm.appended_beats.length}</div>` : ''}
          ${cm?.last_error ? `<div style="color:var(--bad)">${esc(cm.last_error)}</div>` : ''}
        </div>
      </div>

      ${node ? `
        <div class="item-card" style="border-color:var(--accent);margin-bottom:12px">
          <div class="item-top">
            <div><span class="badge accent">Активный узел</span> <span class="badge">${esc(node.kind)}</span> <span class="item-title" style="margin-left:6px">${esc(node.title)}</span></div>
            <div class="btn-row">
              <button class="btn sm ok" onclick='openCompleteNodeModal(${jsAttr(node)})'>✓ Завершить узел</button>
              <button class="btn sm warn" onclick='setNodeStatus(${jsAttr(node.id)},"paused")'>⏸ Пауза</button>
            </div>
          </div>
          ${node.premise ? `<div class="item-body" style="font-size:13px">${esc(node.premise)}</div>` : ''}
          ${node.progress ? `<div class="item-meta">Уже сыграно · ${esc(node.progress)}</div>` : ''}
          ${sc.node_beats_finished ? '<div class="badge ok">Все биты закрыты. Узел можно завершить здесь или при Разборе сцены.</div>' : ''}
        </div>
      ` : ''}

      <div class="two-col">
        <div>${renderRosterStrip(ri, sc.place_key)}</div>
        <div>
          <details ${sc.theme || sc.author_request || sc.narrator_note ? 'open' : ''}>
            <summary style="cursor:pointer;font-weight:600;font-size:13px;color:var(--accent);margin-bottom:8px">Параметры сцены (тема, заявка автора, заметка ведущему)</summary>
            <div class="two-col">
              <label class="fld"><span>Тема сцены</span><input type="text" id="lsTheme" value="${esc(sc.theme || '')}" placeholder="Например: Утренний спарринг и разбор ошибок"></label>
              <label class="fld"><span>Желаемое число этапов (2–10)</span><input type="number" id="lsBeats" min="2" max="10" value="${Number(sc.desired_beats || 4)}"></label>
            </div>
            <label class="fld"><span>Заявка автора (для Режиссёра)</span><textarea id="lsReq" style="min-height:54px" placeholder="Чего ты хочешь от этой сцены?">${esc(sc.author_request || '')}</textarea></label>
            <label class="fld"><span>Заметка ведущему (уходит в промпт каждый ход)</span><textarea id="lsNote" style="min-height:54px" placeholder="Тон, акценты, на что обратить внимание">${esc(sc.narrator_note || '')}</textarea></label>
            <button class="btn sm primary" onclick="saveLiveSceneMeta()">💾 Сохранить параметры</button>
          </details>
        </div>
      </div>
    </div>

    ${due.length ? `
      <div class="card" style="border-color:var(--warn)">
        <div class="card-head"><h3>⏰ Ждут сегодня (${due.length})</h3><button class="btn sm" onclick="go('hooks',{subtab:'commitments'})">Все обязательства</button></div>
        ${due.map(d => `<div class="item-card" style="margin-bottom:6px"><span class="badge warn">${esc(d.due)}</span> <b>${esc(d.title)}</b> — ${esc(d.text)}</div>`).join('')}
      </div>
    ` : ''}

    <div class="two-col">
      <div class="card">
        <div class="card-head">
          <h3>Прогресс сцены (Биты · ${beats.length})</h3>
          <button class="btn primary sm" onclick="addLiveBeat()">+ Добавить бит</button>
        </div>
        ${sc.scene_tension ? `<div class="item-card" style="padding:7px 10px;margin-bottom:8px;border-color:var(--warn);font-size:12.5px">⚡ <b>Нерв сцены (Корректор):</b> ${esc(sc.scene_tension)}</div>` : ''}
        ${beats.length ? beats.map((b, idx) => `
          <div class="beat-row ${b.status==='now'?'now':(b.status==='done'?'done':'')}">
            <button class="btn sm ${b.status==='done'?'ok':''}" title="Отметить выполненным" onclick="toggleBeatStatus(${idx})">${b.status==='done'?'✓':'○'}</button>
            <div style="flex:1;min-width:0">
              ${b.blind && b.status !== 'done' ? `
                <details>
                  <summary style="cursor:pointer;color:var(--purple);font-weight:600;font-size:13px">${b.status==='now'?'<span class="badge accent">СЕЙЧАС</span> ':''}🔒 Скрытый бит события в пути (нажми, чтобы подсмотреть)</summary>
                  <div class="beat-txt" style="font-size:13.5px;margin-top:4px">${esc(b.text)}</div>
                  <div style="font-size:11.5px;color:var(--${b.completion?'ok':'muted'});margin-top:3px">${b.completion ? 'Критерий завершения: ' + esc(b.completion) : 'Критерий завершения не задан'}</div>
                </details>
              ` : `
                <div class="beat-txt" style="font-size:13.5px">${b.status==='now'?'<span class="badge accent">СЕЙЧАС</span> ':''}${esc(b.text)}</div>
                <div style="font-size:11.5px;color:var(--${b.completion?'ok':'muted'});margin-top:3px">${b.completion ? 'Критерий завершения: ' + esc(b.completion) : 'Критерий завершения не задан'}</div>
              `}
              ${b.quote ? `<div style="font-size:11.5px;color:var(--muted);margin-top:2px">Цитата: «${esc(b.quote)}»</div>` : ''}
            </div>
            <button class="btn sm" title="Изменить бит и критерий завершения" onclick="addLiveBeat(${idx})">✎</button>
            <button class="btn sm ${b.pinned?'warn':''}" title="Закрепить от авто-переплана корректора" onclick="toggleBeatPin(${idx})">${b.pinned?'📌':'📍'}</button>
            <button class="btn sm" title="Сделать текущим (now)" onclick="setBeatNow(${idx})">▶</button>
            <button class="btn sm bad" title="Удалить бит" onclick="deleteBeat(${idx})">✕</button>
          </div>
        `).join('') : '<div class="empty">Битов пока нет — нажми «🎬 Собрать режиссёром», добавь шаг вручную или запусти сюжетный узел</div>'}
      </div>

      <div class="card">
        <div class="card-head">
          <h3>Состояние NPC в сцене (${actors.length})</h3>
        </div>
        ${renderSceneWardrobeStrip(sc, actors)}
        ${actors.length ? actors.map(a => {
          const st = a.state || {};
          const wList = Array.isArray(a.wardrobe) ? a.wardrobe : [];
          return `
            <div class="item-card">
              <div class="item-top">
                <div>
                  <span class="item-title" style="cursor:pointer" onclick="go('characters',{charId:'${esc(a.id)}'})">👤 ${esc(a.name)}</span>
                  ${a.manual_added ? '<span class="badge ok">+ вручную</span>' : ''}
                  ${a.active_outfit_name ? `<span class="badge accent">👗 ${esc(a.active_outfit_name)}</span>` : ''}
                </div>
                <div class="btn-row">
                  ${wList.length ? `<select style="width:auto;max-width:190px;padding:4px 8px;font-size:12px" title="Постоянный наряд из гардероба" onchange='switchSceneWardrobe(${jsAttr(a.id)}, this.value)'>
                    <option value="" ${!a.active_outfit_id?'selected':''}>— наряд не выбран —</option>
                    ${wList.map(o => `<option value="${esc(o.id)}" ${a.active_outfit_id===o.id?'selected':''}>${esc(o.name)}</option>`).join('')}
                  </select>` : ''}
                  <button class="btn sm" onclick='openNpcStateModal(${JSON.stringify(a.id)}, ${JSON.stringify(a.name)}, ${JSON.stringify(st)})'>✏️ Править</button>
                </div>
              </div>
              <div class="item-meta" style="margin-top:4px">
                <span><b>Одежда:</b> ${esc(st.clothing || '—')}</span>
                <span><b>Состояние:</b> ${esc(st.condition || '—')}</span>
                <span><b>Вещи:</b> ${esc(st.items || '—')}</span>
              </div>
              <div class="item-meta" style="margin-top:4px">
                <span><b>Позиция:</b> ${esc(st.position || '—')}</span>
                <span><b>Занят(а):</b> ${esc(st.activity || '—')}</span>
                <span><b>Интерес:</b> ${esc(st.interest || '—')}</span>
                ${st.talk_to ? `<span><b>Обращён к:</b> ${esc(charName(st.talk_to))}</span>` : ''}
              </div>
              ${st.quote ? `<div style="font-size:12px;color:var(--accent);margin-top:6px;font-style:italic">«${esc(st.quote)}»</div>` : ''}
              ${Array.isArray(a.gear) && a.gear.length ? `<div class="btn-row" style="margin-top:7px;gap:5px;flex-wrap:wrap">
                ${a.gear.map(g => `<button type="button" class="btn sm ${g.equipped ? 'ok' : ''}" style="font-size:11.5px;padding:2px 7px" onclick='toggleSceneGear(${jsAttr(a.id)}, ${jsAttr(g.id)}, ${g.equipped ? 'false' : 'true'})'>${g.equipped ? '✓' : '○'} ${esc(g.name)}${g.hidden ? ' 🕶️' : ''}</button>`).join('')}
              </div>` : ''}
            </div>`;
        }).join('') : '<div class="empty">В текущей сцене пока нет отмеченных NPC</div>'}
      </div>
    </div>
  `;
}

function renderSceneWardrobeStrip(sc, actors) {
  const pcw = sc.protagonist_wardrobe || {};
  const pcList = Array.isArray(pcw.wardrobe) ? pcw.wardrobe : [];
  const pcGear = Array.isArray(pcw.gear) ? pcw.gear : [];
  const anyNpcW = (actors || []).some(a => Array.isArray(a.wardrobe) && a.wardrobe.length);
  const anyNpcG = (actors || []).some(a => Array.isArray(a.gear) && a.gear.length);
  if (!pcList.length && !anyNpcW && !pcGear.length && !anyNpcG) return '';
  const tagBtns = [
    ['study', 'Учёба'],
    ['combat', 'Бой'],
    ['casual', 'Город'],
    ['rest', 'Отдых'],
    ['formal', 'Парадное'],
  ];
  const gearBtns = [
    ['unarm', 'Мир (снять)'],
    ['training', 'Тренировка'],
    ['combat', 'Бой'],
    ['stealth', 'Скрытое'],
    ['travel', '+ Поход'],
  ];
  return `
    <div class="item-card" style="padding:8px 10px;margin-bottom:10px">
      ${(pcList.length || anyNpcW) ? `<div class="btn-row" style="justify-content:space-between;align-items:center">
        <div class="btn-row" style="align-items:center">
          <span style="font-size:12px;color:var(--muted);font-weight:600">👗 Переодеть сцену по тегу:</span>
          ${tagBtns.map(([k, lbl]) => `<button class="btn sm" type="button" onclick="batchSceneWardrobeTag('${k}')">${esc(lbl)}</button>`).join('')}
        </div>
        ${pcList.length ? `<div class="btn-row" style="align-items:center">
          <span style="font-size:12px;color:var(--muted)">${esc(pcw.name || PROTAGONIST_NAME)}:</span>
          <select style="width:auto;max-width:190px;padding:4px 8px;font-size:12px" onchange='switchSceneWardrobe(${jsAttr(pcw.id || "__protagonist__")}, this.value)'>
            <option value="" ${!pcw.active_outfit_id?'selected':''}>— наряд —</option>
            ${pcList.map(o => `<option value="${esc(o.id)}" ${pcw.active_outfit_id===o.id?'selected':''}>${esc(o.name)}</option>`).join('')}
          </select>
        </div>` : ''}
      </div>` : ''}
      ${(pcGear.length || anyNpcG) ? `<div style="${(pcList.length || anyNpcW) ? 'margin-top:8px;padding-top:8px;border-top:1px solid var(--border);' : ''}">
        <div class="btn-row" style="align-items:center;flex-wrap:wrap">
          <span style="font-size:12px;color:var(--muted);font-weight:600">⚔️ Снаряжение сцены:</span>
          ${gearBtns.map(([k, lbl]) => `<button class="btn sm" type="button" onclick="batchSceneGearPreset('${k}')">${esc(lbl)}</button>`).join('')}
        </div>
        ${pcGear.length ? `<div class="btn-row" style="margin-top:6px;gap:5px;flex-wrap:wrap;align-items:center">
          <span style="font-size:11.5px;color:var(--muted)">${esc(pcw.name || PROTAGONIST_NAME)}:</span>
          ${pcGear.map(g => `<button type="button" class="btn sm ${g.equipped ? 'ok' : ''}" style="font-size:11.5px;padding:2px 7px" onclick='toggleSceneGear(${jsAttr(pcw.id || "__protagonist__")}, ${jsAttr(g.id)}, ${g.equipped ? 'false' : 'true'})'>${g.equipped ? '✓' : '○'} ${esc(g.name)}${g.hidden ? ' 🕶️' : ''}</button>`).join('')}
        </div>` : ''}
      </div>` : ''}
    </div>`;
}

async function toggleSceneGear(actorId, itemId, equipped) {
  try {
    const r = await apiPost('/panel/api/gear/toggle', { actor_id: actorId, item_id: itemId, equipped: !!equipped });
    toast((equipped ? 'Надето: ' : 'Снято: ') + (r.item_name || ''));
    render();
  } catch (e) { toast(e.message, true); }
}

async function batchSceneGearPreset(mode) {
  const sc = cache.liveScene || {};
  const actorIds = (sc.actors || []).map(a => a.id);
  try {
    const r = await apiPost('/panel/api/gear/batch-preset', {
      mode,
      actor_ids: actorIds,
      include_protagonist: true,
    });
    const n = (r.changed_actors || []).length;
    toast(n ? (`Обновлено снаряжение: ${n} перс.`) : 'Изменений снаряжения не потребовалось');
    render();
  } catch (e) { toast(e.message, true); }
}

async function switchSceneWardrobe(actorId, outfitId) {
  try {
    const r = await apiPost('/panel/api/wardrobe/switch', { actor_id: actorId, outfit_id: outfitId });
    toast(outfitId ? ('Надет наряд: ' + r.outfit_name) : 'Наряд снят с выбора');
    render();
  } catch (e) { toast(e.message, true); }
}

async function batchSceneWardrobeTag(tag) {
  const sc = cache.liveScene || {};
  const actorIds = (sc.actors || []).map(a => a.id);
  try {
    const r = await apiPost('/panel/api/wardrobe/batch-tag', {
      tag,
      actor_ids: actorIds,
      include_protagonist: true,
    });
    const n = (r.switched || []).length;
    toast(n ? (`Переодето: ${n} перс.`) : 'Ни у кого в сцене нет наряда с таким тегом');
    render();
  } catch (e) { toast(e.message, true); }
}

async function saveLiveSceneMeta() {
  try {
    await apiPost('/panel/api/live-scene/meta', {
      theme: document.getElementById('lsTheme').value,
      desired_beats: Number(document.getElementById('lsBeats').value || 4),
      author_request: document.getElementById('lsReq').value,
      narrator_note: document.getElementById('lsNote').value,
    });
    toast('Параметры живой сцены сохранены');
    render();
  } catch (e) { toast(e.message, true); }
}
async function toggleAutoDirectorQuick() {
  const sc = cache.liveScene || {};
  const nextVal = sc.auto_director_enabled === false;
  try {
    await apiPost('/panel/api/presets/save', { auto_director_enabled: nextVal });
    toast(nextVal ? '🤖 Фоновый авто-режиссёр включён (1+ NPC)' : '🤖 Фоновый авто-режиссёр выключен');
    render();
  } catch (e) { toast(e.message, true); }
}
async function runDirectorNow() {
  const btn = document.getElementById('btnDir');
  if (btn) { btn.disabled = true; btn.textContent = 'Режиссёр собирает…'; }
  try {
    await apiPost('/panel/api/live-scene/director', {
      author_request: document.getElementById('lsReq')?.value || '',
      desired_beats: Number(document.getElementById('lsBeats')?.value || 4),
      narrator_note: document.getElementById('lsNote')?.value || '',
    });
    toast('Режиссёр собрал план сцены и биты!');
    render();
  } catch (e) { toast('Ошибка режиссёра: ' + e.message, true); if (btn) { btn.disabled = false; btn.textContent = '🎬 Собрать режиссёром'; } }
}
const ROAD_EVENT_KIND_OPTS = [
  ['road', '🛣️ Дело на тракте'],
  ['camp', '🏕️ Привал и лагерь'],
  ['settlement', '🏘️ Стоянка / деревня'],
  ['quest_echo', '🧭 Эхо квеста в пути'],
];
function openRoadEventModal() {
  openModal(`
    <div class="card-head"><h3>🎲 Событие в пути / на привале</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
      Придумывает 1 живое дело под текущий состав отряда, время суток, слухи и активный квест — без рельсов и с живым взаимодействием NPC↔NPC.
    </div>
    <div class="two-col">
      <label class="fld"><span>Тип события</span><select id="reKind">${ROAD_EVENT_KIND_OPTS.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select></label>
      <label class="fld"><span>Как применить</span><select id="reMode">
        <option value="replace_beats">Заменить незакрытые биты</option>
        <option value="append_beats">Дописать биты в конец</option>
        <option value="request_only">Только в заявку/заметку</option>
      </select></label>
    </div>
    <label class="fld"><span>Пожелание / контекст (опционально)</span><textarea id="reHint" style="min-height:58px" placeholder="Например: едем лесным трактом к заставе после утреннего «спектакля» Катрин"></textarea></label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:10px"><input type="checkbox" id="reBlind" checked style="width:auto"> 🔒 Вслепую (сразу зарядить в сцену, скрыв детали битов под спойлер)</label>
    <div id="rePreview"></div>
    <div class="btn-row">
      <button class="btn primary" id="btnReRun" onclick="runRoadEventDraft()">🎲 Придумать дело</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `, true);
}
async function runRoadEventDraft() {
  const btn = document.getElementById('btnReRun');
  const blind = !!document.getElementById('reBlind')?.checked;
  const kind = document.getElementById('reKind')?.value || 'road';
  const mode = document.getElementById('reMode')?.value || 'replace_beats';
  const hint = document.getElementById('reHint')?.value?.trim() || '';
  if (btn) { btn.disabled = true; btn.textContent = 'Придумываю…'; }
  try {
    const r = await apiPost('/panel/api/live-scene/road-event', {
      kind,
      mode,
      hint,
      blind_spoiler: blind,
      apply_immediately: blind,
    });
    if (r.status === 'applied') {
      closeModal();
      toast(`🎲 ${r.kind_label || 'Событие в пути'} заряжено в сцену (${r.beats_count || 0} скрытых битов)`);
      render();
      return;
    }
    const ev = r.event || {};
    const beats = ev.beats || [];
    const angles = ev.npc_angles || [];
    const outs = ev.possible_outcomes || [];
    document.getElementById('rePreview').innerHTML = `
      <div class="item-card" style="margin:10px 0;border-color:var(--accent)">
        <div style="font-weight:600;font-size:14px">${esc(ev.kind_label || '')}: ${esc(ev.title || '')}</div>
        ${ev.hook ? `<div style="margin-top:4px;font-size:13px">${esc(ev.hook)}</div>` : ''}
        ${angles.length ? `<div style="margin-top:6px;font-size:12.5px"><b>Углы NPC:</b><ul style="margin:3px 0 0 18px;padding:0">${angles.map(a => `<li><b>${esc(charName(a.actor_id))}:</b> ${esc(a.angle)}</li>`).join('')}</ul></div>` : ''}
        ${beats.length ? `<div style="margin-top:6px;font-size:12.5px"><b>Биты (${beats.length}):</b><ol style="margin:3px 0 0 18px;padding:0">${beats.map(b => `<li>${esc(b.text)} <span class="muted">(${esc(b.completion)})</span></li>`).join('')}</ol></div>` : ''}
        ${outs.length ? `<div style="margin-top:6px;font-size:12.5px"><b>Возможные повороты:</b> ${outs.map(o => esc(o)).join(' · ')}</div>` : ''}
        <div class="btn-row" style="margin-top:10px">
          <button class="btn ok" onclick='applyRoadEventDraft(${jsAttr(ev)},${jsAttr(mode)})'>✓ Зарядить в сцену</button>
        </div>
      </div>`;
  } catch (e) { toast('Ошибка генератора: ' + e.message, true); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '↻ Другой вариант'; } }
}
async function applyRoadEventDraft(ev, mode) {
  try {
    const r = await apiPost('/panel/api/live-scene/road-event', {
      apply: true,
      event: ev,
      mode: mode || document.getElementById('reMode')?.value || 'replace_beats',
      blind_spoiler: false,
    });
    closeModal();
    toast(`Событие заряжено в сцену (битов: ${r.beats_count || 0})`);
    render();
  } catch (e) { toast(e.message, true); }
}
async function runCorrectorNow() {
  const btn = document.getElementById('btnCorr');
  if (btn) { btn.disabled = true; btn.textContent = 'Корректор читает…'; }
  try {
    const result = await apiPost('/panel/api/live-scene/corrector', {});
    toast(result.plan_locked ? 'Ход перечитан. План без изменений' : 'Корректор разобрал ход');
    render();
  } catch (e) { toast('Ошибка корректора: ' + e.message, true); if (btn) { btn.disabled = false; btn.textContent = '📖 Прочитать ход сейчас'; } }
}
async function closeLiveSceneAndReview() {
  try {
    await apiPost('/panel/api/live-scene/close', {});
    toast('Сцена закрыта — выбери ходы для разбора');
    go('review');
  } catch (e) { toast(e.message, true); }
}

async function saveBeatsList(beats) {
  const {revision, scene_id, commit_id} = cache.liveScene;
  try {
    await apiPost('/panel/api/live-scene/beats', { beats, revision, scene_id, expected_commit:commit_id });
    toast('Биты сцены обновлены');
  } catch(e) { toast(e.message, true); }
  render();
}
async function setTurnMinutes(val) {
  try {
    await apiPost('/panel/api/live-scene/turn-minutes', { turn_minutes: val === 'auto' ? null : Number(val) });
    toast(val === 'auto' ? 'Время хода: по ситуации' : ('Время хода зафиксировано: ' + val + ' мин'));
  } catch (e) { toast(e.message, true); }
}
function addLiveBeat(idx = -1) {
  const beat = cache.liveScene.beats?.[idx];
  openModal(`
    <div class="card-head"><h3>${beat ? 'Изменить бит' : 'Новый бит сцены'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Что должно произойти на этом шаге</span><textarea id="nbText"></textarea></label>
    <label class="fld"><span>Критерий завершения (для корректора, необязательно)</span><input type="text" id="nbComp" placeholder="Например: Феликс признал ошибку в стойке"></label>
    <label style="display:flex;align-items:center;gap:8px;margin-bottom:14px"><input type="checkbox" id="nbPin" style="width:auto" checked> Закрепить (📌 корректор не перепланирует)</label>
    <div class="btn-row"><button class="btn primary" id="nbSave">${beat ? 'Сохранить' : 'Добавить'}</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  const scene = cache.liveScene;
  document.getElementById('nbSave').onclick = () => confirmAddBeat(idx, scene);
  if (beat) {
    document.getElementById('nbText').value = beat.text;
    document.getElementById('nbComp').value = beat.completion || '';
    document.getElementById('nbPin').checked = !!beat.pinned;
  }
}
async function confirmAddBeat(idx, scene) {
  if (scene !== cache.liveScene) return toast('Сцена обновилась. Открой бит заново.', true);
  const txt = document.getElementById('nbText').value.trim();
  if (!txt) return;
  const beats = (cache.liveScene?.beats || []).slice();
  const hasNow = beats.some(b => b.status === 'now');
  const edited = {
    ...(beats[idx] || {id: 'b_' + Date.now(), status: hasNow ? 'next' : 'now'}),
    text: txt,
    completion: document.getElementById('nbComp').value.trim(),
    pinned: document.getElementById('nbPin').checked,
  };
  if (idx === -1) beats.push(edited);
  else beats[idx] = edited;
  closeModal();
  await saveBeatsList(beats);
}
async function toggleBeatPin(idx) { const b = (cache.liveScene?.beats || []).slice(); b[idx].pinned = !b[idx].pinned; await saveBeatsList(b); }
async function toggleBeatStatus(idx) { const b = (cache.liveScene?.beats || []).slice(); b[idx].status = b[idx].status === 'done' ? 'next' : 'done'; await saveBeatsList(b); }
async function setBeatNow(idx) { const b = (cache.liveScene?.beats || []).slice(); b.forEach((x, i) => { if (x.status === 'now') x.status = 'next'; if (i === idx) x.status = 'now'; }); await saveBeatsList(b); }
async function deleteBeat(idx) { const b = (cache.liveScene?.beats || []).slice(); b.splice(idx, 1); await saveBeatsList(b); }

function openNpcStateModal(actorId, name, st) {
  openModal(`
    <div class="card-head"><h3>Состояние NPC: ${esc(name)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12px;color:var(--accent);font-weight:600;margin-bottom:8px">Персистентный слой (переживает смену комнаты)</div>
    <label class="fld"><span>Одежда</span><input type="text" id="nsCloth" value="${esc(st.clothing || '')}"></label>
    <div class="two-col">
      <label class="fld"><span>Состояние / настроение</span><input type="text" id="nsCond" value="${esc(st.condition || '')}"></label>
      <label class="fld"><span>Вещи в руках / при себе</span><input type="text" id="nsItems" value="${esc(st.items || '')}"></label>
    </div>
    <div style="font-size:12px;color:var(--warn);font-weight:600;margin:10px 0 8px">Сценовый слой (в этой комнате)</div>
    <div class="two-col">
      <label class="fld"><span>Где стоит / поза</span><input type="text" id="nsPos" value="${esc(st.position || '')}"></label>
      <label class="fld"><span>Чем занят(а)</span><input type="text" id="nsAct" value="${esc(st.activity || '')}"></label>
    </div>
    <label class="fld"><span>Текущий интерес</span><input type="text" id="nsInt" value="${esc(st.interest || '')}"></label>
    <label class="fld"><span>К кому обращён</span>${charPickerHtml('nsTalk', { multi: false, includeProtagonist: true, selected: st.talk_to ? [st.talk_to] : [] })}</label>
    <div class="btn-row"><button class="btn primary" onclick="saveNpcStateForm('${esc(actorId)}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('nsTalk');
}
async function saveNpcStateForm(actorId) {
  try {
    await apiPost('/panel/api/live-scene/npc-state', {
      actor_id: actorId,
      state: {
        clothing: document.getElementById('nsCloth').value,
        condition: document.getElementById('nsCond').value,
        items: document.getElementById('nsItems').value,
        position: document.getElementById('nsPos').value,
        activity: document.getElementById('nsAct').value,
        interest: document.getElementById('nsInt').value,
        talk_to: cpVal('nsTalk'),
      },
    });
    closeModal(); toast('Состояние NPC сохранено'); render();
  } catch (e) { toast(e.message, true); }
}

let _sceneAuditResult = null;
let _sceneAuditBusy = false;

function renderSceneContextAuditCard() {
  if (_sceneAuditBusy) {
    return `<div class="notice warn" style="margin-bottom:12px">⏳ Ревизор проверяет текущий контекст сцены (бриф, «Чем живут NPC», факты и эпистемику)…</div>`;
  }
  const r = _sceneAuditResult;
  if (!r) return '';
  const issues = r.issues || [];
  const pf = r.preflight || {};
  const pfWarns = pf.warnings || [];
  const st = r.snapshot_stats || {};
  const vBadge = r.verdict === 'clean'
    ? '<span class="badge ok">✅ Контекст чист</span>'
    : r.verdict === 'action_needed'
      ? '<span class="badge danger">🚨 Требует правок</span>'
      : '<span class="badge warn">⚠️ Есть замечания</span>';
  const fixLabel = fx => {
    if (!fx) return '';
    if (fx.kind === 'update_brief') return '✨ Обновить бриф сцены';
    if (fx.kind === 'update_life') return `✨ Обновить «Чем живёт ${esc(charName(fx.actor_id))}»`;
    if (fx.kind === 'clear_life') return `🧹 Очистить протухшее «Чем живёт ${esc(charName(fx.actor_id))}»`;
    return '✨ Применить правку';
  };
  return `
    <div class="item-card" style="border-color:var(--purple);margin-bottom:12px">
      <div class="item-top">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="item-title">🔍 Ревизор контекста сцены</span>
          ${vBadge}
          <span style="font-size:12px;color:var(--muted)">Фактов героя: ${Number(st.pc_facts_sent||0)} · Эпизодов: ${Number(st.episodes_sent||0)} · Линтер: ${pfWarns.length ? pfWarns.length + ' зам.' : 'чисто'}</span>
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick="runSceneContextAudit()">↻ Перепроверить</button>
          <button class="btn sm" onclick="_sceneAuditResult=null;render()">✕</button>
        </div>
      </div>
      <div class="item-body" style="margin-top:4px;font-size:13px">${esc(r.summary || '')}</div>
      ${issues.length ? `
        <div style="margin-top:8px;display:flex;flex-direction:column;gap:6px">
          ${issues.map((it, idx) => `
            <div style="padding:8px 10px;border-radius:8px;background:var(--bg);border-left:3px solid ${it.severity==='high'?'var(--bad)':it.severity==='medium'?'var(--warn)':'var(--accent)'}">
              <div class="item-top" style="margin-bottom:4px">
                <div>
                  <span class="badge">${esc(it.category || 'check')}</span>
                  <b style="margin-left:6px;font-size:13px">${esc(it.title || '')}</b>
                </div>
                ${it.suggested_fix && !it._applied ? `<button class="btn sm primary" onclick="applySceneAuditFix(${idx})">${fixLabel(it.suggested_fix)}</button>` : ''}
                ${it._applied ? `<span class="badge ok">✓ Применено</span>` : ''}
              </div>
              <div style="font-size:12.5px;color:var(--muted)">${esc(it.detail || '')}</div>
              ${it.suggested_fix ? `<div style="font-size:12px;margin-top:4px;color:var(--accent)">
                Предложено: ${it.suggested_fix.kind==='update_brief' ? esc(it.suggested_fix.new_brief) : it.suggested_fix.kind==='update_life' ? esc(it.suggested_fix.new_now + (it.suggested_fix.new_next ? ' (дальше: ' + it.suggested_fix.new_next + ')' : '')) : 'очистить протухшую запись'}
              </div>` : ''}
            </div>
          `).join('')}
        </div>
      ` : ''}
    </div>
  `;
}

async function runSceneContextAudit() {
  _sceneAuditBusy = true;
  const slot = document.getElementById('sceneAuditSlot');
  if (slot) slot.innerHTML = renderSceneContextAuditCard();
  try {
    _sceneAuditResult = await apiPost('/panel/api/scene/audit-context', {});
    toast('Ревизор контекста завершил проверку');
  } catch (e) {
    toast(e.message, true);
  } finally {
    _sceneAuditBusy = false;
    const slot2 = document.getElementById('sceneAuditSlot');
    if (slot2) slot2.innerHTML = renderSceneContextAuditCard();
    else render();
  }
}

async function applySceneAuditFix(idx) {
  const it = _sceneAuditResult && (_sceneAuditResult.issues || [])[idx];
  if (!it || !it.suggested_fix) return;
  try {
    const r = await apiPost('/panel/api/scene/audit-context/apply-fix', { fix: it.suggested_fix });
    it._applied = true;
    toast(`${r.summary || 'Правка применена'} (точка #${r.commit_id})`);
    updateTopbar();
    render();
  } catch (e) { toast(e.message, true); }
}
