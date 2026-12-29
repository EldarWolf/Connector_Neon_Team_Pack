/* ===================== 3. REVIEW (TURNS + SHIFT+CLICK + DIFF + AUDIT + MAINTENANCE) ===================== */
async function renderReview(app) {
  app.innerHTML = `
    <div class="subtabs">
      <button class="subtab ${reviewSubtab==='turns'?'active':''}" onclick="reviewSubtab='turns';render()">📝 Разбор ходов</button>
      <button class="subtab ${reviewSubtab==='audit'?'active':''}" onclick="reviewSubtab='audit';render()">🛡️ Проверка памяти (Undo-аудит)</button>
      <button class="subtab ${reviewSubtab==='maint'?'active':''}" onclick="reviewSubtab='maint';render()">🗜️ Сжатие памяти (Арки и Досье)</button>
    </div>
    <div id="revBody">Загрузка…</div>
  `;
  const box = document.getElementById('revBody');

  if (reviewSubtab === 'turns') {
    const [turnsResp, jobsResp] = await Promise.all([apiGet('/panel/api/review/turns?limit=60'), apiGet('/panel/api/review/jobs')]);
    const turns = turnsResp.turns || [];
    cache.reviewTurns = turns;
    const jobs = jobsResp.jobs || [];
    if (!reviewSelectionInitialized) {
      reviewSelectedCalls = new Set(turns.filter(t => t.selectable).map(t => t.call_id));
      reviewSelectionInitialized = true;
    } else {
      const validIds = new Set(turns.filter(t => t.selectable).map(t => t.call_id));
      reviewSelectedCalls = new Set([...reviewSelectedCalls].filter(id => validIds.has(id)));
    }
    const activeDraft = jobs.find(j => j.status === 'draft');
    let draftDetail = null;
    if (activeDraft) {
      try { draftDetail = await apiGet('/panel/api/review/job?id=' + encodeURIComponent(activeDraft.id)); } catch(e) {}
    }
    cache.reviewDraft = draftDetail;

    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Пакетный разбор сцены (2 шага)</h2>
            <div style="font-size:12.5px;color:var(--muted);margin-top:3px">Отмечай ходы галочками (Shift+клик выделяет диапазон). Отменённые и перегенерированные ходы автоматически защищены от разбора.</div>
          </div>
          <div class="btn-row">
            <button class="btn sm" onclick="selectSuggestedTurns()">✓ Предложенные</button>
            <button class="btn sm" onclick="clearSelectedTurns()">✕ Снять всё</button>
            <button class="btn sm" onclick="openChronicle()">Отрывок хроники</button>
            <span class="badge accent" id="revSelCnt">Выбрано: ${reviewSelectedCalls.size}</span>
            <button class="btn primary" id="btnRunRev" onclick="runTwoStepReview()" ${reviewSelectedCalls.size===0?'disabled':''}>▶ Запустить разбор (${reviewSelectedCalls.size})</button>
          </div>
        </div>
        ${turns.length ? `
          <div style="overflow-x:auto">
            <table class="tbl">
              <thead><tr><th style="width:36px"></th><th style="width:76px">Ход</th><th style="width:140px">Статус</th><th>Текст сцены / действие игрока</th><th style="width:170px">Действия</th></tr></thead>
              <tbody>
                ${turns.map((t, idx) => {
                  const [stLbl, stCls] = TURN_STATUS_RU[t.status] || [t.status, ''];
                  const checked = reviewSelectedCalls.has(t.call_id);
                  const muted = !t.selectable && t.status !== 'pending';
                  return `
                    <tr class="${muted ? 'muted-row' : ''}">
                      <td><input type="checkbox" ${checked ? 'checked' : ''} ${t.selectable ? '' : 'disabled'} onclick="onTurnCheckClick(event, ${idx}, '${esc(t.call_id)}')" style="width:auto"></td>
                      <td><b>#${t.seq}</b><div style="font-size:11px;color:var(--muted)">${esc(t.place_key || '')}</div></td>
                      <td>
                        <span class="badge ${stCls}">${esc(stLbl)}</span>
                        ${t.edited ? '<div class="badge purple" style="margin-top:3px">подтверждён вручную</div>' : ''}
                      </td>
                      <td>
                        ${t.player_action ? `<div style="font-size:12px;color:var(--accent);margin-bottom:3px">▸ ${esc(t.player_action.slice(0, 140))}</div>` : ''}
                        <div class="item-body clamp3" style="font-size:13px" onclick="this.classList.toggle('open')">${esc(t.story || '(текст ответа пуст)')}</div>
                      </td>
                      <td>
                        <div class="btn-row">
                          <button class="btn sm" onclick="openCallDetailModal('${esc(t.call_id)}')">👁 Что ушло</button>
                          <button class="btn sm" title="Подтвердить ход вручную или поправить текст для разбора" onclick="openConfirmTurnModal(${idx})">✎ Текст</button>
                        </div>
                      </td>
                    </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        ` : '<div class="empty">Ходов в журнале пока нет</div>'}
      </div>

      ${draftDetail && draftDetail.output ? renderDraftCard(draftDetail) : ''}

      <div class="card">
        <div class="card-head"><h3>История разборов</h3></div>
        ${(() => {
          const headCommit = cache.overview && cache.overview.active_commit;
          const statusCls = s => s==='accepted'?'ok':(s==='draft'?'warn':(s==='failed'?'bad':(s==='reverted'?'warn':'')));
          const statusLbl = s => s==='reverted'?'откачен':s;
          return jobs.length ? jobs.map(j => `
            <div class="item-card">
              <div class="item-top">
                <span class="item-title">${esc(j.id)}</span>
                <div class="btn-row">
                  ${j.status==='accepted' && j.accepted_commit_id && j.accepted_commit_id === headCommit
                    ? `<button class="btn sm warn" onclick='revertAcceptedReview(${jsAttr(j.id)},${Number(j.accepted_commit_id)})'>↩ Откатить разбор</button>`
                    : ''}
                  <span class="badge ${statusCls(j.status)}">${esc(statusLbl(j.status))}</span>
                </div>
              </div>
              <div class="item-meta">
                <span>База: #${j.commit_id}</span>
                ${j.accepted_commit_id ? `<span>Принято в #${j.accepted_commit_id}</span>` : ''}
                ${j.error ? `<span style="color:var(--bad)">Ошибка: ${esc(j.error)}</span>` : ''}
              </div>
            </div>
          `).join('') : '<div class="empty">История пуста</div>';
        })()}
      </div>
    `;
  } else if (reviewSubtab === 'audit') {
    const au = await apiGet('/panel/api/review/audit');
    const evs = au.tainted_events || [];
    const bels = au.tainted_beliefs || [];
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>🛡️ Проверка памяти (Undo / перегенерации)</h2>
            <div style="font-size:12.5px;color:var(--muted);margin-top:3px">Отменённых/перегенерированных ходов в журнале: <b>${au.bad_calls_count || 0}</b> · Найдено затронутых записей: <b>${au.total_issues || 0}</b></div>
          </div>
          <button class="btn sm" onclick="render()">↻ Перепроверить</button>
        </div>
        ${!au.total_issues ? '<div class="empty">Чисто! В активной памяти нет эпизодов или убеждений из отменённых ходов.</div>' : ''}
        ${evs.length ? `<h4>Затронутые эпизоды (${evs.length})</h4>` + evs.map(e => `
          <div class="item-card" style="border-color:var(--bad)">
            <div class="item-top">
              <div><span class="badge bad">Эпизод #${e.id}</span> ${e.partial ? '<span class="badge warn">частично</span>' : '<span class="badge bad">полностью из отменённого</span>'}</div>
              <button class="btn sm bad" onclick="retireTaintedEpisode(${e.id})">🗑️ Снять эпизод</button>
            </div>
            <div class="item-body">${esc(e.text)}</div>
          </div>
        `).join('') : ''}
        ${bels.length ? `<h4>Затронутые убеждения (${bels.length})</h4>` + bels.map(b => `
          <div class="item-card" style="border-color:var(--warn)">
            <div class="item-top">
              <div><span class="badge warn">${esc(charName(b.actor_id))}</span> <span class="badge">${esc(b.id)}</span></div>
              <button class="btn sm" onclick="go('characters',{charId:'${esc(b.actor_id)}'})">Открыть персонажа</button>
            </div>
            <div class="item-body">${esc(b.text)}</div>
          </div>
        `).join('') : ''}
      </div>`;
  } else if (reviewSubtab === 'maint') {
    const m = await apiGet('/panel/api/maintenance');
    const cands = m.condense_candidates || [];
    const bcands = m.belief_candidates || [];
    const groups = m.arc_day_groups || [];
    const dayClusters = m.arc_scene_clusters || [];
    const periodClusters = m.arc_period_clusters || [];
    if (!window._arcClusterMode) window._arcClusterMode = 'day';
    const clusters = window._arcClusterMode === 'period' ? periodClusters : dayClusters;
    const allEps = m.compressible_episodes || [];
    const arcs = m.existing_arcs || [];
    const mjobs = m.jobs || [];
    window._maintEps = allEps;
    window._maintDayGroups = groups;
    window._maintClusters = clusters;
    window._maintJobs = mjobs;
    window._maintCurDate = m.current_date || '';
    if (!window._arcSelIds) window._arcSelIds = new Set();
    if (window._arcProtectImportant === undefined) window._arcProtectImportant = true;
    const kindLabels = { arc_compress: '📦 Арка эпизодов', condense: '👤 Досье отношений', belief_compress: '🧠 Убеждения NPC' };

    box.innerHTML = `
      <div class="btn-row" style="margin-bottom:10px;flex-wrap:wrap;align-items:center">
        <button class="btn sm ${studioState.toolMode==='studio'?'primary':''}" onclick="studioState.toolMode='studio';render()">🧠 Умная студия арок (3 шага)</button>
        <button class="btn sm ${studioState.toolMode==='quick'?'primary':''}" onclick="studioState.toolMode='quick';render()">⚡ Быстрое сжатие (1 шаг)</button>
        <span style="font-size:12px;color:var(--muted)">${studioState.toolMode==='studio' ? 'Основной режим: Картограф → Синтезатор с якорями → Аудитор потерь' : 'Запасной быстрый режим: сжатие в 1 шаг'}</span>
      </div>
      ${studioState.toolMode==='studio' ? renderArcStudioSection(m) : ''}
      <div class="card" style="border-color:color-mix(in srgb, var(--accent) 45%, var(--border));${studioState.toolMode==='quick'?'':'display:none'}">
        <div class="card-head">
          <div>
            <h3>⚡ Быстрое сжатие эпизодов (1 шаг)</h3>
            <div style="font-size:12.5px;color:var(--muted);margin-top:2px">Эпизоды сгруппированы по <b>дате и кругу свидетелей</b>, чтобы не смешивать разные сцены и не перекрывать даты. Закреплённые (📌) и <b>⭐ Важные</b> защищены по умолчанию.</div>
          </div>
          <div class="btn-row">
            <button class="btn sm ${window._arcClusterMode==='day'?'primary':''}" onclick="window._arcClusterMode='day';render()" title="Кластеры строго внутри одного дня — без перехлёста дат">📅 Сцены дня (${dayClusters.length})</button>
            <button class="btn sm ${window._arcClusterMode==='period'?'primary':''}" onclick="window._arcClusterMode='period';render()" title="Кластеры по компании за несколько дней — для персонажных арок">🎭 За период (${periodClusters.length})</button>
            <span class="badge accent">${allEps.length} доступно · ${arcs.length} арок</span>
          </div>
        </div>
        ${clusters.length ? `
          <div style="font-size:12px;color:var(--muted);margin-bottom:6px">🎯 Кластеры сцен (День + Свидетели, без ⭐ Важных — клик выбирает ровно одну сцену):</div>
          <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-bottom:10px">
            ${clusters.slice(0, 32).map(cl => {
              const allOn = cl.event_ids.length > 0 && cl.event_ids.every(id => window._arcSelIds.has(id));
              const who = (cl.common_npcs || []).slice(0, 3).map(charName).join(', ') + ((cl.common_npcs || []).length > 3 ? '…' : '');
              const whoLbl = who || 'общие/соло';
              const ico = cl.scope === 'group' ? '👥' : (cl.scope === 'pair' ? '🧑‍🤝‍🧑' : '👤');
              return `<button class="btn sm ${allOn ? 'primary' : ''}" onclick='selectArcCluster(${jsAttr(cl.id)})' title="Тип: ${esc(cl.scope || '')} · Общие свидетели: ${esc(charNamesList(cl.common_knowers || []))}">${ico} ${esc(cl.date)} · ${esc(whoLbl)} (${cl.count})</button>`;
            }).join('')}
          </div>
        ` : ''}
        ${groups.length ? `
          <details style="margin-bottom:8px">
            <summary style="cursor:pointer;font-size:12px;color:var(--muted)">Выбрать по дате целиком (${groups.length} дн.)</summary>
            <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-top:6px">
              ${groups.slice(0, 24).map(g => {
                const targetIds = window._arcProtectImportant ? (g.regular_event_ids || []) : (g.event_ids || []);
                const allOn = targetIds.length > 0 && targetIds.every(id => window._arcSelIds.has(id));
                return `<button class="btn sm ${allOn ? 'primary' : ''}" onclick='toggleArcDay(${jsAttr(g.date)})'>📅 ${esc(g.date)} (${targetIds.length}${g.important_count ? ' · 🔒⭐' + g.important_count : ''})</button>`;
              }).join('')}
            </div>
          </details>
        ` : ''}
        <div class="btn-row" style="margin-bottom:8px;flex-wrap:wrap;align-items:center">
          <input type="text" id="arcEpSearch" placeholder="Фильтр по тексту, дате или имени…" style="max-width:250px" oninput="drawArcEpList()">
          <input type="text" id="arcTitleInput" placeholder="Название арки (опционально)" style="max-width:270px">
          <label style="display:inline-flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer;padding:4px 8px;border:1px solid var(--border);border-radius:6px">
            <input type="checkbox" ${window._arcProtectImportant ? 'checked' : ''} onchange="setArcProtectImportant(this.checked)" style="width:auto">
            <span>🔒 Защищать ⭐ Важные</span>
          </label>
          <button class="btn sm" onclick="selectOldArcEpisodes()">Старые (&gt; 5 дн.)</button>
          <button class="btn sm" onclick="window._arcSelIds.clear();drawArcEpList();updateArcSelBtn()">✕ Снять</button>
          <button class="btn primary sm" id="btnRunArc" onclick="runArcCompress()" ${window._arcSelIds.size < 2 ? 'disabled' : ''}>🗜️ Сжать выбранные (${window._arcSelIds.size})</button>
        </div>
        <div id="arcKnowersPreview" style="margin-bottom:8px"></div>
        <div id="arcEpList" style="max-height:280px;overflow-y:auto;border:1px solid var(--border);border-radius:8px;padding:8px"></div>
      </div>
      ${renderExistingArcsDetails(arcs)}

      <div class="two-col">
        <div class="card">
          <div class="card-head"><h3>🧠 Сжатие убеждений NPC (${bcands.length})</h3></div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:8px">Если у NPC больше 20 убеждений, старые вытесняют свежие. Сжатие объединяет дубли без потери фактов.</div>
          ${bcands.length ? bcands.map(b => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  <span class="item-title">${esc(b.name || charName(b.actor_id))}</span>
                  <span class="badge ${b.over_limit ? 'bad' : 'warn'}" style="margin-left:6px">${b.active_count} активных</span>
                </div>
                <button class="btn sm primary" id="btnBcmp_${esc(b.actor_id)}" onclick="runMaintBeliefCompress('${esc(b.actor_id)}')">🗜️ Сжать до 12</button>
              </div>
            </div>
          `).join('') : '<div class="empty">У всех NPC меньше 12 убеждений</div>'}
        </div>

        <div class="card">
          <div class="card-head"><h3>👤 Сжатие длинных досье отношений (${cands.length})</h3></div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:8px">Показывает NPC, у которых описание отношений с ${esc(PROTAGONIST_NAME)} длиннее 800 символов.</div>
          ${cands.length ? cands.map(c => `
            <div class="item-card">
              <div class="item-top">
                <div><span class="item-title">${esc(c.name || charName(c.actor_id))}</span> <span class="badge warn" style="margin-left:6px">${c.chars} симв.</span></div>
                <button class="btn sm primary" id="btnCnd_${esc(c.actor_id)}" onclick="runCondense('${esc(c.actor_id)}')">🗜️ Сжать</button>
              </div>
            </div>
          `).join('') : '<div class="empty">Все досье отношений компактные (&lt; 800 симв.)</div>'}
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>📋 Черновики сжатия (${mjobs.length})</h3></div>
        ${mjobs.length ? mjobs.map(j => {
          const out = j.output || {};
          const stCls = j.status === 'accepted' ? 'ok' : (j.status === 'draft' ? 'warn' : '');
          let previewHtml = '';
          if (j.kind === 'arc_compress') {
            const kb = out.known_by || [];
            const uk = out.union_knowers || [];
            const npcKb = kb.filter(x => x !== PROTAGONIST_ID);
            const partialOnly = uk.filter(x => !kb.includes(x) && x !== PROTAGONIST_ID);
            const ds = out.game_date || out.date || '';
            const de = out.game_date_end || out.date || ds;
            const dLbl = (ds && de && ds !== de) ? `${ds}..${de}` : (de || ds);
            previewHtml = `
              <div style="font-weight:600;margin-top:6px">${esc(out.title || '')} ${dLbl ? `<span class="badge accent">📅 ${esc(dLbl)}</span>` : '<span class="badge warn">без даты</span>'} ${out.important ? '<span class="badge warn">⭐ Важное</span>' : '<span class="badge">обычное</span>'} <span class="badge">${esc(out.visibility || 'restricted')}</span></div>
              <div class="item-body" style="font-size:13px;margin-top:4px">${esc(out.summary || '')}</div>
              <div class="item-meta">
                <span>Свернёт эпизодов: <b>${(out.folded_event_ids || []).length}</b></span>
                <span>Свидетели (known_by): <b>${esc(charNamesList(kb))}</b></span>
                ${partialOnly.length ? `<span style="color:var(--muted)">Частично видели: ${esc(charNamesList(partialOnly))}</span>` : ''}
              </div>
              ${(!npcKb.length && uk.filter(x => x !== PROTAGONIST_ID).length >= 2) ? `<div style="font-size:12px;color:var(--bad);margin-top:4px">⚠️ В пересечении не осталось ни одного NPC — нажми «✏️ Править», чтобы уточнить свидетелей, или раздели эпизоды!</div>` : ''}`;
          } else if (j.kind === 'condense') {
            previewHtml = `
              <div style="font-size:12.5px;margin-top:6px"><b>Персонаж:</b> ${esc(charName(out.actor_id))} (${(out.before||'').length} → ${(out.condensed||'').length} симв.)</div>
              <div class="item-body" style="font-size:13px;margin-top:4px;white-space:pre-wrap">${esc(out.condensed || '')}</div>`;
          } else if (j.kind === 'belief_compress') {
            const bl = out.beliefs || [];
            previewHtml = `
              <div style="font-size:12.5px;margin-top:6px"><b>Персонаж:</b> ${esc(charName(out.actor_id))} (${out.before_count || '?'} → ${bl.length} убеждений)</div>
              <div style="margin-top:6px;max-height:220px;overflow-y:auto">
                ${bl.map(x => `<div style="font-size:12.5px;padding:4px 6px;border-left:2px solid var(--purple);margin-bottom:4px">${esc(x.text || '')}</div>`).join('')}
              </div>`;
          }
          return `
            <div class="item-card" ${j.status==='draft'?'style="border-color:var(--warn)"':''}>
              <div class="item-top">
                <div><span class="badge purple">${esc(kindLabels[j.kind] || j.kind)}</span> <span class="item-title" style="margin-left:6px">${esc(j.id)}</span></div>
                <div class="btn-row">
                  <span class="badge ${stCls}">${esc(j.status)}</span>
                  ${j.status==='draft' ? `
                    ${j.kind==='arc_compress' ? `<button class="btn sm" onclick="openEditArcDraftModal('${esc(j.id)}')">✏️ Править</button>` : ''}
                    <button class="btn sm primary" onclick="acceptMaintJob('${esc(j.id)}','${esc(j.kind)}')">✓ Принять</button>
                    <button class="btn sm danger" onclick="discardMaintJob('${esc(j.id)}')">✕ Отклонить</button>
                  ` : ''}
                </div>
              </div>
              ${previewHtml}
            </div>`;
        }).join('') : '<div class="empty">Задач сжатия пока нет — выбери эпизоды, убеждения или досье выше</div>'}
      </div>`;
    studioDrawPool();
    drawArcEpList();
    updateArcSelBtn();
  }
}

function updateRevBtn() {
  const n = reviewSelectedCalls.size;
  const cnt = document.getElementById('revSelCnt');
  const btn = document.getElementById('btnRunRev');
  if (cnt) cnt.textContent = 'Выбрано: ' + n;
  if (btn) { btn.disabled = n === 0; btn.textContent = '▶ Запустить разбор (' + n + ')'; }
}
function onTurnCheckClick(ev, idx, callId) {
  const checked = ev.target.checked;
  if (ev.shiftKey && reviewLastCheckedIdx >= 0) {
    const lo = Math.min(reviewLastCheckedIdx, idx);
    const hi = Math.max(reviewLastCheckedIdx, idx);
    for (let i = lo; i <= hi; i++) {
      const t = cache.reviewTurns[i];
      if (t && t.selectable) {
        if (checked) reviewSelectedCalls.add(t.call_id);
        else reviewSelectedCalls.delete(t.call_id);
      }
    }
    reviewLastCheckedIdx = idx;
    render();
    return;
  }
  if (checked) reviewSelectedCalls.add(callId);
  else reviewSelectedCalls.delete(callId);
  reviewLastCheckedIdx = idx;
  updateRevBtn();
}
function selectSuggestedTurns() {
  reviewSelectedCalls = new Set((cache.reviewTurns || []).filter(t => t.selectable).map(t => t.call_id));
  render();
}
function clearSelectedTurns() {
  reviewSelectedCalls = new Set();
  render();
}
function openConfirmTurnModal(idx) {
  const t = cache.reviewTurns[idx];
  if (!t) return;
  openModal(`
    <div class="card-head"><h3>Подтвердить ход #${t.seq} для разбора</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">Если ход не определился как «применён» или ты поправил его в игре, сохрани итоговый текст — он станет доступен для разбора.</div>
    <label class="fld"><span>Текст хода</span><textarea id="ctStory" style="min-height:160px">${esc(t.story || '')}</textarea></label>
    <div class="btn-row"><button class="btn primary" onclick="confirmTurnSave('${esc(t.call_id)}')">✓ Подтвердить и сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function confirmTurnSave(callId) {
  try {
    await apiPost('/panel/api/review/confirm-turn', { call_id: callId, story: document.getElementById('ctStory').value });
    reviewSelectedCalls.add(callId);
    closeModal(); toast('Ход подтверждён для разбора'); render();
  } catch (e) { toast(e.message, true); }
}

function renderDraftCard(job) {
  const out = job.output || {};
  const s1 = out.step1 || {};
  const s2 = out.step2 || {};
  if (!draftSelState || draftSelState.jobId !== job.id) {
    draftSelState = {
      jobId: job.id,
      episodes: new Set((s1.episodes || []).map((_, i) => i)),
      conflicts: new Set((s1.conflicts || []).flatMap((c, i) => ['cool','resolve'].includes(c.action) ? [] : [i])),
      hook_updates: new Set((s1.hook_updates || []).map((_, i) => i)),
      belief_updates: new Set((s2.belief_updates || []).map((_, i) => i)),
      relationship_updates: new Set((s2.relationship_updates || []).map((u, i) => u && u.warning ? -1 : i).filter(i => i >= 0)),
      goal_updates: new Set((s2.goal_updates || []).map((g, i) => g && g.warning ? -1 : i).filter(i => i >= 0)),
      life_updates: new Set((s2.life_updates || []).map((_, i) => i)),
      bond_updates: new Set((s2.bond_updates || []).map((_, i) => i)),
      protagonist_facts: new Set((s2.protagonist_facts || []).map((_, i) => i)),
      sheet_updates: new Set((s2.sheet_updates || []).map((_, i) => i)),
      commitments: new Set((s2.commitments || []).map((_, i) => i)),
      rumors: new Set(),
      rumor_updates: new Set(),
      lore_candidates: new Set(),
      keepsake_updates: new Set(),
      story_node_updates: new Set(),
      quest_updates: new Set((s2.quest_updates || []).map((_, i) => i)),
      quest_gm_updates: new Set((s2.quest_updates || []).map((q, i) => q && q.gm_updates ? i : -1).filter(i => i >= 0)),
      new_quests: new Set(),
      new_hooks: new Set((s2.new_hooks || []).map((_, i) => i)),
    };
  }
  const chk = (sec, i) => `<input type="checkbox" ${draftSelState[sec] && draftSelState[sec].has(i)?'checked':''} onchange="toggleDraftPick('${sec}',${i},this.checked)" style="width:auto;margin-right:6px">`;
  const chunks = s1.chunks_meta || [];
  return `
    <div class="card" style="border-color:var(--warn)">
      <div class="card-head">
        <div>
          <h2>Черновик разбора: ${esc(job.id)} ${out.current_date ? `<span class="badge accent" style="font-size:12px;vertical-align:middle">📅 ${esc(out.current_date)}</span>` : ''}</h2>
          ${chunks.length > 1 ? `<div style="font-size:12px;color:var(--muted);margin-top:2px">Разобрано по чанкам (${chunks.length}): ${chunks.map(c => `#${c.index} (${c.turns} х., ${c.episodes_found} эп.${c.game_date ? ', ' + c.game_date : ''})`).join(' · ')}</div>` : ''}
        </div>
        <div class="btn-row">
          <button class="btn" id="btnAuditRev" onclick='runReviewLossAudit(${jsAttr(job.id)})'>${out.loss_audit ? '↻ Перепроверить потери' : '🔍 Аудитор потерь'}</button>
          <button class="btn warn" id="btnRegenRev" onclick='openRegenerateReviewModal(${jsAttr(job.id)})'>↻ Перегенерировать</button>
          <button class="btn primary" onclick='acceptReviewJob(${jsAttr(job.id)})'>✓ Принять отмеченное в память</button>
          <button class="btn bad" onclick='discardReviewJob(${jsAttr(job.id)})'>✕ Отклонить</button>
        </div>
      </div>
      ${s1.recap ? `<div class="item-card"><b>Краткий итог:</b> ${esc(s1.recap)}</div>` : ''}
      ${out.loss_audit ? renderReviewLossAudit(job) : ''}
      <div class="two-col">
        <div>
          <h4>Шаг 1: События (${(s1.episodes||[]).length}), конфликты (${(s1.conflicts||[]).length}) и поводы</h4>
          ${(s1.conflicts || []).map((c, i) => {
            const pairLbl = (c.actor_a && c.actor_b) ? `${charName(c.actor_a)} ↔ ${charName(c.actor_b)}` : charName(c.actor_id);
            const sevMap = { hot: ['🔥 Горячий', 'bad'], rift: ['⚡ Ссора', 'bad'], tension: ['🧊 Трение', 'warn'] };
            const sm = sevMap[c.severity] || sevMap.tension;
            return `
            <div class="item-card" style="border-color:var(--${sm[1]})">
              <div class="item-top">
                <div>
                  ${chk('conflicts', i)}
                  <span class="badge ${sm[1]}">${sm[0]}: ${esc(pairLbl)}</span>
                  ${c.action && c.action !== 'open' ? `<span class="badge">${esc(({cool:'Остудить',resolve:'Закрыть',escalate:'Обострить'})[c.action] || c.action)}</span>` : ''}
                </div>
                <button class="btn sm" onclick="editDraftText('step1','conflicts',${i},'summary')">✎ Править</button>
              </div>
              ${c.previous_summary ? `<div class="item-meta">${c.previous_auto_cooled?'Остыл по таймеру':c.previous_status==='cooling'?'Остывает':'Сейчас'} · ${esc(c.previous_summary)}</div>` : ''}
              ${c.summary ? `<div class="item-body">${esc(c.summary)}</div>` : ''}
              ${c.evidence ? `<div style="border-left:2px solid var(--accent);padding-left:9px;margin:6px 0">${c.evidence_seq!=null?'Ход #'+esc(c.evidence_seq)+' · ':''}«${esc(c.evidence)}»</div>` : ''}
              ${['cool','resolve'].includes(c.action) ? `<div class="item-meta">${c.evidence_call?'Проверь цитату и отметь, если согласен.':'В старом разборе нет привязки к ходу. Для изменения нужен новый разбор.'}</div>` : ''}
              ${c.trigger ? `<div class="item-meta"><span>Триггер: ${esc(c.trigger)}</span></div>` : ''}
            </div>`;
          }).join('')}
          ${(s1.hook_updates || []).map((h, i) => `
            <div class="item-card">
              <div class="item-top"><div>${chk('hook_updates', i)}<span class="badge warn">Повод ${esc(h.hook_id)} → ${esc(h.action)}</span></div></div>
              <div class="item-meta">${esc(h.reason || '')}</div>
            </div>`).join('')}
          ${(s1.episodes || []).map((e, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  ${chk('episodes', i)}
                  <span class="badge accent">Эпизод</span>
                  ${e.date ? `<span class="badge">${esc(e.date)}</span>` : ''}
                  ${e.important ? `<span class="badge warn">⭐ Важное</span>` : ''}
                </div>
                <button class="btn sm" onclick="editDraftText('step1','episodes',${i},'text')">✎ Править</button>
              </div>
              <div class="item-body">${esc(e.text)}</div>
              ${(e.known_by || []).length ? `<div class="item-meta"><span>Свидетели: ${esc(charNamesList(e.known_by))}</span></div>` : ''}
            </div>`).join('')}
        </div>
        <div>
          <h4>Шаг 2: Отношения, жизни, цели, убеждения и мир</h4>

          ${(s2.relationship_updates || []).map((u, i) => `
            <div class="item-card" style="border-color:${u.warning ? 'var(--bad)' : 'color-mix(in srgb, var(--accent) 50%, var(--border))'}">
              <div class="item-top">
                <div>${chk('relationship_updates', i)}<span class="badge accent">❤️ Отношение: ${esc(charName(u.actor_id))}</span>${u.warning ? ` <span class="badge bad">⚠️ ${esc(u.warning)}</span>` : ''}</div>
                <button class="btn sm" onclick="editDraftText('step2','relationship_updates',${i},'relationship')">✎ Править</button>
              </div>
              ${u.why_changed ? `<div style="font-size:12px;color:var(--muted);margin-top:4px"><b>Причина сдвига:</b> ${esc(u.why_changed)}</div>` : ''}
              <div class="item-body" style="font-size:13px;margin-top:4px">${wordDiffHtml(u.before_relationship || '', u.relationship)}</div>
            </div>`).join('')}

          ${(s2.life_updates || []).map((l, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>${chk('life_updates', i)}<span class="badge ok">🌿 Чем живёт: ${esc(charName(l.actor_id))}</span>${l.updated_on ? ` <span class="badge">📅 ${esc(l.updated_on)}</span>` : ''}</div>
                <button class="btn sm" onclick="editDraftText('step2','life_updates',${i},'now')">✎ Править</button>
              </div>
              ${l.before_now ? `<div style="font-size:11.5px;color:var(--muted);margin-top:3px">Было: ${esc(l.before_now)}</div>` : ''}
              <div class="item-body" style="font-size:13px;margin-top:3px"><b>Сейчас:</b> ${esc(l.now)}</div>
              ${l.next ? `<div class="item-meta"><span>Дальше: ${esc(l.next)}</span></div>` : ''}
            </div>`).join('')}

          ${(s2.goal_updates || []).map((g, i) => `
            <div class="item-card" style="border-color:${g.warning ? 'var(--bad)' : 'color-mix(in srgb, var(--warn) 50%, var(--border))'}">
              <div class="item-top">
                <div>${chk('goal_updates', i)}<span class="badge warn">🎯 Долгосрочная цель: ${esc(charName(g.actor_id))}</span>${g.date ? ` <span class="badge">📅 ${esc(g.date)}</span>` : ''}${g.warning ? ` <span class="badge bad">⚠️ ${esc(g.warning)}</span>` : ''}</div>
                <button class="btn sm" onclick="editDraftText('step2','goal_updates',${i},'current_goal')">✎ Править</button>
              </div>
              ${g.why_changed ? `<div style="font-size:12px;color:var(--muted);margin-top:3px"><b>Почему сменилась:</b> ${esc(g.why_changed)}</div>` : ''}
              <div class="item-body" style="font-size:13px;margin-top:4px">${wordDiffHtml(g.before_goal || '', g.current_goal)}</div>
            </div>`).join('')}

          ${(s2.bond_updates || []).map((bd, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>${chk('bond_updates', i)}<span class="badge purple">🤝 Связь: ${esc(charName(bd.actor_a))} ↔ ${esc(charName(bd.actor_b))}</span> ${bd.tone ? `<span class="badge">${esc(bd.tone)}</span>` : ''}${bd.date ? ` <span class="badge">📅 ${esc(bd.date)}</span>` : ''}</div>
                <button class="btn sm" onclick="editDraftText('step2','bond_updates',${i},'summary')">✎ Править</button>
              </div>
              <div class="item-body" style="font-size:13px">${esc(bd.summary)}</div>
            </div>`).join('')}

          ${(s2.protagonist_facts || []).map((pf, i) => `
            <div class="item-card" style="border-color:var(--purple)">
              <div class="item-top">
                <div>${chk('protagonist_facts', i)}<span class="badge purple">🛡️ Факт о ${esc(PROTAGONIST_NAME)}: ${esc(pf.title || pf.id)}</span>${pf.date ? ` <span class="badge">📅 ${esc(pf.date)}</span>` : ''}</div>
                <button class="btn sm" onclick="editDraftText('step2','protagonist_facts',${i},'truth')">✎ Править</button>
              </div>
              ${pf.truth ? `<div class="item-body" style="font-size:13px">${esc(pf.truth)}</div>` : ''}
              ${pf.version_text ? `<div class="item-meta"><span>Версия (${esc(charNamesList(pf.heard_by || []))}): ${esc(pf.version_text)}</span></div>` : ''}
              ${(pf.known_by || []).length ? `<div class="item-meta"><span>Знают правду: ${esc(charNamesList(pf.known_by))}</span></div>` : ''}
            </div>`).join('')}

          ${(s2.belief_updates || []).map((b, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  ${chk('belief_updates', i)}
                  <span class="badge purple">🧠 ${esc(charName(b.actor_id))}</span>
                  <span class="badge ${b.action==='update'?'warn':'ok'}">${b.action==='update'?'🔄 Обновление':'✨ Новое'}</span>
                  ${(b.available_from || b.game_date) ? `<span class="badge">📅 ${esc(b.available_from || b.game_date)}</span>` : ''}
                </div>
                <button class="btn sm" onclick="editDraftText('step2','belief_updates',${i},'text')">✎ Править</button>
              </div>
              ${b.before_text ? `<div style="font-size:11.5px;color:var(--muted);margin-top:3px">Было: ${esc(b.before_text)}</div>` : ''}
              <div class="item-body">${esc(b.text)}</div>
              <div class="item-meta"><span>Источник: ${esc(b.evidence || '—')}</span></div>
            </div>`).join('')}

          ${(s2.sheet_updates || []).map((u, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>${chk('sheet_updates', i)}<span class="badge">Досье (устар. формат): ${esc(charName(u.actor_id))}</span></div>
                <button class="btn sm" onclick="editDraftText('step2','sheet_updates',${i},'relationship')">✎ Править</button>
              </div>
              ${u.relationship ? `<div style="font-size:12px;color:var(--muted);margin-top:4px">Отношение (до → после):</div><div class="item-body" style="font-size:13px">${wordDiffHtml(u.before_relationship || '', u.relationship)}</div>` : ''}
              ${u.current_goal ? `<div style="font-size:12px;color:var(--muted);margin-top:6px">Цель (до → после):</div><div class="item-body" style="font-size:13px">${wordDiffHtml(u.before_goal || '', u.current_goal)}</div>` : ''}
            </div>`).join('')}

          ${(s2.commitments || []).map((c, i) => {
            const cmDate = c.date || c.game_date || '';
            const cmDue = c.due || c.deadline || '';
            return `
            <div class="item-card">
              <div class="item-top">
                <div>
                  ${chk('commitments', i)}
                  <span class="badge accent">📜 Обязательство (${esc(c.status || 'open')})</span>
                  ${cmDate ? `<span class="badge">📅 ${esc(cmDate)}</span>` : '<span class="badge warn">без даты</span>'}
                  ${cmDue ? `<span class="badge warn">⏰ срок: ${esc(cmDue)}</span>` : ''}
                </div>
                <button class="btn sm" onclick="editDraftText('step2','commitments',${i},'text')">✎ Править</button>
              </div>
              <div class="item-body">${esc(c.text)}</div>
              ${(c.promised_to || []).length ? `<div class="item-meta"><span>Участники: ${esc(charNamesList(c.promised_to))}</span></div>` : ''}
            </div>`;
          }).join('')}

          ${(s2.rumors || []).map((r, i) => rmReviewCard(r, i, chk('rumors', i))).join('')}
          ${(s2.rumor_updates || []).map((u, i) => rmUpdateReviewCard(u, i, chk('rumor_updates', i))).join('')}

          ${(s2.lore_candidates || []).map((a,i) => loreDraftCard(a, i, chk('lore_candidates',i), 'review')).join('')}
          ${s2.story_node_updates?.length ? '<h3>Сюжетные узлы</h3><div class="item-meta">Отметь только подтверждённые изменения.</div>' : ''}
          ${(s2.story_node_updates || []).map((n,i)=>storyReviewCard(n,i,chk('story_node_updates',i))).join('')}
          ${(s2.keepsake_updates || []).map((a,i)=>ksReviewCard(a,i,chk('keepsake_updates',i))).join('')}
          ${(s2.quest_updates || []).map((q,i)=>qReviewCard(q,i,chk('quest_updates',i),chk('quest_gm_updates',i))).join('')}
          ${(s2.new_quests || []).map((nq,i)=>qNewReviewCard(nq,i,chk('new_quests',i))).join('')}
          ${(s2.new_hooks || []).map((h, i) => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  ${chk('new_hooks', i)}
                  <span class="badge warn">✨ Новый повод: ${esc(charName(h.actor_id))}</span>
                  ${(h.target_ids || []).length ? `<span class="badge">→ ${esc(charNamesList(h.target_ids))}</span>` : ''}
                  ${h.created_day ? `<span class="badge">📅 ${esc(h.created_day)}</span>` : ''}
                  ${h.expires_day ? `<span class="badge warn">⏳ до ${esc(h.expires_day)}</span>` : ''}
                </div>
                <button class="btn sm" onclick="editDraftText('step2','new_hooks',${i},'text')">✎ Править</button>
              </div>
              ${h.title ? `<div style="font-weight:600;font-size:13px;margin-top:3px">${esc(h.title)}</div>` : ''}
              <div class="item-body" style="font-size:13px">${esc(h.text)}</div>
            </div>`).join('')}
        </div>
      </div>
    </div>
  `;
}

function renderReviewLossAudit(job) {
  const au = (job.output || {}).loss_audit;
  if (!au) return '';
  const st = au.status || 'clean';
  const stBadge = st === 'critical'
    ? '<span class="badge bad">🚨 Критичные потери</span>'
    : (st === 'warnings' ? '<span class="badge warn">⚠️ Есть находки</span>' : '<span class="badge ok">✅ Потерь не найдено</span>');
  const cats = [
    ['fixes', '🛠️ Правки к черновику'],
    ['missing_commitments', '📜 Пропущенные обязательства'],
    ['missing_episodes', '📝 Пропущенные эпизоды'],
    ['missing_hooks', '✨ Пропущенные поводы NPC'],
    ['missing_beliefs', '🧠 Пропущенные убеждения'],
    ['missing_protagonist_facts', '🛡️ Пропущенные факты о ' + PROTAGONIST_NAME],
  ];
  const pendingCount = cats.reduce((acc, [k]) => acc + (au[k] || []).filter(x => x && !x.applied).length, 0);
  const det = au.deterministic_warnings || [];
  const rowHtml = (cat, item) => {
    const done = !!item.applied;
    let body = '';
    if (cat === 'fixes') {
      body = `<div><b>${esc(item.target)} #${(item.index ?? 0) + 1}:</b> ${esc(item.issue || '')}</div>`
        + `<div style="font-size:11.5px;color:var(--muted);margin-top:3px">Патч: <code>${esc(JSON.stringify(item.patch || {}))}</code></div>`;
    } else if (cat === 'missing_commitments') {
      body = `<div>${esc(item.text || '')}</div>`
        + `<div class="item-meta">${item.date ? `<span>📅 ${esc(item.date)}</span>` : ''}${item.due ? `<span>⏰ срок: ${esc(item.due)}</span>` : ''}${(item.promised_to || []).length ? `<span>Участники: ${esc(charNamesList(item.promised_to))}</span>` : ''}${item.reason ? `<span>Причина: ${esc(item.reason)}</span>` : ''}</div>`;
    } else if (cat === 'missing_episodes') {
      body = `<div>${esc(item.text || '')}</div>`
        + `<div class="item-meta">${item.date ? `<span>📅 ${esc(item.date)}</span>` : ''}${(item.known_by || []).length ? `<span>Свидетели: ${esc(charNamesList(item.known_by))}</span>` : ''}${item.reason ? `<span>Причина: ${esc(item.reason)}</span>` : ''}</div>`;
    } else if (cat === 'missing_hooks') {
      body = `<div><b>${esc(charName(item.actor_id))}${item.title ? ' — ' + esc(item.title) : ''}:</b> ${esc(item.text || '')}</div>`
        + `<div class="item-meta">${item.created_day ? `<span>📅 ${esc(item.created_day)}</span>` : ''}${item.expires_day ? `<span>⏳ до ${esc(item.expires_day)}</span>` : ''}${item.reason ? `<span>Причина: ${esc(item.reason)}</span>` : ''}</div>`;
    } else if (cat === 'missing_beliefs') {
      body = `<div><b>${esc(charName(item.actor_id))}:</b> ${esc(item.text || '')}</div>`
        + `<div class="item-meta">${item.available_from ? `<span>📅 ${esc(item.available_from)}</span>` : ''}${item.reason ? `<span>Причина: ${esc(item.reason)}</span>` : ''}</div>`;
    } else {
      body = `<div><b>${esc(item.title || '')}:</b> ${esc(item.truth || item.version_text || '')}</div>`
        + `<div class="item-meta">${item.date ? `<span>📅 ${esc(item.date)}</span>` : ''}${item.reason ? `<span>Причина: ${esc(item.reason)}</span>` : ''}</div>`;
    }
    return `
      <div class="item-card" style="padding:8px 10px;opacity:${done ? '0.65' : '1'};border-color:${done ? 'var(--ok)' : 'var(--border)'}">
        <div class="item-top" style="align-items:flex-start;gap:8px">
          <div style="flex:1;min-width:0;font-size:12.5px">${body}</div>
          <div>${done ? '<span class="badge ok">✓ Применено</span>' : `<button class="btn sm primary" onclick="applyReviewAuditItem('${esc(job.id)}','${esc(item.finding_id)}',false)">${cat === 'fixes' ? '✓ Применить' : '+ В черновик'}</button>`}</div>
        </div>
      </div>`;
  };
  return `
    <div class="item-card" style="border-color:${st==='critical'?'var(--bad)':(st==='warnings'?'var(--warn)':'var(--ok)')};margin-bottom:12px">
      <div class="item-top">
        <div>${stBadge} <b style="margin-left:6px">Аудитор потерь и дат</b></div>
        ${pendingCount > 0 ? `<button class="btn sm primary" onclick="applyReviewAuditItem('${esc(job.id)}','',true)">✓ Применить все (${pendingCount})</button>` : ''}
      </div>
      ${au.summary ? `<div style="font-size:12.5px;margin-top:4px">${esc(au.summary)}</div>` : ''}
      ${det.length ? `<div style="margin-top:6px;padding:6px 8px;border-left:2px solid var(--warn);font-size:12px">${det.map(w => `<div>• ${esc(w.message)}</div>`).join('')}</div>` : ''}
      ${cats.map(([k, label]) => {
        const arr = au[k] || [];
        if (!arr.length) return '';
        return `<div style="margin-top:8px"><div style="font-size:12px;font-weight:600;color:var(--muted);margin-bottom:4px">${esc(label)} (${arr.length})</div>${arr.map(x => rowHtml(k, x)).join('')}</div>`;
      }).join('')}
    </div>`;
}

async function runReviewLossAudit(jobId) {
  const btn = document.getElementById('btnAuditRev');
  if (btn) { btn.disabled = true; btn.textContent = 'Проверяю…'; }
  try {
    await apiPost('/panel/api/review/audit-losses', { job_id: jobId });
    toast('Аудитор потерь завершил проверку');
    render();
  } catch (e) {
    toast('Ошибка аудитора: ' + e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = '🔍 Аудитор потерь'; }
  }
}

async function applyReviewAuditItem(jobId, findingId, applyAll) {
  try {
    const r = await apiPost('/panel/api/review/audit-losses/apply', {
      job_id: jobId,
      finding_id: findingId || '',
      apply_all: !!applyAll,
    });
    if (draftSelState && draftSelState.jobId === jobId && r.added) {
      for (const [sec, idxs] of Object.entries(r.added)) {
        if (!draftSelState[sec]) draftSelState[sec] = new Set();
        (idxs || []).forEach(i => draftSelState[sec].add(i));
      }
    }
    toast(applyAll ? 'Все находки применены к черновику' : 'Находка добавлена в черновик');
    render();
  } catch (e) { toast(e.message, true); }
}

function toggleDraftPick(sec, idx, checked) {
  if (!draftSelState || !draftSelState[sec]) return;
  if (checked) draftSelState[sec].add(idx); else draftSelState[sec].delete(idx);
}
function editDraftText(stepKey, arrKey, idx, field) {
  const job = cache.reviewDraft;
  if (!job || !job.output) return;
  const item = (((job.output[stepKey] || {})[arrKey] || [])[idx] || {});
  const cur = item[field] || '';
  let extraDates = '';
  if (arrKey === 'commitments') {
    extraDates = `<div class="two-col" style="margin-top:8px">
      <label class="fld"><span>Дата заключения (YYYY-MM-DD)</span><input type="text" id="edDraftDate" value="${esc(item.date || item.game_date || '')}" placeholder="1180-06-01"></label>
      <label class="fld"><span>Срок / due (YYYY-MM-DD)</span><input type="text" id="edDraftDue" value="${esc(item.due || item.deadline || '')}" placeholder="1180-06-02"></label>
    </div>`;
  } else if (arrKey === 'episodes') {
    extraDates = `<label class="fld" style="margin-top:8px"><span>Дата (YYYY-MM-DD)</span><input type="text" id="edDraftDate" value="${esc(item.date || item.game_date || '')}" placeholder="1180-06-01"></label>`;
  } else if (arrKey === 'new_hooks') {
    extraDates = `<div class="two-col" style="margin-top:8px">
      <label class="fld"><span>Создан (YYYY-MM-DD)</span><input type="text" id="edDraftCreated" value="${esc(item.created_day || '')}" placeholder="1180-06-01"></label>
      <label class="fld"><span>Истекает (YYYY-MM-DD)</span><input type="text" id="edDraftExpires" value="${esc(item.expires_day || '')}" placeholder="1180-06-05"></label>
    </div>`;
  }
  openModal(`
    <div class="card-head"><h3>Правка пункта черновика</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Текст</span><textarea id="edDraftTxt" style="min-height:130px">${esc(cur)}</textarea></label>
    ${extraDates}
    <div class="btn-row"><button class="btn primary" onclick="saveDraftEdit('${stepKey}','${arrKey}',${idx},'${field}')">💾 Сохранить правку</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function saveDraftEdit(stepKey, arrKey, idx, field) {
  const job = cache.reviewDraft;
  if (!job || !job.output) return;
  const clone = JSON.parse(JSON.stringify(job.output));
  const target = clone[stepKey][arrKey][idx];
  target[field] = document.getElementById('edDraftTxt').value.trim();
  const dEl = document.getElementById('edDraftDate');
  if (dEl) {
    const dVal = dEl.value.trim();
    target.date = dVal;
    target.game_date = dVal;
  }
  const dueEl = document.getElementById('edDraftDue');
  if (dueEl) {
    const dueVal = dueEl.value.trim();
    target.due = dueVal;
    target.deadline = dueVal;
  }
  const crEl = document.getElementById('edDraftCreated');
  if (crEl) target.created_day = crEl.value.trim();
  const exEl = document.getElementById('edDraftExpires');
  if (exEl) target.expires_day = exEl.value.trim();
  try {
    await apiPost('/panel/api/review/draft-edit', { job_id: job.id, draft: clone });
    closeModal(); toast('Правка сохранена в черновике'); render();
  } catch (e) { toast(e.message, true); }
}

async function runTwoStepReview() {
  const btn = document.getElementById('btnRunRev');
  const ids = [...reviewSelectedCalls];
  if (!ids.length) { toast('Выбери хотя бы один ход', true); return; }
  if (btn) { btn.disabled = true; btn.textContent = 'Идёт разбор…'; }
  try {
    await apiPost('/panel/api/review/run', { call_ids: ids });
    toast('Черновик разбора готов!');
    render();
  } catch (e) { toast('Ошибка разбора: ' + e.message, true); if (btn) { btn.disabled = false; updateRevBtn(); } }
}
async function acceptReviewJob(jid) {
  try {
    const selected = draftSelState && draftSelState.jobId === jid ? {
      episodes: [...draftSelState.episodes],
      conflicts: [...draftSelState.conflicts],
      hook_updates: [...draftSelState.hook_updates],
      belief_updates: [...draftSelState.belief_updates],
      relationship_updates: [...draftSelState.relationship_updates],
      goal_updates: [...draftSelState.goal_updates],
      life_updates: [...draftSelState.life_updates],
      bond_updates: [...draftSelState.bond_updates],
      protagonist_facts: [...draftSelState.protagonist_facts],
      sheet_updates: [...draftSelState.sheet_updates],
      commitments: [...draftSelState.commitments],
      rumors: [...draftSelState.rumors],
      rumor_updates: [...draftSelState.rumor_updates],
      lore_candidates: [...draftSelState.lore_candidates],
      keepsake_updates: [...draftSelState.keepsake_updates],
      story_node_updates: [...draftSelState.story_node_updates],
      quest_updates: [...(draftSelState.quest_updates || [])],
      quest_gm_updates: [...(draftSelState.quest_gm_updates || [])],
      new_quests: [...(draftSelState.new_quests || [])],
      new_hooks: [...draftSelState.new_hooks],
    } : null;
    const r = await apiPost('/panel/api/review/accept', { job_id: jid, selected, expected_commit:cache.overview.active_commit });
    unlockedNotice(r);
    draftSelState = null;
    reviewSelectionInitialized = false;
    toast('Принято в память (точка #' + r.commit_id + ')');
    render();
  } catch (e) { toast(e.message, true); }
}
async function discardReviewJob(jid) {
  try {
    await apiPost('/panel/api/review/discard', { job_id: jid });
    draftSelState = null;
    toast('Черновик отклонён'); render();
  } catch (e) { toast(e.message, true); }
}
function openRegenerateReviewModal(jobId) {
  openModal(`
    <div class="card-head"><h3>↻ Перегенерировать разбор</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">Текущий черновик будет отклонён, и разбор запустится заново по тем же самым ходам.</div>
    <label class="fld"><span>Подсказка модели (необязательно)</span><textarea id="regenHint" style="min-height:90px" placeholder="Например: не забудь разговор со Львами про завтрашнее задание; проверь детали последнего хода…"></textarea></label>
    <div class="btn-row">
      <button class="btn warn" id="btnRegenSubmit" onclick='submitRegenerateReview(${jsAttr(jobId)})'>↻ Перегенерировать</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
}
async function submitRegenerateReview(jobId) {
  const btn = document.getElementById('btnRegenSubmit');
  const hint = (document.getElementById('regenHint')?.value || '').trim();
  if (btn) { btn.disabled = true; btn.textContent = 'Перегенерирую…'; }
  try {
    await apiPost('/panel/api/review/regenerate', { job_id: jobId, operator_hint: hint });
    draftSelState = null;
    closeModal();
    toast('Черновик разбора перегенерирован!');
    render();
  } catch (e) {
    toast('Ошибка перегенерации: ' + e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = '↻ Перегенерировать'; }
  }
}
async function revertAcceptedReview(jobId, acceptedCommitId) {
  if (!confirm(`Откатить принятый разбор ${jobId} (точка #${acceptedCommitId})? Эпизоды и правки этого разбора будут сняты, а ходы снова станут доступны для разбора.`)) return;
  try {
    const r = await apiPost('/panel/api/review/revert', { job_id: jobId, expected_commit: acceptedCommitId });
    draftSelState = null;
    reviewSelectionInitialized = false;
    toast('Разбор откачен к точке #' + r.commit_id);
    render();
  } catch (e) { toast(e.message, true); }
}
async function retireTaintedEpisode(evId) {
  try {
    await apiPost('/panel/api/review/audit/retire', { event_id: evId });
    toast('Эпизод #' + evId + ' снят из активной памяти'); render();
  } catch (e) { toast(e.message, true); }
}
function drawArcEpList() {
  const wrap = document.getElementById('arcEpList');
  if (!wrap) return;
  const q = (document.getElementById('arcEpSearch')?.value || '').trim().toLowerCase();
  const protectImp = window._arcProtectImportant !== false;
  const eps = (window._maintEps || []).filter(e => {
    if (!q) return true;
    const kbNames = charNamesList(e.known_by || []).toLowerCase();
    return (e.text || '').toLowerCase().includes(q) || (e.date || '').includes(q) || kbNames.includes(q);
  });
  if (!eps.length) { wrap.innerHTML = '<div class="empty" style="padding:12px">Нет подходящих незакреплённых эпизодов</div>'; return; }
  wrap.innerHTML = eps.slice(0, 120).map(e => {
    const locked = protectImp && !!e.important;
    const on = !locked && window._arcSelIds && window._arcSelIds.has(e.id);
    const kb = (e.known_by || []).filter(x => x !== PROTAGONIST_ID);
    return `
      <label style="display:flex;gap:8px;align-items:flex-start;padding:5px 6px;border-bottom:1px solid var(--border);cursor:${locked?'not-allowed':'pointer'};opacity:${locked?'0.6':'1'};font-size:12.5px">
        <input type="checkbox" ${on?'checked':''} ${locked?'disabled':''} onchange="toggleArcEp(${e.id}, this.checked)" style="width:auto;margin-top:2px">
        <div style="flex:1;min-width:0">
          <span class="badge accent">${esc(e.date || 'без даты')}</span>
          ${e.important ? `<span class="badge warn">${locked ? '🔒 ⭐ Важное' : '⭐ Важное'}</span>` : ''}
          <span style="color:var(--muted)">#${e.id}</span>
          <span style="margin-left:4px">${esc(e.text || '')}</span>
          ${kb.length ? `<div style="font-size:11px;color:var(--muted);margin-top:2px">👥 ${esc(charNamesList(kb))}</div>` : ''}
        </div>
      </label>`;
  }).join('') + (eps.length > 120 ? `<div style="font-size:11.5px;color:var(--muted);padding:6px">Показаны первые 120 из ${eps.length} — сузь поиск или выбери кластер выше.</div>` : '');
}
function updateArcSelBtn() {
  const btn = document.getElementById('btnRunArc');
  const prev = document.getElementById('arcKnowersPreview');
  const sel = window._arcSelIds || new Set();
  const n = sel.size;
  if (btn) { btn.disabled = n < 2; btn.textContent = '🗜️ Сжать выбранные (' + n + ')'; }
  if (!prev) return;
  if (n < 2) { prev.innerHTML = ''; return; }
  const chosen = (window._maintEps || []).filter(e => sel.has(e.id));
  const sets = chosen.map(e => new Set((e.known_by || []).filter(Boolean))).filter(s => s.size > 0);
  let common = [];
  if (sets.length) {
    common = [...sets[0]].filter(x => sets.every(s => s.has(x))).sort();
  }
  const unionSet = new Set();
  chosen.forEach(e => (e.known_by || []).forEach(x => { if (x) unionSet.add(x); }));
  const commonNpcs = common.filter(x => x !== PROTAGONIST_ID);
  const unionNpcs = [...unionSet].filter(x => x !== PROTAGONIST_ID);
  const partialNpcs = unionNpcs.filter(x => !common.includes(x));
  const dates = chosen.map(e => (e.date || '').slice(0, 10)).filter(Boolean).sort();
  const dRange = dates.length ? (dates[0] === dates[dates.length - 1] ? dates[0] : `${dates[0]}..${dates[dates.length - 1]}`) : '';
  const dBadge = dRange ? ` <span class="badge accent" style="margin-left:6px">📅 ${esc(dRange)}</span>` : '';
  if (sets.length && !commonNpcs.length && unionNpcs.length >= 2) {
    prev.innerHTML = `<div class="item-card" style="margin-bottom:0;padding:8px 10px;border-color:var(--bad);font-size:12.5px">
      <b style="color:var(--bad)">⚠️ Разные компании свидетелей!</b>${dBadge} В строгом пересечении не осталось ни одного NPC (участвовали: ${esc(charNamesList(unionNpcs))}). Лучше сжать каждую сцену отдельно через кластеры выше.
    </div>`;
  } else if (!unionNpcs.length) {
    prev.innerHTML = `<div class="item-card" style="margin-bottom:0;padding:8px 10px;border-color:var(--border);font-size:12.5px">
      <b>🌍 Соло / публичные эпизоды (${n}):</b>${dBadge} без привязки к конкретным NPC.
    </div>`;
  } else {
    prev.innerHTML = `<div class="item-card" style="margin-bottom:0;padding:8px 10px;border-color:var(--ok);font-size:12.5px">
      <b>👥 В арке останутся общие свидетели:</b> ${esc(charNamesList(common.length ? common : [...unionSet]))}${dBadge}
      ${partialNpcs.length ? `<span style="color:var(--muted);margin-left:8px">(были лишь в части эпизодов: ${esc(charNamesList(partialNpcs))})</span>` : ''}
    </div>`;
  }
}
function setArcProtectImportant(checked) {
  window._arcProtectImportant = !!checked;
  if (checked && window._arcSelIds) {
    const impIds = new Set((window._maintEps || []).filter(e => e.important).map(e => e.id));
    impIds.forEach(id => window._arcSelIds.delete(id));
  }
  render();
}
function selectArcCluster(clusterId) {
  const cl = (window._maintClusters || []).find(c => c.id === clusterId);
  if (!cl) return;
  if (!window._arcSelIds) window._arcSelIds = new Set();
  const allOn = cl.event_ids.every(id => window._arcSelIds.has(id));
  window._arcSelIds.clear();
  if (!allOn) cl.event_ids.forEach(id => window._arcSelIds.add(id));
  render();
}
function toggleArcEp(eid, checked) {
  if (!window._arcSelIds) window._arcSelIds = new Set();
  if (checked) window._arcSelIds.add(eid); else window._arcSelIds.delete(eid);
  updateArcSelBtn();
}
function toggleArcDay(dayStr) {
  if (!window._arcSelIds) window._arcSelIds = new Set();
  const grp = (window._maintDayGroups || []).find(g => g.date === dayStr);
  if (!grp) return;
  const ids = window._arcProtectImportant !== false ? (grp.regular_event_ids || []) : (grp.event_ids || []);
  const allOn = ids.length > 0 && ids.every(id => window._arcSelIds.has(id));
  ids.forEach(id => { if (allOn) window._arcSelIds.delete(id); else window._arcSelIds.add(id); });
  render();
}
function selectOldArcEpisodes() {
  if (!window._arcSelIds) window._arcSelIds = new Set();
  window._arcSelIds.clear();
  const cur = window._maintCurDate || '';
  const protectImp = window._arcProtectImportant !== false;
  const eps = (window._maintEps || []);
  let picked = 0;
  for (const e of eps) {
    if (picked >= 25) break;
    if (protectImp && e.important) continue;
    if (!e.date || (cur && e.date < cur)) {
      if (cur && e.date) {
        const d1 = Date.parse(e.date), d2 = Date.parse(cur);
        if (!isNaN(d1) && !isNaN(d2) && ((d2 - d1) / 86400000) < 5) continue;
      }
      window._arcSelIds.add(e.id);
      picked++;
    }
  }
  drawArcEpList();
  updateArcSelBtn();
  toast('Выбрано старых эпизодов: ' + picked + (protectImp ? ' (без ⭐ Важных)' : ''));
}
async function runArcCompress() {
  const ids = [...(window._arcSelIds || [])];
  if (ids.length < 2) { toast('Выбери минимум 2 эпизода', true); return; }
  const btn = document.getElementById('btnRunArc');
  if (btn) { btn.disabled = true; btn.textContent = 'Модель сжимает арку…'; }
  try {
    const title = document.getElementById('arcTitleInput')?.value || '';
    const includeImportant = window._arcProtectImportant === false;
    await apiPost('/panel/api/maintenance/arc', { event_ids: ids, title, include_important: includeImportant });
    window._arcSelIds.clear();
    toast('Черновик арки создан — проверь свидетелей и нажми «Принять»');
    render();
  } catch (e) { toast(e.message, true); updateArcSelBtn(); }
}
function openEditArcDraftModal(jobId) {
  const j = (window._maintJobs || []).find(x => x.id === jobId);
  if (!j || !j.output) return;
  const out = j.output;
  const uk = out.union_knowers || [];
  openModal(`
    <div class="card-head"><h3>✏️ Редактировать черновик арки</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название арки</span><input type="text" id="edArcTitle" value="${esc(out.title || '')}"></label>
    <div class="two-col">
      <label class="fld"><span>Начало периода (YYYY-MM-DD)</span><input type="text" id="edArcStart" value="${esc(out.game_date || out.date || '')}"></label>
      <label class="fld"><span>Конец периода (YYYY-MM-DD)</span><input type="text" id="edArcEnd" value="${esc(out.game_date_end || out.date || '')}"></label>
    </div>
    <label class="fld"><span>Текст арки</span><textarea id="edArcSum" rows="5">${esc(out.summary || '')}</textarea></label>
    <label class="fld"><span>Свидетели (known_by — кто знает об этой арке)</span>${charPickerHtml('edArcKb', { multi: true, includeProtagonist: true, selected: out.known_by || [] })}</label>
    ${uk.length ? `<div style="font-size:12px;color:var(--muted);margin-bottom:10px">Все, кто мелькал в исходных эпизодах: ${esc(charNamesList(uk))} <button class="btn sm" style="margin-left:6px" onclick='fillArcUnionKnowers(${jsAttr(uk)})'>Подставить всех</button></div>` : ''}
    <label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:12px">
      <input type="checkbox" id="edArcImp" ${out.important ? 'checked' : ''} style="width:auto">
      <span>⭐ Пометить арку как важное воспоминание (не остывает ниже 55%)</span>
    </label>
    <div class="btn-row">
      <button class="btn primary" onclick="saveArcDraftEdit('${esc(jobId)}')">💾 Сохранить черновик</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  mountCharPicker('edArcKb');
}
function fillArcUnionKnowers(ukList) {
  if (_pickers.edArcKb) {
    _pickers.edArcKb.selected = [...new Set(ukList || [])];
    mountCharPicker('edArcKb');
  }
}
async function saveArcDraftEdit(jobId) {
  try {
    await apiPost('/panel/api/maintenance/arc/update', {
      job_id: jobId,
      title: document.getElementById('edArcTitle').value,
      date_start: document.getElementById('edArcStart').value,
      date_end: document.getElementById('edArcEnd').value,
      summary: document.getElementById('edArcSum').value,
      known_by: cpVal('edArcKb'),
      important: document.getElementById('edArcImp').checked,
    });
    closeModal();
    toast('Черновик арки обновлён');
    render();
  } catch (e) { toast(e.message, true); }
}
async function runMaintBeliefCompress(actorId) {
  const btn = document.getElementById('btnBcmp_' + actorId);
  if (btn) { btn.disabled = true; btn.textContent = 'Сжимаю…'; }
  try {
    await apiPost('/panel/api/belief/compress', { actor_id: actorId, target_max: 12 });
    toast('Черновик сжатия убеждений готов — проверь в списке ниже');
    render();
  } catch (e) { toast(e.message, true); if (btn) { btn.disabled = false; btn.textContent = '🗜️ Сжать до 12'; } }
}
async function runCondense(actorId) {
  const btn = document.getElementById('btnCnd_' + actorId);
  if (btn) { btn.disabled = true; btn.textContent = 'Сжимаю…'; }
  try {
    await apiPost('/panel/api/maintenance/condense', { actor_id: actorId });
    toast('Черновик сжатия досье создан'); render();
  } catch (e) { toast(e.message, true); if (btn) { btn.disabled = false; btn.textContent = '🗜️ Сжать'; } }
}
async function acceptMaintJob(jid, kind) {
  try {
    const r = await apiPost('/panel/api/maintenance/accept', { job_id: jid, kind });
    toast('Сжатие применено (точка #' + r.commit_id + ')'); render();
  } catch (e) { toast(e.message, true); }
}
async function discardMaintJob(jid) {
  try {
    await apiPost('/panel/api/maintenance/discard', { job_id: jid });
    toast('Черновик отклонён'); render();
  } catch (e) { toast(e.message, true); }
}
async function unfoldArc(arcId, title='') {
  if (!confirm(`Развернуть арку «${title || arcId}»? Все исходные эпизоды вернутся в активную память, а сама арка будет убрана.`)) return;
  try {
    const r = await apiPost('/panel/api/maintenance/arc/unfold', { arc_id: arcId });
    toast(`Арка развёрнута — восстановлено эпизодов: ${r.restored_count} (точка #${r.commit_id})`);
    render();
  } catch (e) { toast(e.message, true); }
}
