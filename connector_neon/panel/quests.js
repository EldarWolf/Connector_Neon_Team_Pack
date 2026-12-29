/* ===================== 12. LIVING QUESTS (ДОСКА ДЕЛА) ===================== */
let _questsData = null;
let _questsStatusFilter = 'active';
let _questsKindFilter = 'all';
let _questsSearch = '';
let _selectedQuestId = null;
let _revealedQuestSpoilers = new Set();

const QUEST_KIND_RU = {
  investigation: 'Расследование',
  arc: 'Арка',
  mission: 'Миссия',
  personal: 'Личное',
  politics: 'Политика',
};
const QUEST_STATUS_RU = {
  active: ['Активен', 'ok'],
  paused: ['На паузе', 'warn'],
  completed: ['Завершён', 'accent'],
  failed: ['Провален', 'bad'],
  abandoned: ['Прерван', ''],
};
const QUEST_REASON_RU = {
  pinned: '📌 Закреплён',
  linked_armed_node: '🔗 Взведённый узел графа',
  triggered_clue: '🎯 Сработала улика',
  mention: 'Упоминание',
  place: 'Место',
  party_actor: 'Участник дела',
  related_actor: 'Фигура дела',
  no_scene_relevance: 'Не касается сцены',
  budget: 'Лимит слотов',
};

function _qReasonLabel(reason) {
  return String(reason || '').split('+').filter(Boolean).map(r => QUEST_REASON_RU[r] || r).join(' · ') || '—';
}

function questsTrace(tr) {
  const qt = tr && tr.quests;
  if (!qt) return '';
  const sel = qt.selected || [];
  const skip = qt.skipped || [];
  if (!sel.length && !skip.length) return '';
  return `<details class="item-card" style="margin:8px 0">
    <summary style="cursor:pointer;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <b>📜 Квесты в сцене</b>
      <span class="badge accent">${sel.length} / ${Number(qt.budget ?? 3)}</span>
      ${sel.map(q => `<span class="badge ok">${esc(q.title)}${q.triggered_clues_count ? ' · 🎯' + q.triggered_clues_count : ''}</span>`).join('')}
    </summary>
    ${sel.length ? `<div style="margin-top:8px">${sel.map(q => `
      <div class="item-meta" style="margin-bottom:4px">
        <b>${esc(q.title)}</b> · ${esc(_qReasonLabel(q.reason))} · фактов: ${Number(q.facts_count || 0)} · зацепок: ${Number(q.leads_count || 0)}
        ${q.triggered_clues_count ? ` · <span style="color:var(--ok)">сработало улик: ${Number(q.triggered_clues_count)}</span>` : ''}
        ${q.blind_spoiler ? ' · 🔒 спойлер скрыт' : ''}
      </div>`).join('')}</div>` : ''}
    ${skip.length ? `<div class="item-meta" style="margin-top:6px"><b>Отсеяны:</b> ${skip.map(s => `<span class="chip">${esc(s.title)}: ${esc(_qReasonLabel(s.reason))}</span>`).join('')}</div>` : ''}
  </details>`;
}

function qReviewCard(q, i, chkHtml, gmChkHtml) {
  const addKnown = q.add_known || [];
  const disc = q.discover_clues || [];
  const addLeads = q.add_leads || [];
  const closeLeads = q.close_leads || [];
  const gm = q.gm_updates;
  const isBlind = !!q.blind_spoiler;
  return `
    <div class="item-card" style="border-color:var(--accent)">
      <div class="item-top">
        <div>
          ${chkHtml}
          <span class="badge accent">📜 Квест: ${esc(q.title || q.quest_id)}</span>
          ${q.set_status ? `<span class="badge warn">→ ${esc((QUEST_STATUS_RU[q.set_status] || [q.set_status])[0])}</span>` : ''}
          ${isBlind ? '<span class="badge purple">🔒 Слепой режим</span>' : ''}
        </div>
      </div>
      ${addKnown.length ? `<div style="margin-top:6px;font-size:12.5px"><b>Новые факты (канон):</b>${addKnown.map(f => `<div style="margin:3px 0">• ${f.date ? `<span class="badge">${esc(f.date)}</span> ` : ''}${esc(f.text)}${(f.known_by || []).length ? ` <span class="muted">(знают: ${esc(charNamesList(f.known_by))})</span>` : ''}</div>`).join('')}</div>` : ''}
      ${disc.length ? `<div class="item-meta">🎯 Открыты скрытые улики: <b>${disc.length}</b> (${esc(disc.join(', '))})</div>` : ''}
      ${addLeads.length ? `<div style="margin-top:6px;font-size:12.5px"><b>Новые зацепки:</b>${addLeads.map(l => `<div style="margin:2px 0">• ${esc(l.text)}</div>`).join('')}</div>` : ''}
      ${closeLeads.length ? `<div class="item-meta">Закрываются зацепки: ${esc(closeLeads.map(c => c.lead_id + ' (' + c.status + ')').join(', '))}</div>` : ''}
      ${q.world_pressure ? `<div style="margin-top:6px;font-size:12.5px"><b>Давление мира:</b> ${esc(q.world_pressure)}</div>` : ''}
      ${gm ? `
        <div style="margin-top:8px;padding:8px 10px;border-radius:6px;background:var(--bg-soft);border:1px solid var(--border)">
          <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;margin-bottom:4px">
            ${gmChkHtml}<b>Применить обновление ГМ-изнанки</b>
          </label>
          ${isBlind ? `
            <details>
              <summary style="cursor:pointer;font-size:12px;color:var(--purple)">🔒 Скрытое обновление ГМ-изнанки (показать спойлер)</summary>
              ${_qGmDiffHtml(gm)}
            </details>` : _qGmDiffHtml(gm)}
        </div>` : ''}
    </div>`;
}

function _qGmDiffHtml(gm) {
  return `<div style="font-size:12px;margin-top:4px">
    ${gm.gm_truth ? `<div><b>Правда:</b> ${esc(gm.gm_truth)}</div>` : ''}
    ${gm.gm_next_move ? `<div><b>Следующий ход:</b> ${esc(gm.gm_next_move)}</div>` : ''}
    ${(gm.add_hidden_clues || []).length ? `<div><b>Новые скрытые улики:</b> ${gm.add_hidden_clues.map(c => `<div>• ${esc(c.text)}</div>`).join('')}</div>` : ''}
  </div>`;
}

function qNewReviewCard(nq, i, chkHtml) {
  return `
    <div class="item-card" style="border-color:var(--purple)">
      <div class="item-top">
        <div>
          ${chkHtml}
          <span class="badge purple">✨ Новый квест?</span>
          <b>${esc(nq.title)}</b>
          <span class="badge">${esc(QUEST_KIND_RU[nq.kind] || nq.kind || '')}</span>
        </div>
      </div>
      ${nq.premise ? `<div class="item-body" style="font-size:12.5px">${esc(nq.premise)}</div>` : ''}
      <div class="item-meta">Галочка снята по умолчанию — отметь, если это реально крупная многоходовая арка.</div>
    </div>`;
}

function renderLiveSceneQuestsCard(sc) {
  const qs = sc && sc.active_quests || [];
  if (!qs.length) return '';
  return `
    <div class="card" style="margin-top:14px">
      <div class="card-head">
        <h3>📜 Активные квесты (${qs.length})</h3>
        <button class="btn sm" onclick="go('quests')">Открыть Доску дела</button>
      </div>
      ${qs.map(q => {
        const clues = q.clues || [];
        return `
          <div class="item-card" style="margin-bottom:8px">
            <div class="item-top">
              <div>
                <span class="badge ${q.pinned ? 'warn' : 'accent'}">${esc(QUEST_KIND_RU[q.kind] || q.kind)}</span>
                <b style="margin-left:4px;cursor:pointer" onclick='go("quests",{questId:${jsAttr(q.id)}})'>${esc(q.title)}</b>
                ${q.blind_spoiler ? '<span class="badge purple">🔒</span>' : ''}
                ${q.deadline_date ? `<span class="badge warn">⏰ ${esc(q.deadline_date)}</span>` : ''}
              </div>
              <button class="btn sm ${q.pinned ? 'warn' : ''}" onclick='toggleLiveQuestPin(${jsAttr(q.id)},${!q.pinned})'>${q.pinned ? '📌 Закреплён' : '📍 Пин'}</button>
            </div>
            ${q.world_pressure ? `<div class="item-meta">${esc(q.world_pressure)}</div>` : ''}
            ${clues.length ? `<div class="btn-row" style="margin-top:6px">
              ${clues.map((c, idx) => `<button class="btn sm ${c.armed_now ? 'ok' : ''}" onclick='armQuestClueQuick(${jsAttr(q.id)},${jsAttr(c.id)},${!c.armed_now})'>${c.armed_now ? '✓ В сцене:' : '🎯 Подбросить:'} ${esc(q.blind_spoiler ? ('Улика #' + (idx + 1) + (c.hint ? ' · ' + c.hint : '')) : c.label)}</button>`).join('')}
            </div>` : ''}
          </div>`;
      }).join('')}
    </div>`;
}

async function toggleLiveQuestPin(questId, nextPinned) {
  try {
    await apiPost('/panel/api/quests/save', { quest: { id: questId, pinned: !!nextPinned, title: ((cache.liveScene?.active_quests || []).find(q => q.id === questId) || {}).title || questId } });
    toast(nextPinned ? 'Квест закреплён в промпте' : 'Закрепление снято');
    render();
  } catch (e) { toast(e.message, true); }
}

async function armQuestClueQuick(questId, clueId, armed) {
  try {
    await apiPost('/panel/api/quests/arm-clue', { quest_id: questId, clue_id: clueId, armed: !!armed });
    toast(armed ? '🎯 Улика подброшена в текущую сцену' : 'Вброс улики снят');
    render();
  } catch (e) { toast(e.message, true); }
}

async function renderQuestsView(app) {
  const data = await apiGet('/panel/api/quests');
  _questsData = data;
  const all = data.quests || [];
  const qLow = _questsSearch.trim().toLowerCase();
  const filtered = all.filter(q => {
    if (_questsStatusFilter === 'closed') {
      if (!['completed', 'failed', 'abandoned'].includes(q.status)) return false;
    } else if (_questsStatusFilter !== 'all' && q.status !== _questsStatusFilter) {
      return false;
    }
    if (_questsKindFilter !== 'all' && q.kind !== _questsKindFilter) return false;
    if (qLow && !(`${q.title} ${q.premise} ${(q.places || []).join(' ')} ${(q.keywords || []).join(' ')}`.toLowerCase().includes(qLow))) {
      return false;
    }
    return true;
  });

  if (_selectedQuestId && !all.some(q => q.id === _selectedQuestId)) _selectedQuestId = null;
  if (!_selectedQuestId && filtered.length) _selectedQuestId = filtered[0].id;
  const sel = all.find(q => q.id === _selectedQuestId) || null;

  app.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div>
          <h2>📜 Живые квесты (Доска дела)</h2>
          <div style="font-size:12.5px;color:var(--muted);margin-top:2px">
            Открытые многоходовые дела и расследования: канон фактов не забывается, а ГМ-изнанка строго скрыта от Писателя.
          </div>
        </div>
        <div class="btn-row">
          <button class="btn primary sm" onclick="openNewQuestModal()">+ Новый квест</button>
          <button class="btn purple sm" onclick="openGenerateQuestModal()">✨ Сгенерировать (LLM)</button>
          <button class="btn sm" onclick="openImportGraphQuestModal()">📥 Из графа</button>
          <button class="btn sm" onclick="openQuestPreviewModal()">🧪 Песочница</button>
        </div>
      </div>
      <div class="btn-row" style="margin-top:6px">
        ${[['active', 'Активные'], ['paused', 'На паузе'], ['closed', 'Завершённые'], ['all', 'Все']].map(([k, lbl]) =>
          `<button class="subtab ${_questsStatusFilter === k ? 'active' : ''}" onclick="_questsStatusFilter='${k}';render()">${lbl}</button>`
        ).join('')}
        <select style="width:160px" onchange="_questsKindFilter=this.value;render()">
          <option value="all" ${_questsKindFilter === 'all' ? 'selected' : ''}>Все типы</option>
          ${(data.kinds || []).map(k => `<option value="${esc(k.id)}" ${_questsKindFilter === k.id ? 'selected' : ''}>${esc(k.label)}</option>`).join('')}
        </select>
        <input type="text" style="width:220px" placeholder="Поиск по названию, месту…" value="${esc(_questsSearch)}" oninput="_questsSearch=this.value;render()">
      </div>
    </div>
    <div class="master-detail">
      <div class="list-pane">
        <div class="list-scroll">
          ${filtered.length ? filtered.map(q => {
            const st = QUEST_STATUS_RU[q.status] || [q.status, ''];
            const openLeads = (q.leads || []).filter(l => l.status === 'open').length;
            const hiddenN = (q.hidden_clues || []).filter(c => !c.discovered).length;
            return `<div class="char-row ${sel && sel.id === q.id ? 'active' : ''}" onclick='_selectedQuestId=${jsAttr(q.id)};render()'>
              <div style="min-width:0;flex:1">
                <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${q.pinned ? '📌 ' : ''}${q.blind_spoiler ? '🔒 ' : ''}${esc(q.title)}</div>
                <div style="font-size:11.5px;color:var(--muted)">
                  <span class="badge ${st[1]}" style="padding:1px 6px;font-size:10.5px">${esc(st[0])}</span>
                  ${esc(QUEST_KIND_RU[q.kind] || q.kind)} · ф:${(q.known_facts || []).length} · з:${openLeads} · у:${hiddenN}
                  ${q.deadline_date ? ` · ⏰${esc(q.deadline_date.slice(5))}` : ''}
                </div>
              </div>
            </div>`;
          }).join('') : '<div class="empty">Квестов нет</div>'}
        </div>
      </div>
      <div>${sel ? _renderQuestDetail(sel, data) : '<div class="card"><div class="empty">Выбери квест слева или создай новый</div></div>'}</div>
    </div>
  `;
}

function _renderQuestDetail(q, data) {
  const st = QUEST_STATUS_RU[q.status] || [q.status, ''];
  const revealed = !q.blind_spoiler || _revealedQuestSpoilers.has(q.id);
  const facts = q.known_facts || [];
  const leads = q.leads || [];
  const clues = q.hidden_clues || [];
  const clocks = data.clocks || [];
  const nodes = data.graph_nodes || [];
  const linkedClock = clocks.find(c => c.id === q.clock_id);
  const linkedNode = nodes.find(n => n.id === q.linked_node_id);

  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h3 style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            ${esc(q.title)}
            <span class="badge ${st[1]}">${esc(st[0])}</span>
            <span class="badge accent">${esc(QUEST_KIND_RU[q.kind] || q.kind)}</span>
            ${q.blind_spoiler ? '<span class="badge purple">🔒 Слепой спойлер</span>' : ''}
          </h3>
          <div class="item-meta">
            ${q.started_at ? `<span>Начало: ${esc(q.started_at)}</span>` : ''}
            ${q.deadline_date ? `<span>⏰ Дедлайн: <b>${esc(q.deadline_date)}</b></span>` : ''}
            ${linkedClock ? `<span>⏳ Часы: ${esc(linkedClock.title)} (${linkedClock.filled}/${linkedClock.segments})</span>` : ''}
            ${linkedNode ? `<span>🔗 Узел графа: ${esc(linkedNode.title)}</span>` : ''}
            ${q.archived_memory_id ? `<span class="badge ok">📦 В Памяти мира #${esc(q.archived_memory_id)}</span>` : ''}
          </div>
        </div>
        <div class="btn-row">
          <button class="btn sm ${q.pinned ? 'warn' : ''}" onclick='questTogglePin(${jsAttr(q.id)})'>${q.pinned ? '📌 Закреплён' : '📍 Закрепить'}</button>
          <button class="btn sm ${q.blind_spoiler ? 'purple' : ''}" onclick='questToggleBlind(${jsAttr(q.id)})'>${q.blind_spoiler ? '🔒 Тайна скрыта' : '🔓 Тайна видна'}</button>
          <button class="btn sm" onclick='openEditQuestMetaModal(${jsAttr(q.id)})'>✏️ Править</button>
          ${q.status === 'active' ? `<button class="btn sm purple" onclick='openAdvanceQuestModal(${jsAttr(q.id)})'>⚡ Ход мира</button>` : ''}
          ${['active', 'paused'].includes(q.status) ? `<button class="btn sm ok" onclick='openCloseQuestModal(${jsAttr(q.id)})'>✓ Закрыть</button>` : ''}
          <button class="btn sm bad" onclick='deleteQuestItem(${jsAttr(q.id)},${jsAttr(q.title)})'>🗑️</button>
        </div>
      </div>

      ${q.premise ? `<div class="item-card"><div style="font-size:12px;color:var(--muted);font-weight:600;margin-bottom:4px">Завязка</div><div class="item-body">${esc(q.premise)}</div></div>` : ''}
      ${q.world_pressure ? `<div class="item-card" style="border-color:var(--warn)"><div style="font-size:12px;color:var(--warn);font-weight:600;margin-bottom:4px">⏳ Давление мира</div><div class="item-body">${esc(q.world_pressure)}</div></div>` : ''}
      <div class="item-meta" style="margin-bottom:12px">
        <span><b>Посвящённые (party):</b> ${esc(charNamesList(q.party_actors || []))}</span>
        ${(q.related_actors || []).length ? `<span><b>Связанные:</b> ${esc(charNamesList(q.related_actors))}</span>` : ''}
        ${(q.places || []).length ? `<span><b>Места:</b> ${esc(q.places.join(', '))}</span>` : ''}
        ${(q.keywords || []).length ? `<span><b>Ключевые слова:</b> ${esc(q.keywords.join(', '))}</span>` : ''}
      </div>

      <div class="card-head" style="margin-top:10px">
        <h3>📋 Установленные факты / Канон (${facts.length})</h3>
        <div class="btn-row">
          ${facts.length >= 2 ? `<button class="btn sm ${facts.length >= 10 ? 'warn' : ''}" onclick='openCompressQuestFactsModal(${jsAttr(q.id)})'>🗜️ Сжать доску</button>` : ''}
          <button class="btn sm primary" onclick='openAddQuestFactModal(${jsAttr(q.id)})'>+ Факт</button>
        </div>
      </div>
      ${facts.length ? facts.map(f => {
        const unseenByPc = Array.isArray(f.known_by) && f.known_by.length > 0 && !f.known_by.includes(PROTAGONIST_ID);
        if (unseenByPc && !revealed) {
          return `
        <div class="item-card" style="padding:9px 12px;border-color:var(--purple)">
          <div style="font-size:13px;color:var(--purple)">🔒 Находка союзников за кадром (знают: ${esc(charNamesList(f.known_by))}; ${esc(PROTAGONIST_NAME)} ещё не знает)</div>
          <div class="item-meta"><span>${f.date ? esc(f.date) + ' · ' : ''}Скрыто режимом слепого детектива</span></div>
        </div>`;
        }
        return `
        <div class="item-card" style="padding:9px 12px${unseenByPc ? ';border-color:var(--warn)' : ''}">
          <div class="item-top">
            <div style="font-size:13px">
              ${f.pinned ? '📌 ' : ''}
              ${f.date ? `<span class="badge">${esc(f.date)}</span> ` : ''}
              ${unseenByPc ? `<span class="badge warn">👁️ ${esc(PROTAGONIST_NAME)} ещё не знает</span> ` : ''}
              ${esc(f.text)}
            </div>
            <div class="btn-row">
              <button class="btn sm" title="Править факт" onclick='openAddQuestFactModal(${jsAttr(q.id)},${jsAttr(f.id)})'>✏️</button>
              <button class="btn sm bad" title="Удалить факт" onclick='removeQuestSubItem(${jsAttr(q.id)},"known_facts",${jsAttr(f.id)})'>✕</button>
            </div>
          </div>
          <div class="item-meta">
            <span>Знают: ${esc((f.known_by || []).length ? charNamesList(f.known_by) : ('все посвящённые (' + charNamesList(q.party_actors || []) + ')'))}</span>
            <span>Источник: ${esc(f.source || 'manual')}</span>
          </div>
        </div>`;
      }).join('') : '<div class="empty" style="padding:12px">Фактов пока нет</div>'}

      <div class="card-head" style="margin-top:14px">
        <h3>🧭 Зацепки (${leads.filter(l => l.status === 'open').length} откр. / ${leads.length})</h3>
        <button class="btn sm primary" onclick='openAddQuestLeadModal(${jsAttr(q.id)})'>+ Зацепка</button>
      </div>
      ${leads.length ? leads.map(ld => `
        <div class="item-card" style="padding:9px 12px;opacity:${ld.status === 'open' ? '1' : '0.62'}">
          <div class="item-top">
            <div style="font-size:13px">
              <span class="badge ${ld.status === 'open' ? 'ok' : (ld.status === 'dead_end' ? 'bad' : '')}">${ld.status === 'open' ? 'Открыта' : (ld.status === 'dead_end' ? 'Тупик' : 'Закрыта')}</span>
              ${esc(ld.text)}
            </div>
            <div class="btn-row">
              <button class="btn sm" onclick='toggleQuestLeadStatus(${jsAttr(q.id)},${jsAttr(ld.id)})'>${ld.status === 'open' ? '✓ Закрыть' : '↺ Открыть'}</button>
              <button class="btn sm" title="Править зацепку" onclick='openAddQuestLeadModal(${jsAttr(q.id)},${jsAttr(ld.id)})'>✏️</button>
              <button class="btn sm bad" title="Удалить зацепку" onclick='removeQuestSubItem(${jsAttr(q.id)},"leads",${jsAttr(ld.id)})'>✕</button>
            </div>
          </div>
          ${((ld.target_actors || []).length || (ld.target_places || []).length) ? `<div class="item-meta">${(ld.target_actors || []).length ? `<span>К кому: ${esc(charNamesList(ld.target_actors))}</span>` : ''}${(ld.target_places || []).length ? `<span>Куда: ${esc(ld.target_places.join(', '))}</span>` : ''}</div>` : ''}
        </div>`).join('') : '<div class="empty" style="padding:12px">Зацепок пока нет</div>'}

      <div class="card-head" style="margin-top:16px">
        <h3>🔒 ГМ-изнанка и скрытые улики (${clues.filter(c => !c.discovered).length} скрыто)</h3>
        <div class="btn-row">
          ${!q.gm_truth ? `<button class="btn sm purple" onclick='generateQuestTruthNow(${jsAttr(q.id)})'>🎲 Сгенерировать тайну вслепую</button>` : ''}
          ${q.blind_spoiler ? `<button class="btn sm" onclick='toggleRevealQuestSpoiler(${jsAttr(q.id)})'>${revealed ? '🙈 Спрятать спойлер' : '👁 Показать спойлер'}</button>` : ''}
          <button class="btn sm" onclick='openAddQuestClueModal(${jsAttr(q.id)})'>+ Улика</button>
        </div>
      </div>
      ${revealed ? `
        ${q.gm_truth ? `<div class="item-card" style="border-color:var(--purple)"><div class="item-top" style="margin-bottom:4px"><div style="font-size:12px;color:var(--purple);font-weight:600">Закулисная правда (НЕ уходит Писателю)</div><button class="btn sm" title="Править ГМ-изнанку" onclick='openEditQuestMetaModal(${jsAttr(q.id)})'>✏️</button></div><div class="item-body">${esc(q.gm_truth)}</div></div>` : ''}
        ${q.gm_next_move ? `<div class="item-card"><div class="item-top" style="margin-bottom:4px"><div style="font-size:12px;color:var(--muted);font-weight:600">Следующий шаг оппонентов</div><button class="btn sm" title="Править ГМ-изнанку" onclick='openEditQuestMetaModal(${jsAttr(q.id)})'>✏️</button></div><div class="item-body">${esc(q.gm_next_move)}</div></div>` : ''}
        ${clues.map(c => `
          <div class="item-card" style="padding:9px 12px;opacity:${c.discovered ? '0.6' : '1'}">
            <div class="item-top">
              <div style="font-size:13px">
                <span class="badge ${c.discovered ? 'ok' : (c.armed_now ? 'warn' : 'purple')}">${c.discovered ? 'Найдена' : (c.armed_now ? '🎯 В сцене' : 'Скрыта')}</span>
                ${esc(c.text)}
              </div>
              <div class="btn-row">
                ${!c.discovered ? `<button class="btn sm ${c.armed_now ? 'warn' : 'ok'}" onclick='armQuestClueQuick(${jsAttr(q.id)},${jsAttr(c.id)},${!c.armed_now})'>${c.armed_now ? 'Снять вброс' : '🎯 В сцену'}</button>` : ''}
                <button class="btn sm" title="Править улику" onclick='openAddQuestClueModal(${jsAttr(q.id)},${jsAttr(c.id)})'>✏️</button>
                <button class="btn sm bad" title="Удалить улику" onclick='removeQuestSubItem(${jsAttr(q.id)},"hidden_clues",${jsAttr(c.id)})'>✕</button>
              </div>
            </div>
            <div class="item-meta">
              ${(c.trigger_places || []).length ? `<span>Место: ${esc(c.trigger_places.join(', '))}</span>` : ''}
              ${(c.trigger_actors || []).length ? `<span>NPC: ${esc(charNamesList(c.trigger_actors))}</span>` : ''}
              ${(c.trigger_keywords || []).length ? `<span>Слова: ${esc(c.trigger_keywords.join(', '))}</span>` : ''}
              ${c.condition ? `<span>Условие: ${esc(c.condition)}</span>` : ''}
            </div>
          </div>`).join('')}
      ` : `
        <div class="item-card" style="border-color:var(--purple);text-align:center;padding:16px">
          <div style="font-size:13px;color:var(--muted);margin-bottom:8px">🔒 Режим слепого детектива включён. Правда, следующий ход и ${clues.filter(c => !c.discovered).length} скрытых улик спрятаны.</div>
          <div class="btn-row" style="justify-content:center">
            ${clues.filter(c => !c.discovered).map((c, idx) => `<button class="btn sm ${c.armed_now ? 'warn' : ''}" onclick='armQuestClueQuick(${jsAttr(q.id)},${jsAttr(c.id)},${!c.armed_now})'>${c.armed_now ? '✓ В сцене:' : '🎯 Вбросить:'} Улика #${idx + 1}</button>`).join('')}
          </div>
        </div>`}
    </div>
  `;
}

function _getQuestById(qid) {
  return ((_questsData && _questsData.quests) || []).find(q => q.id === qid) || null;
}

async function _saveQuestPatch(questObj, msg) {
  const r = await apiPost('/panel/api/quests/save', { quest: questObj, expected_commit: _questsData?.commit_id });
  toast(msg || 'Сохранено');
  _selectedQuestId = r.quest.id;
  await render();
}

async function questTogglePin(qid) {
  const q = _getQuestById(qid);
  if (!q) return;
  try { await _saveQuestPatch({ ...q, pinned: !q.pinned }, q.pinned ? 'Закрепление снято' : '📌 Квест закреплён'); }
  catch (e) { toast(e.message, true); }
}
async function questToggleBlind(qid) {
  const q = _getQuestById(qid);
  if (!q) return;
  try { await _saveQuestPatch({ ...q, blind_spoiler: !q.blind_spoiler }, q.blind_spoiler ? 'Спойлеры открыты' : '🔒 Включён слепой режим'); }
  catch (e) { toast(e.message, true); }
}
function toggleRevealQuestSpoiler(qid) {
  if (_revealedQuestSpoilers.has(qid)) _revealedQuestSpoilers.delete(qid);
  else _revealedQuestSpoilers.add(qid);
  render();
}
async function deleteQuestItem(qid, title) {
  if (!confirm(`Удалить квест «${title}»?`)) return;
  try {
    await apiPost('/panel/api/quests/delete', { id: qid, expected_commit: _questsData?.commit_id });
    if (_selectedQuestId === qid) _selectedQuestId = null;
    toast('Квест удалён'); render();
  } catch (e) { toast(e.message, true); }
}
async function removeQuestSubItem(qid, listKey, itemId) {
  const q = _getQuestById(qid);
  if (!q) return;
  const copy = { ...q, [listKey]: (q[listKey] || []).filter(x => x.id !== itemId) };
  try { await _saveQuestPatch(copy, 'Удалено'); } catch (e) { toast(e.message, true); }
}
async function toggleQuestLeadStatus(qid, leadId) {
  const q = _getQuestById(qid);
  if (!q) return;
  const leads = (q.leads || []).map(l => l.id === leadId ? { ...l, status: l.status === 'open' ? 'closed' : 'open' } : l);
  try { await _saveQuestPatch({ ...q, leads }, 'Статус зацепки обновлён'); } catch (e) { toast(e.message, true); }
}

function openNewQuestModal() {
  openEditQuestMetaModal('');
}
function openEditQuestMetaModal(qid) {
  const q = qid ? (_getQuestById(qid) || {}) : { kind: 'investigation', status: 'active', party_actors: [PROTAGONIST_ID], related_actors: [], places: [], keywords: [] };
  const clocks = (_questsData && _questsData.clocks) || [];
  const nodes = (_questsData && _questsData.graph_nodes) || [];
  openModal(`
    <div class="card-head"><h3>${qid ? 'Править квест' : 'Новый живой квест'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название</span><input type="text" id="qTitle" value="${esc(q.title || '')}" placeholder="Например: Пропавший обоз у моста Мердина"></label>
    <div class="two-col">
      <label class="fld"><span>Тип</span><select id="qKind">${Object.entries(QUEST_KIND_RU).map(([k, v]) => `<option value="${k}" ${q.kind === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label class="fld"><span>Статус</span><select id="qStatus">${Object.entries(QUEST_STATUS_RU).map(([k, v]) => `<option value="${k}" ${q.status === k ? 'selected' : ''}>${v[0]}</option>`).join('')}</select></label>
    </div>
    <label class="fld"><span>Завязка (публичная)</span><textarea id="qPremise">${esc(q.premise || '')}</textarea></label>
    <label class="fld"><span>Давление мира</span><textarea id="qPressure" style="min-height:58px">${esc(q.world_pressure || '')}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Места (через запятую)</span><input type="text" id="qPlaces" value="${esc((q.places || []).join(', '))}"></label>
      <label class="fld"><span>Ключевые слова (через запятую)</span><input type="text" id="qKeywords" value="${esc((q.keywords || []).join(', '))}"></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Дедлайн (YYYY-MM-DD)</span><input type="text" id="qDeadline" value="${esc(q.deadline_date || '')}" placeholder="1180-06-08"></label>
      <label class="fld"><span>Часы мира</span><select id="qClock"><option value="">— без привязки —</option>${clocks.map(c => `<option value="${esc(c.id)}" ${q.clock_id === c.id ? 'selected' : ''}>${esc(c.title)}</option>`).join('')}</select></label>
    </div>
    <label class="fld"><span>Узел кульминации (story_graph)</span><select id="qLinkedNode"><option value="">— без привязки —</option>${nodes.map(n => `<option value="${esc(n.id)}" ${q.linked_node_id === n.id ? 'selected' : ''}>${esc(n.title)} (${esc(n.id)})</option>`).join('')}</select></label>
    <label class="fld"><span>Круг посвящённых (party_actors — знают все факты по умолчанию)</span>${charPickerHtml('qParty', { multi: true, includeProtagonist: true, selected: q.party_actors || [] })}</label>
    <label class="fld"><span>Связанные фигуры (related_actors)</span>${charPickerHtml('qRel', { multi: true, selected: q.related_actors || [] })}</label>
    ${!q.blind_spoiler ? `
      <label class="fld"><span>Закулисная правда (gm_truth — НЕ уходит Писателю)</span><textarea id="qTruth">${esc(q.gm_truth || '')}</textarea></label>
      <label class="fld"><span>Следующий ход оппонентов (gm_next_move)</span><textarea id="qNext" style="min-height:58px">${esc(q.gm_next_move || '')}</textarea></label>
    ` : ''}
    <div class="btn-row">
      <button class="btn primary" onclick='submitQuestMeta(${jsAttr(qid || '')})'>💾 Сохранить</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `, true);
  mountCharPicker('qParty');
  mountCharPicker('qRel');
}
async function submitQuestMeta(qid) {
  const prev = qid ? (_getQuestById(qid) || {}) : {};
  const payload = {
    ...prev,
    title: document.getElementById('qTitle').value.trim(),
    kind: document.getElementById('qKind').value,
    status: document.getElementById('qStatus').value,
    premise: document.getElementById('qPremise').value.trim(),
    world_pressure: document.getElementById('qPressure').value.trim(),
    places: document.getElementById('qPlaces').value.split(',').map(s => s.trim()).filter(Boolean),
    keywords: document.getElementById('qKeywords').value.split(',').map(s => s.trim()).filter(Boolean),
    deadline_date: document.getElementById('qDeadline').value.trim(),
    clock_id: document.getElementById('qClock').value,
    linked_node_id: document.getElementById('qLinkedNode').value,
    party_actors: cpVal('qParty'),
    related_actors: cpVal('qRel'),
  };
  const trEl = document.getElementById('qTruth');
  const nxEl = document.getElementById('qNext');
  if (trEl) payload.gm_truth = trEl.value.trim();
  if (nxEl) payload.gm_next_move = nxEl.value.trim();
  try {
    await _saveQuestPatch(payload, qid ? 'Квест обновлён' : 'Квест создан');
    closeModal();
  } catch (e) { toast(e.message, true); }
}

function openAddQuestFactModal(qid, factId = '') {
  const q = _getQuestById(qid);
  const existing = factId && q ? (q.known_facts || []).find(f => f.id === factId) : null;
  const f = existing || { text: '', date: (_questsData && _questsData.current_day) || '', known_by: [], pinned: false };
  openModal(`
    <div class="card-head"><h3>${existing ? 'Править установленный факт' : 'Добавить установленный факт'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Текст факта (канон)</span><textarea id="qfText">${esc(f.text || '')}</textarea></label>
    <label class="fld"><span>Дата (YYYY-MM-DD)</span><input type="text" id="qfDate" value="${esc(f.date || '')}"></label>
    <label class="fld"><span>Кто знает (пусто = все посвящённые квеста)</span>${charPickerHtml('qfKnown', { multi: true, includeProtagonist: true, selected: f.known_by || [] })}</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qfPin" ${f.pinned ? 'checked' : ''} style="width:auto"> Закрепить (не сжимать и всегда подавать)</label>
    <div class="btn-row"><button class="btn primary" onclick='submitAddQuestFact(${jsAttr(qid)},${jsAttr(existing ? existing.id : '')})'>${existing ? '💾 Сохранить' : '💾 Добавить'}</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('qfKnown');
}
async function submitAddQuestFact(qid, factId = '') {
  const q = _getQuestById(qid);
  const text = document.getElementById('qfText').value.trim();
  if (!q || !text) { toast('Введи текст факта', true); return; }
  const patch = {
    text,
    date: document.getElementById('qfDate').value.trim(),
    known_by: cpVal('qfKnown'),
    pinned: document.getElementById('qfPin').checked,
  };
  const facts = factId
    ? (q.known_facts || []).map(f => f.id === factId ? { ...f, ...patch } : f)
    : [...(q.known_facts || []), { ...patch, source: 'manual' }];
  try { await _saveQuestPatch({ ...q, known_facts: facts }, factId ? 'Факт обновлён' : 'Факт добавлен'); closeModal(); }
  catch (e) { toast(e.message, true); }
}

function openAddQuestLeadModal(qid, leadId = '') {
  const q = _getQuestById(qid);
  const existing = leadId && q ? (q.leads || []).find(l => l.id === leadId) : null;
  const ld = existing || { text: '', status: 'open', date: (_questsData && _questsData.current_day) || '', target_actors: [], target_places: [] };
  openModal(`
    <div class="card-head"><h3>${existing ? 'Править зацепку' : 'Добавить зацепку'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Текст зацепки</span><textarea id="qlText">${esc(ld.text || '')}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Статус</span><select id="qlStatus">
        <option value="open" ${ld.status === 'open' ? 'selected' : ''}>Открыта</option>
        <option value="closed" ${ld.status === 'closed' ? 'selected' : ''}>Закрыта</option>
        <option value="dead_end" ${ld.status === 'dead_end' ? 'selected' : ''}>Тупик</option>
      </select></label>
      <label class="fld"><span>Дата (YYYY-MM-DD)</span><input type="text" id="qlDate" value="${esc(ld.date || '')}"></label>
    </div>
    <label class="fld"><span>Куда сходить (через запятую)</span><input type="text" id="qlPlaces" value="${esc((ld.target_places || []).join(', '))}"></label>
    <label class="fld"><span>К кому обратиться</span>${charPickerHtml('qlActors', { multi: true, selected: ld.target_actors || [] })}</label>
    <div class="btn-row"><button class="btn primary" onclick='submitAddQuestLead(${jsAttr(qid)},${jsAttr(existing ? existing.id : '')})'>${existing ? '💾 Сохранить' : '💾 Добавить'}</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('qlActors');
}
async function submitAddQuestLead(qid, leadId = '') {
  const q = _getQuestById(qid);
  const text = document.getElementById('qlText').value.trim();
  if (!q || !text) { toast('Введи текст зацепки', true); return; }
  const patch = {
    text,
    status: document.getElementById('qlStatus').value,
    date: document.getElementById('qlDate').value.trim(),
    target_actors: cpVal('qlActors'),
    target_places: document.getElementById('qlPlaces').value.split(',').map(s => s.trim()).filter(Boolean),
  };
  const leads = leadId
    ? (q.leads || []).map(l => l.id === leadId ? { ...l, ...patch } : l)
    : [...(q.leads || []), patch];
  try { await _saveQuestPatch({ ...q, leads }, leadId ? 'Зацепка обновлена' : 'Зацепка добавлена'); closeModal(); }
  catch (e) { toast(e.message, true); }
}

function openAddQuestClueModal(qid, clueId = '') {
  const q = _getQuestById(qid);
  const existing = clueId && q ? (q.hidden_clues || []).find(c => c.id === clueId) : null;
  const c = existing || { text: '', condition: '', trigger_places: [], trigger_keywords: [], trigger_actors: [], discovered: false };
  openModal(`
    <div class="card-head"><h3>${existing ? 'Править скрытую улику' : 'Добавить скрытую улику'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Текст улики</span><textarea id="qcText">${esc(c.text || '')}</textarea></label>
    <label class="fld"><span>Условие обнаружения</span><input type="text" id="qcCond" value="${esc(c.condition || '')}" placeholder="Если игрок осмотрит накладную или спросит…"></label>
    <div class="two-col">
      <label class="fld"><span>Триггер: места (через запятую)</span><input type="text" id="qcPlaces" value="${esc((c.trigger_places || []).join(', '))}"></label>
      <label class="fld"><span>Триггер: ключевые слова (через запятую)</span><input type="text" id="qcKws" value="${esc((c.trigger_keywords || []).join(', '))}"></label>
    </div>
    <label class="fld"><span>Триггер: NPC в сцене (если заданы и место, и NPC — строгий AND)</span>${charPickerHtml('qcActors', { multi: true, selected: c.trigger_actors || [] })}</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qcDisc" ${c.discovered ? 'checked' : ''} style="width:auto"> Уже найдена (discovered)</label>
    <div class="btn-row"><button class="btn primary" onclick='submitAddQuestClue(${jsAttr(qid)},${jsAttr(existing ? existing.id : '')})'>${existing ? '💾 Сохранить' : '💾 Добавить'}</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('qcActors');
}
async function submitAddQuestClue(qid, clueId = '') {
  const q = _getQuestById(qid);
  const text = document.getElementById('qcText').value.trim();
  if (!q || !text) { toast('Введи текст улики', true); return; }
  const discovered = document.getElementById('qcDisc').checked;
  const patch = {
    text,
    condition: document.getElementById('qcCond').value.trim(),
    trigger_places: document.getElementById('qcPlaces').value.split(',').map(s => s.trim()).filter(Boolean),
    trigger_keywords: document.getElementById('qcKws').value.split(',').map(s => s.trim()).filter(Boolean),
    trigger_actors: cpVal('qcActors'),
    discovered,
  };
  const clues = clueId
    ? (q.hidden_clues || []).map(c => c.id === clueId ? { ...c, ...patch, armed_now: discovered ? false : c.armed_now } : c)
    : [...(q.hidden_clues || []), patch];
  try { await _saveQuestPatch({ ...q, hidden_clues: clues }, clueId ? 'Улика обновлена' : 'Улика добавлена'); closeModal(); }
  catch (e) { toast(e.message, true); }
}

function openGenerateQuestModal() {
  openModal(`
    <div class="card-head"><h3>✨ Сгенерировать доску квеста (LLM)</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Идея / завязка</span><textarea id="qgIdea" placeholder="Опиши коротко, что должно происходить…"></textarea></label>
    <div class="two-col">
      <label class="fld"><span>Тип</span><select id="qgKind">${Object.entries(QUEST_KIND_RU).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
      <label class="fld"><span>Места (опционально)</span><input type="text" id="qgPlaces"></label>
    </div>
    <label class="fld"><span>Кто в деле (опционально)</span>${charPickerHtml('qgParty', { multi: true, includeProtagonist: true, selected: [PROTAGONIST_ID] })}</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qgBlind" style="width:auto"> 🔒 Сразу скрыть ГМ-изнанку (режим слепого детектива)</label>
    <div class="btn-row"><button class="btn primary" id="btnQgRun" onclick="submitGenerateQuest()">✨ Сгенерировать и сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `, true);
  mountCharPicker('qgParty');
}
async function submitGenerateQuest() {
  const btn = document.getElementById('btnQgRun');
  if (btn) { btn.disabled = true; btn.textContent = 'Генерирую…'; }
  try {
    const r = await apiPost('/panel/api/quests/generate', {
      idea: document.getElementById('qgIdea').value.trim(),
      kind: document.getElementById('qgKind').value,
      places: document.getElementById('qgPlaces').value.split(',').map(s => s.trim()).filter(Boolean),
      party_actors: cpVal('qgParty'),
      blind_spoiler: document.getElementById('qgBlind').checked,
      save_immediately: true,
    });
    _selectedQuestId = r.quest.id;
    closeModal(); toast('Доска квеста создана!'); render();
  } catch (e) { toast(e.message, true); if (btn) { btn.disabled = false; btn.textContent = '✨ Сгенерировать и сохранить'; } }
}

async function generateQuestTruthNow(qid) {
  try {
    const r = await apiPost('/panel/api/quests/generate-truth', { quest_id: qid, blind_spoiler: true });
    toast(`🔒 Тайна сгенерирована (${r.added_clues_count} скрытых улик спрятаны под спойлер)`);
    render();
  } catch (e) { toast(e.message, true); }
}

function openAdvanceQuestModal(qid) {
  openModal(`
    <div class="card-head"><h3>⚡ Ход сторон за кадром (LLM)</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Пожелание/контекст (опционально)</span><textarea id="qaNote" style="min-height:60px" placeholder="Например: прошло 2 дня, пока Айден был на восточной заставе"></textarea></label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:6px"><input type="checkbox" id="qaAllies" checked style="width:auto"> 🤝 Учитывать приказы и работу союзников за кадром</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:10px"><input type="checkbox" id="qaLetter" checked style="width:auto"> ✉️ Разрешить донесение / ворона в Письма (если есть срочное)</label>
    <div id="qaPreview"></div>
    <div class="btn-row"><button class="btn primary" id="btnQaRun" onclick='runAdvanceQuest(${jsAttr(qid)})'>Сгенерировать черновик шага</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `, true);
}
async function runAdvanceQuest(qid) {
  const btn = document.getElementById('btnQaRun');
  if (btn) { btn.disabled = true; btn.textContent = 'Думаю…'; }
  try {
    const r = await apiPost('/panel/api/quests/advance', {
      quest_id: qid,
      note: document.getElementById('qaNote').value.trim(),
      include_allies: !!document.getElementById('qaAllies')?.checked,
      allow_letter: !!document.getElementById('qaLetter')?.checked,
    });
    const prop = r.proposal;
    const isBlind = !!r.blind_spoiler;
    const q = _getQuestById(qid);
    const leadMap = {};
    ((q && q.leads) || []).forEach(ld => { leadMap[ld.id] = ld.text; });
    const findings = prop.ally_findings || [];
    const closed = prop.close_leads || [];
    const newLeads = prop.add_leads || [];
    const newClues = prop.add_hidden_clues || [];
    const lt = prop.letter || null;
    document.getElementById('qaPreview').innerHTML = `
      <div class="item-card" style="margin:10px 0;border-color:var(--accent)">
        ${isBlind ? `
          <div class="muted">🔒 В слепом режиме детали шага скрыты под спойлером.</div>
          <div class="item-meta" style="margin-top:6px">
            ${findings.length ? `<span>Находок союзников: <b>${findings.length}</b></span>` : ''}
            ${closed.length ? `<span>Закрыто зацепок: <b>${closed.length}</b></span>` : ''}
            ${newLeads.length ? `<span>Новых зацепок: <b>${newLeads.length}</b></span>` : ''}
            ${newClues.length ? `<span>Новых скрытых улик: <b>${newClues.length}</b></span>` : ''}
          </div>
          ${lt ? `<div style="margin-top:6px;color:var(--accent)">✉️ Пришло непрочитанное донесение от <b>${esc(lt.sender)}</b> (${lt.delivery === 'road' ? 'вдогонку' : 'ждёт в ставке'}) — ляжет в «Письма».</div>` : ''}
        ` : `
          ${prop.summary ? `<div><b>Сводка:</b> ${esc(prop.summary)}</div>` : ''}
          ${prop.world_pressure ? `<div style="margin-top:4px"><b>Давление мира:</b> ${esc(prop.world_pressure)}</div>` : ''}
          ${prop.gm_next_move ? `<div style="margin-top:4px"><b>Новый ход оппонентов:</b> ${esc(prop.gm_next_move)}</div>` : ''}
          ${findings.length ? `<div style="margin-top:6px"><b>Находки союзников (${findings.length}):</b><ul style="margin:4px 0 0 18px;padding:0">${findings.map(f => `<li>${esc(f.text)} <span class="muted">(знают: ${esc(charNamesList(f.known_by || []))})</span></li>`).join('')}</ul></div>` : ''}
          ${closed.length ? `<div style="margin-top:6px"><b>Закрыть зацепки (${closed.length}):</b> ${closed.map(c => `${esc(leadMap[c.lead_id] || c.lead_id)} [${c.status === 'dead_end' ? 'тупик' : 'закрыта'}]`).join('; ')}</div>` : ''}
          ${newLeads.length ? `<div style="margin-top:4px"><b>Новые зацепки:</b> ${newLeads.map(l => esc(l.text)).join('; ')}</div>` : ''}
          ${newClues.length ? `<div style="margin-top:4px"><b>Новые скрытые улики:</b> ${newClues.length}</div>` : ''}
          ${lt ? `<div class="item-card" style="margin-top:8px;padding:8px 10px;border-color:var(--accent)">
            <label style="display:flex;align-items:center;gap:6px;margin-bottom:4px;font-weight:600"><input type="checkbox" id="qaApplyLetter" checked style="width:auto"> ✉️ Положить донесение в «Письма» от ${esc(lt.sender)} (${lt.delivery === 'road' ? 'вдогонку' : 'ждёт в ставке'})</label>
            <div style="font-size:12.5px">${esc(lt.gist)}</div>
          </div>` : ''}
        `}
        <div class="btn-row" style="margin-top:10px"><button class="btn ok" onclick='applyAdvanceQuest(${jsAttr(qid)},${jsAttr(prop)})'>✓ Применить к квесту</button></div>
      </div>`;
  } catch (e) { toast(e.message, true); }
  finally { if (btn) { btn.disabled = false; btn.textContent = 'Перегенерировать'; } }
}
async function applyAdvanceQuest(qid, prop) {
  try {
    const ltChk = document.getElementById('qaApplyLetter');
    const applyLetter = ltChk ? !!ltChk.checked : true;
    const r = await apiPost('/panel/api/quests/advance', { quest_id: qid, apply: true, proposal: prop, apply_letter: applyLetter });
    closeModal();
    toast(r.letter_id ? 'Ход сторон применён! Новое непрочитанное донесение в «Письмах».' : 'Ход сторон применён к квесту');
    render();
  } catch (e) { toast(e.message, true); }
}

async function openCompressQuestFactsModal(qid) {
  openModal(`<div class="card-head"><h3>🗜️ Сжатие доски фактов</h3><button class="btn sm" onclick="closeModal()">✕</button></div><div id="qcBody">Модель сжимает факты с сохранением границ знаний…</div>`, true);
  try {
    const r = await apiPost('/panel/api/quests/compress-facts', { quest_id: qid });
    const after = r.after_facts || [];
    document.getElementById('qcBody').innerHTML = `
      <div class="item-meta">Было фактов: ${(r.before_facts || []).length} → станет: ${after.length}</div>
      ${r.summary ? `<div class="item-card">${esc(r.summary)}</div>` : ''}
      ${after.map(f => `<div class="item-card" style="padding:8px 10px">${f.date ? `<span class="badge">${esc(f.date)}</span> ` : ''}${esc(f.text)}<div class="item-meta">Знают: ${esc((f.known_by || []).length ? charNamesList(f.known_by) : 'по умолчанию')}</div></div>`).join('')}
      <div class="btn-row" style="margin-top:10px"><button class="btn primary" onclick='applyCompressQuestFacts(${jsAttr(qid)},${jsAttr(after)})'>✓ Применить сжатие</button><button class="btn" onclick="closeModal()">Отмена</button></div>`;
  } catch (e) { document.getElementById('qcBody').textContent = e.message; }
}
async function applyCompressQuestFacts(qid, afterFacts) {
  try {
    await apiPost('/panel/api/quests/compress-facts', { quest_id: qid, apply: true, after_facts: afterFacts });
    closeModal(); toast('Доска фактов сжата'); render();
  } catch (e) { toast(e.message, true); }
}

function openCloseQuestModal(qid) {
  const q = _getQuestById(qid);
  if (!q) return;
  openModal(`
    <div class="card-head"><h3>Закрыть квест «${esc(q.title)}»</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Итоговый статус</span><select id="qclStatus"><option value="completed">Завершён</option><option value="failed">Провален</option><option value="abandoned">Прерван</option></select></label>
    <label class="fld"><span>Итог (resolution)</span><textarea id="qclRes" placeholder="Чем всё кончилось?">${esc(q.resolution || '')}</textarea></label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qclMem" checked style="width:auto"> 📦 Сохранить итог в Память мира (арка с known_by = посвящённые)</label>
    <div class="btn-row"><button class="btn ok" onclick='submitCloseQuest(${jsAttr(qid)})'>✓ Закрыть квест</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function submitCloseQuest(qid) {
  try {
    const r = await apiPost('/panel/api/quests/close', {
      quest_id: qid,
      status: document.getElementById('qclStatus').value,
      resolution: document.getElementById('qclRes').value.trim(),
      save_to_memory: document.getElementById('qclMem').checked,
    });
    closeModal();
    toast(r.memory_event_id ? `Квест закрыт и записан в Память мира (#${r.memory_event_id})` : 'Квест закрыт');
    render();
  } catch (e) { toast(e.message, true); }
}

function openImportGraphQuestModal() {
  const lines = (_questsData && _questsData.graph_lines) || [];
  const nodes = (_questsData && _questsData.graph_nodes) || [];
  openModal(`
    <div class="card-head"><h3>📥 Конвертировать из «Сюжета и Графа»</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Линейка графа</span><select id="qiLine"><option value="">— не выбрана —</option>${lines.map(l => `<option value="${esc(l.id)}">${esc(l.title)}</option>`).join('')}</select></label>
    <label class="fld"><span>Или отдельный узел графа</span><select id="qiNode"><option value="">— не выбран —</option>${nodes.map(n => `<option value="${esc(n.id)}">${esc(n.title)} (${esc(n.id)})</option>`).join('')}</select></label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:6px"><input type="checkbox" id="qiLlm" style="width:auto"> ✨ Разложить через LLM</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qiPause" style="width:auto"> Поставить исходник в графе на паузу</label>
    <div class="btn-row"><button class="btn primary" onclick="submitImportGraphQuest()">📥 Конвертировать</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
function openQuestFromGraphModal(kind, id, title) {
  openModal(`
    <div class="card-head"><h3>📜 В живой квест: ${esc(title || id)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <p class="item-meta">Исходная ${kind === 'line' ? 'линейка' : 'карточка узла'} в графе не удалится — создастся отдельный черновик квеста.</p>
    <label style="display:flex;align-items:center;gap:6px;margin:8px 0"><input type="checkbox" id="qfgLlm" style="width:auto"> ✨ Разложить через LLM</label>
    <label style="display:flex;align-items:center;gap:6px;margin-bottom:12px"><input type="checkbox" id="qfgPause" style="width:auto"> Поставить исходник в графе на паузу</label>
    <div class="btn-row"><button class="btn primary" onclick='submitDirectFromGraph(${jsAttr(kind)},${jsAttr(id)})'>📜 Создать квест</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function submitDirectFromGraph(kind, id) {
  try {
    const r = await apiPost('/panel/api/quests/from-graph', {
      line_id: kind === 'line' ? id : '',
      node_id: kind === 'node' ? id : '',
      use_llm: !!document.getElementById('qfgLlm')?.checked,
      pause_source: !!document.getElementById('qfgPause')?.checked,
    });
    _selectedQuestId = r.quest.id;
    closeModal(); toast('Создан живой квест из графа!'); go('quests', { questId: r.quest.id });
  } catch (e) { toast(e.message, true); }
}
async function submitImportGraphQuest() {
  const lineId = document.getElementById('qiLine').value;
  const nodeId = document.getElementById('qiNode').value;
  if (!lineId && !nodeId) { toast('Выбери линейку или узел', true); return; }
  try {
    const r = await apiPost('/panel/api/quests/from-graph', {
      line_id: nodeId ? '' : lineId,
      node_id: nodeId,
      use_llm: document.getElementById('qiLlm').checked,
      pause_source: document.getElementById('qiPause').checked,
    });
    _selectedQuestId = r.quest.id;
    closeModal(); toast('Конвертировано в квест!'); render();
  } catch (e) { toast(e.message, true); }
}

function openQuestPreviewModal() {
  openModal(`
    <div class="card-head"><h3>🧪 Песочница отбора квестов</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Локация (place_key)</span><input type="text" id="qpPlace" placeholder="Сухой Лог"></label>
    <label class="fld"><span>Текст хода игрока</span><input type="text" id="qpText" placeholder="Осмотреть журнал развода южных ворот"></label>
    <label class="fld"><span>Присутствующие NPC</span>${charPickerHtml('qpActors', { multi: true, npcOnly: true, selected: [] })}</label>
    <button class="btn primary" onclick="runQuestPreview()">Проверить отбор</button>
    <div id="qpOut" style="margin-top:12px"></div>
  `, true);
  mountCharPicker('qpActors');
}
async function runQuestPreview() {
  try {
    const r = await apiPost('/panel/api/quests/preview', {
      place_key: document.getElementById('qpPlace').value.trim(),
      player_text: document.getElementById('qpText').value.trim(),
      present: cpVal('qpActors'),
      respect_blind_spoiler: true,
    });
    document.getElementById('qpOut').innerHTML = `
      <div class="item-card"><b>Что увидит Писатель (без gm_truth):</b><pre style="white-space:pre-wrap;font-size:12px;max-height:260px;overflow:auto">${esc(r.writer_text || '— ничего не отобрано —')}</pre></div>
      <div class="item-meta">Отсеяны: ${(r.skipped || []).map(s => `${esc(s.title)} (${esc(_qReasonLabel(s.reason))})`).join(', ') || 'нет'}</div>`;
  } catch (e) { toast(e.message, true); }
}
