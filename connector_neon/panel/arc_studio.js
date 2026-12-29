// 3-stage Arc Studio UI: Pool Selection -> Cartographer (Plan) -> Synthesizer (Anchors) -> Loss Auditor -> Atomic Apply.
const studioState = {
  toolMode: 'studio',     // 'studio' (3-step) | 'quick' (legacy 1-step)
  mode: 'episodes',       // 'episodes' | 'arcs'
  selectedIds: new Set(),
  includeImportant: false,
  search: '',
  dateFrom: '',
  dateTo: '',
  actorFilter: '',
  oldDays: 5,
  hint: '',
  activeJobId: null,
  data: null,
};

function _studioDateLbl(ds, de) {
  const a = String(ds || '').slice(0, 10), b = String(de || ds || '').slice(0, 10);
  if (a && b && a !== b) return `${a}..${b}`;
  return b || a || 'без даты';
}

function _studioActiveJob() {
  const jobs = studioState.data?.studio_jobs || [];
  if (studioState.activeJobId) {
    const found = jobs.find(j => j.id === studioState.activeJobId);
    if (found) return found;
  }
  const draft = jobs.find(j => j.status === 'draft');
  if (draft) { studioState.activeJobId = draft.id; return draft; }
  return null;
}

function _studioFilteredPool() {
  const m = studioState.data || {};
  const q = (studioState.search || '').trim().toLowerCase().replaceAll('ё', 'е');
  const df = (studioState.dateFrom || '').trim().slice(0, 10);
  const dt = (studioState.dateTo || '').trim().slice(0, 10);
  const actor = studioState.actorFilter || '';
  const list = studioState.mode === 'arcs' ? (m.existing_arcs || []) : (m.compressible_episodes || []);
  return list.filter(it => {
    const day = String(it.date || it.game_date_end || it.game_date || '').slice(0, 10);
    if (df && (!day || day < df)) return false;
    if (dt && (!day || day > dt)) return false;
    if (actor && !(it.known_by || []).includes(actor)) return false;
    if (q) {
      const hay = [it.id, it.title || '', it.text || it.summary || '', day, ...(it.known_by || []).map(charName)]
        .join(' ').toLowerCase().replaceAll('ё', 'е');
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function _studioActorOptions() {
  const m = studioState.data || {};
  const list = studioState.mode === 'arcs' ? (m.existing_arcs || []) : (m.compressible_episodes || []);
  const ids = new Set();
  list.forEach(it => (it.known_by || []).forEach(a => { if (a && a !== PROTAGONIST_ID) ids.add(a); }));
  return [...ids].sort((a, b) => charName(a).localeCompare(charName(b), 'ru'))
    .map(id => `<option value="${esc(id)}" ${studioState.actorFilter === id ? 'selected' : ''}>${esc(charName(id))}</option>`).join('');
}

function renderArcStudioSection(m) {
  studioState.data = m;
  const jobs = m.studio_jobs || [];
  const drafts = jobs.filter(j => j.status === 'draft');
  const activeJob = _studioActiveJob();
  const isEp = studioState.mode === 'episodes';
  const epsCnt = (m.compressible_episodes || []).length;
  const arcsCnt = (m.existing_arcs || []).length;

  return `
    <div class="card" style="border-color:color-mix(in srgb, var(--purple) 50%, var(--border))">
      <div class="card-head">
        <div>
          <h3>🧠 Студия арок (3 шага)</h3>
          <div style="font-size:12.5px;color:var(--muted);margin-top:2px">Картограф → Синтезатор с несгораемыми якорями → Аудитор потерь → Атомарный коммит с откатом ↩️. Черновики сохраняются в БД.</div>
        </div>
        <div class="btn-row">
          <button class="btn sm ${isEp ? 'primary' : ''}" onclick="studioSetMode('episodes')">📝 Эпизоды → Арки (${epsCnt})</button>
          <button class="btn sm ${!isEp ? 'primary' : ''}" onclick="studioSetMode('arcs')">📚 Арки → Главы (${arcsCnt})</button>
          <button class="btn sm purple" id="btnStudioLibAudit" onclick="studioOpenLibraryAuditModal()">🔍 Аудит библиотеки</button>
          ${drafts.length ? `<span class="badge warn">Черновиков: ${drafts.length}</span>` : ''}
        </div>
      </div>
      ${m.library_audit ? _studioLibraryAuditHtml(m.library_audit) : ''}
      ${jobs.length ? _studioJobsBarHtml(jobs, activeJob) : ''}
      ${activeJob && activeJob.status === 'draft' ? _studioWorkflowHtml(activeJob) : _studioPoolHtml(m)}
    </div>`;
}

const STUDIO_AUDIT_KIND_META = {
  absorb_into_chapter: ['📥 Влить в главу', 'accent'],
  merge_arcs: ['🔗 Слить арки', 'ok'],
  form_chapter: ['📚 Новая глава', 'purple'],
  tighten: ['✂️ Поджать', 'warn'],
};

function _studioLibraryAuditHtml(audit) {
  if (!audit) return '';
  const st = audit.stats || {};
  const recs = audit.recommendations || [];
  const prioLbl = { high: ['высокий', 'bad'], medium: ['средний', 'warn'], low: ['низкий', ''] };
  return `
    <details open style="margin-bottom:10px;padding:9px 11px;border-radius:8px;border:1px solid color-mix(in srgb, var(--accent) 45%, var(--border));background:var(--bg-soft)">
      <summary style="cursor:pointer;font-size:12.5px;font-weight:600;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <span>🔍 Последний аудит библиотеки арок и глав (${recs.length} предл.)</span>
        <span class="badge">Всего: ${Number(st.total || 0)}</span>
        <span class="badge accent">Глав: ${Number(st.chapters || 0)}</span>
        <span class="badge">Арок: ${Number(st.arcs || 0)}</span>
        ${st.oversized ? `<span class="badge warn">Переросших (&gt;3200): ${Number(st.oversized)}</span>` : ''}
      </summary>
      ${audit.summary ? `<div style="font-size:12.5px;margin:6px 0 8px">${esc(audit.summary)}</div>` : ''}
      ${recs.length ? recs.map(r => {
        const km = STUDIO_AUDIT_KIND_META[r.kind] || [r.kind, ''];
        const pm = prioLbl[r.priority] || [r.priority || '', ''];
        const srcs = r.source_titles || [];
        return `
          <div class="item-card" style="padding:8px 10px;margin-bottom:6px${r.epistemic_warning ? ';border-color:var(--warn)' : ''}">
            <div class="item-top" style="gap:8px;align-items:flex-start">
              <div style="flex:1;min-width:0">
                <div style="display:flex;flex-wrap:wrap;gap:5px;align-items:center">
                  <span class="badge ${km[1]}">${esc(km[0])}</span>
                  ${pm[0] ? `<span class="badge ${pm[1]}">${esc(pm[0])}</span>` : ''}
                  <b>${esc(r.title || r.target_title || r.target_arc_id)}</b>
                </div>
                ${r.reason ? `<div style="font-size:12px;margin-top:4px">${esc(r.reason)}</div>` : ''}
                <div class="item-meta" style="margin-top:4px">
                  <span>Цель: <b>${r.target_is_chapter ? '📚 ' : '📦 '}${esc(r.target_title || r.target_arc_id)}</b> (${Number(r.target_char_len || 0)} симв.)</span>
                  ${srcs.length ? `<span>Влить: ${srcs.map(s => `${s.is_chapter ? '📚 ' : '📦 '}${esc(s.title)}`).join(', ')}</span>` : ''}
                </div>
                ${r.epistemic_warning ? `<div style="font-size:11.5px;color:var(--warn);margin-top:4px">⚠️ ${esc(r.epistemic_warning)}</div>` : ''}
              </div>
              <button class="btn sm primary" onclick='studioOpenReviseFromAudit(${jsAttr(r)})'>→ Открыть в Пересмотре</button>
            </div>
          </div>`;
      }).join('') : '<div class="muted" style="font-size:12px;margin-top:6px">Замечаний нет — библиотека выглядит стройно!</div>'}
    </details>`;
}

function _studioJobsBarHtml(jobs, activeJob) {
  const stageLbl = { planned: '1. План', synthesized: '2. Синтез', audited: '3. Аудит', applied: '✓ Применено' };
  const pills = jobs.slice(0, 8).map(j => {
    const out = j.output || {};
    const on = activeJob && activeJob.id === j.id && j.status === 'draft';
    const ico = out.mode === 'revise' ? '🔄' : (out.mode === 'arcs' ? '📚' : '📝');
    const st = j.status === 'draft' ? (stageLbl[out.stage] || 'Черновик') : (j.status === 'accepted' ? '✓ Принято' : '✕ Отклонено');
    const cls = on ? 'primary' : (j.status === 'draft' ? 'warn' : '');
    return `<button class="btn sm ${cls}" onclick='studioOpenJob(${jsAttr(j.id)},${jsAttr(j.status)})' title="${esc(j.id)}">${ico} ${esc(st)} (${(out.pool_ids || []).length})</button>`;
  }).join('');
  return `
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px;padding:7px 9px;background:var(--bg-soft);border-radius:8px">
      <span style="font-size:12px;color:var(--muted)">Черновики студии:</span>
      ${pills}
      ${activeJob && activeJob.status === 'draft' ? `<button class="btn sm" style="margin-left:auto" onclick="studioNewDraft()">+ Новый отбор пула</button>` : ''}
    </div>`;
}

function _studioPoolHtml(m) {
  const isEp = studioState.mode === 'episodes';
  const filtered = _studioFilteredPool();
  const selCnt = studioState.selectedIds.size;
  const groups = m.arc_day_groups || [];
  return `
    ${isEp && groups.length ? `
      <details style="margin-bottom:8px">
        <summary style="cursor:pointer;font-size:12px;color:var(--muted)">Быстрый отбор по дню (${groups.length} дн.)</summary>
        <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-top:6px">
          ${groups.slice(0, 24).map(g => {
            const ids = studioState.includeImportant ? (g.event_ids || []) : (g.regular_event_ids || []);
            const allOn = ids.length > 0 && ids.every(id => studioState.selectedIds.has(id));
            return `<button class="btn sm ${allOn ? 'primary' : ''}" onclick='studioToggleDay(${jsAttr(g.date)})'>📅 ${esc(g.date)} (${ids.length}${g.important_count ? ' · ⭐' + g.important_count : ''})</button>`;
          }).join('')}
        </div>
      </details>` : ''}
    <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-bottom:8px;align-items:center">
      <input type="text" id="studioSearch" value="${esc(studioState.search)}" placeholder="Поиск по тексту или имени…" style="max-width:210px" oninput="studioState.search=this.value;studioDrawPool()">
      <input type="text" id="studioDateFrom" value="${esc(studioState.dateFrom)}" placeholder="От YYYY-MM-DD" style="max-width:125px" oninput="studioState.dateFrom=this.value;studioDrawPool()">
      <input type="text" id="studioDateTo" value="${esc(studioState.dateTo)}" placeholder="До YYYY-MM-DD" style="max-width:125px" oninput="studioState.dateTo=this.value;studioDrawPool()">
      <select style="max-width:165px" onchange="studioState.actorFilter=this.value;studioDrawPool()"><option value="">Все персонажи</option>${_studioActorOptions()}</select>
      <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;cursor:pointer;padding:4px 8px;border:1px solid var(--border);border-radius:6px" title="По умолчанию ⭐ Важные защищены, но Картограф видит их как read-only контекст">
        <input type="checkbox" ${studioState.includeImportant ? 'checked' : ''} onchange="studioSetIncludeImportant(this.checked)" style="width:auto">
        <span>Разрешить сворачивать ⭐ Важные</span>
      </label>
    </div>
    ${_studioPoolControlsHtml(filtered, selCnt)}`;
}

function _studioPoolControlsHtml(filtered, selCnt) {
  const isEp = studioState.mode === 'episodes';
  return `
    <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-bottom:8px;align-items:center">
      <input type="text" id="studioHint" value="${esc(studioState.hint)}" placeholder="Пожелание Картографу (опционально)…" style="flex:1;min-width:200px" oninput="studioState.hint=this.value">
      ${isEp ? `
        <span style="font-size:12px;color:var(--muted)">Старше</span>
        <input type="number" min="1" max="365" value="${studioState.oldDays}" style="width:58px" onchange="studioState.oldDays=Math.max(1,Number(this.value)||5)">
        <button class="btn sm" onclick="studioSelectOlder()">дн.</button>` : ''}
      <button class="btn sm" onclick="studioSelectFiltered()">✓ Все (${filtered.length})</button>
      <button class="btn sm" onclick="studioState.selectedIds.clear();studioDrawPool()">✕ Снять</button>
      <button class="btn primary sm" id="btnStudioPlan" onclick="studioRunPlan()" ${selCnt < 2 ? 'disabled' : ''}>🗺️ Шаг 1: Картограф (${selCnt})</button>
    </div>
    <div style="font-size:11.5px;color:var(--muted);margin-bottom:6px">${studioState.includeImportant
      ? '⚠️ ⭐ Важные участвуют в плане: любая арка с ⭐ Важным автоматически унаследует important=true (пол 55%) и сохранит его суть в якорях.'
      : '🛡️ ⭐ Важные защищены от свёртывания, но передаются Картографу как read-only контекст сцены.'}</div>
    <div id="studioPoolList" style="max-height:300px;overflow-y:auto;border:1px solid var(--border);border-radius:8px;padding:8px"></div>`;
}

function studioDrawPool() {
  const listEl = document.getElementById('studioPoolList');
  if (!listEl) return;
  const filtered = _studioFilteredPool();
  const isEp = studioState.mode === 'episodes';
  const btn = document.getElementById('btnStudioPlan');
  if (btn) { btn.disabled = studioState.selectedIds.size < 2; btn.textContent = `🗺️ Шаг 1: Картограф (${studioState.selectedIds.size})`; }
  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty">${isEp ? 'Нет эпизодов под текущий фильтр' : 'Нет существующих арок для укрупнения'}</div>`;
    return;
  }
  listEl.innerHTML = filtered.slice(0, 140).map(it => {
    const id = it.id;
    const locked = !!it.important && !studioState.includeImportant;
    const checked = !locked && studioState.selectedIds.has(id);
    const dLbl = isEp ? (it.date || 'без даты') : _studioDateLbl(it.game_date || it.date, it.game_date_end || it.date);
    const body = isEp ? (it.text || '') : `${it.is_chapter ? '📚 ' : '📦 '}${it.title || id} — ${it.summary || ''}`;
    return `<label style="display:flex;gap:8px;align-items:flex-start;padding:6px 4px;border-bottom:1px solid var(--border);font-size:12.5px;cursor:${locked ? 'not-allowed' : 'pointer'};opacity:${locked ? '.55' : '1'}">
      <input type="checkbox" ${checked ? 'checked' : ''} ${locked ? 'disabled' : ''} onchange='studioToggleItem(${jsAttr(id)},this.checked)' style="width:auto;margin-top:2px">
      <div style="flex:1">
        <div><span class="badge accent">${esc(dLbl)}</span> ${it.important ? '<span class="badge warn">⭐ Важное</span>' : ''} ${!isEp ? `<span class="badge ok">${(it.folded_event_ids || []).length} эп.</span>` : ''} <span style="color:var(--muted);font-size:11.5px">${esc(charNamesList(it.known_by || []))}</span></div>
        <div style="margin-top:2px">${esc(String(body).slice(0, 240))}</div>
      </div>
    </label>`;
  }).join('');
}

function _studioWorkflowHtml(job) {
  const out = job.output || {};
  const stage = out.stage || 'planned';
  const stepIdx = stage === 'planned' ? 1 : (stage === 'synthesized' ? 2 : (stage === 'audited' ? 3 : 4));
  const steps = ['1. Картограф (План)', '2. Синтезатор (Арки + Якоря)', '3. Аудитор потерь', '4. Применить'];
  const impCtx = out.important_context || [];
  const bar = steps.map((lbl, idx) => {
    const n = idx + 1;
    const cls = n === stepIdx ? 'primary' : (n < stepIdx ? 'ok' : '');
    const style = n === stepIdx ? 'background:var(--accent-soft);border-color:var(--accent);color:var(--accent);font-weight:600'
      : (n < stepIdx ? 'background:var(--ok-soft);border-color:var(--ok);color:var(--ok)' : 'color:var(--muted)');
    return `<span class="badge ${cls}" style="padding:4px 9px;border:1px solid var(--border);${style}">${esc(lbl)}</span>`;
  }).join('<span style="color:var(--muted)">→</span>');

  return `
    <div style="border:1px solid var(--border);border-radius:10px;padding:12px;background:var(--bg-elev)">
      <div class="card-head" style="margin-bottom:8px">
        <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">${bar}</div>
        <div class="btn-row">
          <span class="badge accent">${out.mode === 'revise' ? '🔄 Пересмотр / Дополнение' : (out.mode === 'arcs' ? '📚 Арки → Главы' : '📝 Эпизоды → Арки')}</span>
          <button class="btn sm danger" onclick='studioDiscardJob(${jsAttr(job.id)})'>✕ Отклонить черновик</button>
        </div>
      </div>
      ${impCtx.length ? `
        <details style="margin-bottom:10px;padding:6px 10px;background:var(--bg-soft);border-radius:8px;border-left:3px solid var(--warn)">
          <summary style="cursor:pointer;font-size:12px;color:var(--warn)">🛡️ Read-only контекст ⭐ Важных (${impCtx.length}) — не сворачиваются, видны Картографу</summary>
          <div style="margin-top:6px;max-height:140px;overflow-y:auto">
            ${impCtx.map(it => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--border)"><span class="badge accent">${esc(it.date || '')}</span> ${esc(String(it.text || it.title || '').slice(0, 180))}</div>`).join('')}
          </div>
        </details>` : ''}
      ${stage === 'planned' ? _studioPlanStageHtml(job.id, out) : _studioArcsStageHtml(job.id, out)}
    </div>`;
}

function _studioPlanGroupCardHtml(jobId, g, idx, allGroups, byId) {
  const otherGroups = allGroups.filter(o => o.group_id !== g.group_id);
  const itemsHtml = (g.item_ids || []).map(iid => {
    const it = byId[String(iid)] || { id: iid, text: String(iid) };
    const moveOpts = otherGroups.map(o => `<option value="${esc(o.group_id)}">→ ${esc(o.title)}</option>`).join('');
    return `<div style="display:flex;gap:6px;align-items:flex-start;padding:5px 0;border-bottom:1px solid var(--border);font-size:12px">
      <div style="flex:1"><span class="badge accent">${esc(it.date || '')}</span> ${it.important ? '<span class="badge warn">⭐</span>' : ''} ${esc(String(it.title ? `[${it.title}] ${it.text}` : it.text).slice(0, 190))}</div>
      ${otherGroups.length ? `<select style="max-width:140px;font-size:11.5px;padding:2px 4px" onchange='studioMovePlanItem(${jsAttr(jobId)},${jsAttr(g.group_id)},${jsAttr(iid)},this.value)'><option value="">⇄ Перенести…</option>${moveOpts}</select>` : ''}
      <button class="btn sm" onclick='studioDropPlanItem(${jsAttr(jobId)},${jsAttr(g.group_id)},${jsAttr(iid)})' title="Исключить из группы">✕</button>
    </div>`;
  }).join('');
  return `
    <div class="item-card" style="border-color:${g.selected ? 'var(--accent)' : 'var(--border)'};opacity:${g.selected ? '1' : '.62'}">
      <div class="item-top" style="gap:8px">
        <label style="display:flex;align-items:center;gap:8px;flex:1;cursor:pointer">
          <input type="checkbox" ${g.selected ? 'checked' : ''} onchange='studioTogglePlanGroup(${jsAttr(jobId)},${jsAttr(g.group_id)},this.checked)' style="width:auto">
          <input type="text" value="${esc(g.title || '')}" onchange='studioRenamePlanGroup(${jsAttr(jobId)},${jsAttr(g.group_id)},this.value)' style="flex:1;font-weight:600">
        </label>
        <div class="btn-row">
          <span class="badge ok">${(g.item_ids || []).length} эл.</span>
          ${g.date_range ? `<span class="badge accent">📅 ${esc(g.date_range)}</span>` : ''}
          ${g.has_important ? '<span class="badge warn">⭐ Наследует Важное</span>' : ''}
          ${g.mixed_witnesses ? '<span class="badge bad">⚠️ Смешанные свидетели</span>' : ''}
          ${otherGroups.length ? `<select style="max-width:140px;font-size:11.5px;padding:2px 4px" onchange='studioMergePlanGroups(${jsAttr(jobId)},${jsAttr(g.group_id)},this.value)'><option value="">🔗 Объединить…</option>${otherGroups.map(o => `<option value="${esc(o.group_id)}">+ ${esc(o.title)}</option>`).join('')}</select>` : ''}
        </div>
      </div>
      ${g.rationale ? `<div style="font-size:12px;color:var(--muted);margin:4px 0">💡 ${esc(g.rationale)}</div>` : ''}
      <div class="item-meta" style="margin-bottom:6px"><span>Общие свидетели: <b>${esc(charNamesList(g.common_knowers || []))}</b></span><span>Всего участников: ${esc(charNamesList(g.union_knowers || []))}</span></div>
      ${itemsHtml}
    </div>`;
}

function _studioPlanStageHtml(jobId, out) {
  const plan = out.plan || {};
  const groups = plan.groups || [];
  const keep = plan.keep_separate || [];
  const byId = Object.fromEntries((out.pool_items || []).map(it => [String(it.id), it]));
  const selCnt = groups.filter(g => g.selected && (g.item_ids || []).length >= 2).length;
  const groupOpts = groups.map(g => `<option value="${esc(g.group_id)}">→ ${esc(g.title)}</option>`).join('');
  return `
    <div style="margin-bottom:8px;font-size:12.5px;color:var(--muted)">Отредактируй план Картографа: сними галочки с лишних групп, выкинь или перенеси спорные элементы, затем запусти Шаг 2.</div>
    ${groups.length ? groups.map((g, i) => _studioPlanGroupCardHtml(jobId, g, i, groups, byId)).join('') : '<div class="empty">В плане нет групп (минимум 2 элемента на группу).</div>'}
    ${keep.length ? `
      <div class="item-card" style="background:var(--bg-soft)">
        <div class="item-top"><span class="item-title">📌 Оставлено отдельно (${keep.length})</span>
          ${keep.length >= 2 ? `<button class="btn sm" onclick='studioGroupAllKeep(${jsAttr(jobId)})'>+ Собрать в новую группу</button>` : ''}
        </div>
        ${keep.map(k => {
          const it = byId[String(k.item_id)] || { id: k.item_id, text: String(k.item_id) };
          return `<div style="display:flex;gap:6px;align-items:flex-start;padding:5px 0;border-bottom:1px solid var(--border);font-size:12px">
            <div style="flex:1"><span class="badge accent">${esc(it.date || '')}</span> ${esc(String(it.title ? `[${it.title}] ${it.text}` : it.text).slice(0, 170))}
              <div style="color:var(--muted);font-size:11.5px">Причина: ${esc(k.reason || '')}</div>
            </div>
            ${groups.length ? `<select style="max-width:150px;font-size:11.5px;padding:2px 4px" onchange='studioAddKeepToGroup(${jsAttr(jobId)},${jsAttr(k.item_id)},this.value)'><option value="">+ В группу…</option>${groupOpts}</select>` : ''}
          </div>`;
        }).join('')}
      </div>` : ''}
    <div class="btn-row" style="margin-top:10px">
      <button class="btn primary" id="btnStudioSynth" onclick='studioRunSynthesize(${jsAttr(jobId)})' ${selCnt < 1 ? 'disabled' : ''}>✍️ Шаг 2: Синтезировать выбранные (${selCnt})</button>
    </div>`;
}

function _studioAuditBadgeHtml(audit) {
  if (!audit) return '';
  const st = audit.status || 'clean';
  if (st === 'clean') return '<span class="badge ok">✅ Аудит: чисто</span>';
  if (st === 'critical') return '<span class="badge bad">🚨 Аудит: критично</span>';
  return '<span class="badge warn">⚠️ Аудит: замечания</span>';
}

function _studioAuditBoxHtml(jobId, arc) {
  const au = arc.audit;
  if (!au) return '';
  const border = au.status === 'critical' ? 'var(--bad)' : (au.status === 'warnings' ? 'var(--warn)' : 'var(--ok)');
  const hasSug = Boolean((au.suggested_summary || '').trim() || (au.suggested_anchors || []).length);
  return `
    <div style="margin-top:8px;padding:8px 10px;border-radius:8px;border:1px solid ${border};background:var(--bg-soft);font-size:12px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <div>${_studioAuditBadgeHtml(au)} ${au.applied_suggestion ? '<span class="badge ok">✓ Правка аудитора применена</span>' : ''}</div>
        ${hasSug && !au.applied_suggestion ? `<button class="btn sm purple" onclick='studioApplyAuditSug(${jsAttr(jobId)},${jsAttr(arc.group_id)})'>✨ Применить правку аудитора</button>` : ''}
      </div>
      ${(au.missing_details || []).length ? `<div style="margin-top:5px"><b>Пропущенные детали:</b><ul style="margin:3px 0 0 18px">${au.missing_details.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
      ${(au.epistemic_risks || []).length ? `<div style="margin-top:5px;color:var(--bad)"><b>Эпистемические риски:</b><ul style="margin:3px 0 0 18px">${au.epistemic_risks.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
      ${hasSug ? `
        <details style="margin-top:6px"><summary style="cursor:pointer;color:var(--accent)">Посмотреть предложенную правку аудитора</summary>
          ${au.suggested_summary ? `<div style="margin-top:4px;white-space:pre-wrap"><b>Улучшенный текст:</b> ${esc(au.suggested_summary)}</div>` : ''}
          ${(au.suggested_anchors || []).length ? `<div style="margin-top:4px"><b>Якоря:</b> ${au.suggested_anchors.map(x => `<span class="badge">${esc(x)}</span>`).join(' ')}</div>` : ''}
        </details>` : ''}
    </div>`;
}

function _studioArcsStageHtml(jobId, out) {
  const arcs = out.arcs || [];
  const audited = out.stage === 'audited';
  const selCnt = arcs.filter(a => a.selected).length;
  return `
    ${arcs.map(a => {
      const dLbl = _studioDateLbl(a.game_date || a.date, a.game_date_end || a.date);
      const ico = a.is_chapter ? '📚 Глава:' : '📦 Арка:';
      return `<div class="item-card" style="border-color:${a.selected ? 'var(--accent)' : 'var(--border)'};opacity:${a.selected ? '1' : '.6'}">
        <div class="item-top" style="gap:8px">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex:1">
            <input type="checkbox" ${a.selected ? 'checked' : ''} onchange='studioToggleArc(${jsAttr(jobId)},${jsAttr(a.group_id)},this.checked)' style="width:auto">
            <span class="item-title">${ico} ${esc(a.title || a.group_id)}</span>
            <span class="badge accent">📅 ${esc(dLbl)}</span>
            <span class="badge ok">${(a.item_ids || []).length} эл.</span>
            ${a.important ? '<span class="badge warn">⭐ Важное (≥55%)</span>' : ''}
            <span class="badge">${esc(a.visibility || 'restricted')}</span>
            ${_studioAuditBadgeHtml(a.audit)}
          </label>
          <button class="btn sm" onclick='studioOpenArcModal(${jsAttr(jobId)},${jsAttr(a.group_id)})'>✏️ Править</button>
        </div>
        <div class="item-body" style="font-size:13px;margin-top:6px;white-space:pre-wrap">${esc(a.summary || '')}</div>
        ${(a.anchors || []).length ? `<div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:5px;align-items:center"><span style="font-size:11.5px;color:var(--muted)">⚓ Якоря:</span>${a.anchors.map(x => `<span class="badge purple">${esc(x)}</span>`).join('')}</div>` : ''}
        <div class="item-meta" style="margin-top:6px">
          <span>Свидетели (known_by): <b>${esc(charNamesList(a.known_by || []))}</b></span>
          ${a.witness_notes ? `<span style="color:var(--muted)">Примечание: ${esc(a.witness_notes)}</span>` : ''}
        </div>
        ${_studioAuditBoxHtml(jobId, a)}
      </div>`;
    }).join('')}
    <div class="btn-row" style="margin-top:12px;flex-wrap:wrap">
      ${out.mode === 'revise' ? '' : `<button class="btn" onclick='studioBackToPlan(${jsAttr(jobId)})'>← Вернуться к плану</button>`}
      <button class="btn ${audited ? '' : 'primary'}" id="btnStudioAudit" onclick='studioRunAudit(${jsAttr(jobId)})' ${selCnt < 1 ? 'disabled' : ''}>${audited ? '🔄 Перепроверить Аудитором' : '🔍 Шаг 3: Запустить Аудитора потерь'}</button>
      <button class="btn ${audited ? 'primary' : ''}" id="btnStudioApply" onclick='studioApplyJob(${jsAttr(jobId)})' ${selCnt < 1 ? 'disabled' : ''}>🚀 Применить в 1 коммит (${selCnt})</button>
    </div>`;
}

function studioSetMode(mode) {
  studioState.mode = mode === 'arcs' ? 'arcs' : 'episodes';
  studioState.selectedIds.clear();
  studioState.actorFilter = '';
  studioState.activeJobId = '__pool__';
  render();
}
function studioNewDraft() { studioState.activeJobId = '__pool__'; render(); }
function studioOpenJob(jobId, status) {
  if (status !== 'draft') { toast('Этот черновик уже завершён (' + status + ')'); return; }
  studioState.activeJobId = jobId;
  render();
}
function studioSetIncludeImportant(checked) {
  studioState.includeImportant = !!checked;
  if (!checked) {
    const list = studioState.mode === 'arcs' ? (studioState.data?.existing_arcs || []) : (studioState.data?.compressible_episodes || []);
    list.filter(x => x.important).forEach(x => studioState.selectedIds.delete(x.id));
  }
  render();
}
function studioToggleItem(id, checked) {
  if (checked) studioState.selectedIds.add(id); else studioState.selectedIds.delete(id);
  studioDrawPool();
}
function studioToggleDay(dayStr) {
  const grp = (studioState.data?.arc_day_groups || []).find(g => g.date === dayStr);
  if (!grp) return;
  const ids = studioState.includeImportant ? (grp.event_ids || []) : (grp.regular_event_ids || []);
  const allOn = ids.length > 0 && ids.every(id => studioState.selectedIds.has(id));
  ids.forEach(id => { if (allOn) studioState.selectedIds.delete(id); else studioState.selectedIds.add(id); });
  render();
}
function studioSelectFiltered() {
  _studioFilteredPool().forEach(it => {
    if (!it.important || studioState.includeImportant) studioState.selectedIds.add(it.id);
  });
  studioDrawPool();
}
function studioSelectOlder() {
  const cur = studioState.data?.current_date || '';
  const minDays = Math.max(1, Number(studioState.oldDays) || 5);
  studioState.selectedIds.clear();
  let n = 0;
  for (const e of _studioFilteredPool()) {
    if (n >= 40) break;
    if (e.important && !studioState.includeImportant) continue;
    if (cur && e.date) {
      const d1 = Date.parse(e.date), d2 = Date.parse(cur);
      if (!isNaN(d1) && !isNaN(d2) && ((d2 - d1) / 86400000) < minDays) continue;
    }
    studioState.selectedIds.add(e.id); n++;
  }
  studioDrawPool();
  toast(`Выбрано элементов старше ${minDays} дн.: ${n}`);
}

async function studioRunPlan() {
  const ids = [...studioState.selectedIds];
  if (ids.length < 2) { toast('Выбери минимум 2 элемента', true); return; }
  const btn = document.getElementById('btnStudioPlan');
  if (btn) { btn.disabled = true; btn.textContent = 'Картограф строит план…'; }
  try {
    const r = await apiPost('/panel/api/arc-studio/plan', {
      mode: studioState.mode, item_ids: ids, include_important: studioState.includeImportant, hint: studioState.hint,
    });
    studioState.selectedIds.clear();
    studioState.activeJobId = r.draft.job_id;
    toast(`План Картографа готов: групп ${(r.draft.plan?.groups || []).length}`);
    render();
  } catch (e) { toast(e.message, true); studioDrawPool(); }
}

async function _studioMutatePlan(jobId, mutator) {
  const job = (studioState.data?.studio_jobs || []).find(j => j.id === jobId);
  if (!job || !job.output) return;
  const plan = JSON.parse(JSON.stringify(job.output.plan || { groups: [], keep_separate: [] }));
  mutator(plan);
  try {
    await apiPost('/panel/api/arc-studio/plan/update', { job_id: jobId, groups: plan.groups, keep_separate: plan.keep_separate });
    render();
  } catch (e) { toast(e.message, true); }
}

function studioTogglePlanGroup(jobId, gid, checked) {
  _studioMutatePlan(jobId, p => { const g = p.groups.find(x => x.group_id === gid); if (g) g.selected = !!checked; });
}
function studioRenamePlanGroup(jobId, gid, title) {
  _studioMutatePlan(jobId, p => { const g = p.groups.find(x => x.group_id === gid); if (g) g.title = title; });
}
function studioDropPlanItem(jobId, gid, iid) {
  _studioMutatePlan(jobId, p => {
    const g = p.groups.find(x => x.group_id === gid);
    if (g) g.item_ids = (g.item_ids || []).filter(x => String(x) !== String(iid));
    p.keep_separate.push({ item_id: iid, reason: 'Исключено оператором' });
  });
}
function studioMovePlanItem(jobId, fromGid, iid, toGid) {
  if (!toGid) return;
  _studioMutatePlan(jobId, p => {
    const src = p.groups.find(x => x.group_id === fromGid), dst = p.groups.find(x => x.group_id === toGid);
    if (!src || !dst) return;
    src.item_ids = (src.item_ids || []).filter(x => String(x) !== String(iid));
    dst.item_ids.push(iid);
  });
}

function studioMergePlanGroups(jobId, gid, targetGid) {
  if (!targetGid) return;
  _studioMutatePlan(jobId, p => {
    const a = p.groups.find(x => x.group_id === gid), b = p.groups.find(x => x.group_id === targetGid);
    if (!a || !b) return;
    a.item_ids = [...(a.item_ids || []), ...(b.item_ids || [])];
    p.groups = p.groups.filter(x => x.group_id !== targetGid);
  });
}
function studioAddKeepToGroup(jobId, iid, toGid) {
  if (!toGid) return;
  _studioMutatePlan(jobId, p => {
    const dst = p.groups.find(x => x.group_id === toGid);
    if (!dst) return;
    dst.item_ids.push(iid);
    p.keep_separate = (p.keep_separate || []).filter(k => String(k.item_id) !== String(iid));
  });
}
function studioGroupAllKeep(jobId) {
  _studioMutatePlan(jobId, p => {
    const ids = (p.keep_separate || []).map(k => k.item_id);
    if (ids.length < 2) return;
    p.groups.push({ group_id: 'g_' + (p.groups.length + 1), selected: true, title: 'Новая группа', rationale: 'Собрано вручную', item_ids: ids });
    p.keep_separate = [];
  });
}
function studioBackToPlan(jobId) {
  _studioMutatePlan(jobId, () => {});
}
async function studioRunSynthesize(jobId) {
  const btn = document.getElementById('btnStudioSynth');
  if (btn) { btn.disabled = true; btn.textContent = 'Синтезатор собирает арки…'; }
  try {
    const r = await apiPost('/panel/api/arc-studio/synthesize', { job_id: jobId });
    toast(`Синтезировано: ${(r.draft.arcs || []).length}. Теперь запусти Аудитора потерь!`);
    render();
  } catch (e) { toast(e.message, true); render(); }
}
async function studioRunAudit(jobId) {
  const btn = document.getElementById('btnStudioAudit');
  if (btn) { btn.disabled = true; btn.textContent = 'Аудитор сверяет с исходниками…'; }
  try {
    await apiPost('/panel/api/arc-studio/audit', { job_id: jobId });
    toast('Аудит потерь завершён — проверь замечания и нажми «Применить»');
    render();
  } catch (e) { toast(e.message, true); render(); }
}

async function studioToggleArc(jobId, gid, checked) {
  try {
    await apiPost('/panel/api/arc-studio/arc/update', { job_id: jobId, group_id: gid, selected: !!checked });
    render();
  } catch (e) { toast(e.message, true); }
}
async function studioApplyAuditSug(jobId, gid) {
  try {
    await apiPost('/panel/api/arc-studio/audit/apply', { job_id: jobId, group_id: gid });
    toast('Правка аудитора применена к арке');
    render();
  } catch (e) { toast(e.message, true); }
}
async function studioApplyJob(jobId) {
  const btn = document.getElementById('btnStudioApply');
  if (btn) { btn.disabled = true; btn.textContent = 'Применяю в 1 коммит…'; }
  try {
    const r = await apiPost('/panel/api/arc-studio/apply', {
      job_id: jobId, expected_commit: studioState.data?.commit_id ?? null,
    });
    studioState.activeJobId = '__pool__';
    toast(`Применено в 1 коммит (#${r.commit_id}): создано ${r.count}`);
    render();
  } catch (e) { toast(e.message, true); render(); }
}
async function studioDiscardJob(jobId) {
  if (!confirm('Отклонить этот черновик Студии арок?')) return;
  try {
    await apiPost('/panel/api/arc-studio/discard', { job_id: jobId });
    if (studioState.activeJobId === jobId) studioState.activeJobId = null;
    toast('Черновик Студии отклонён');
    render();
  } catch (e) { toast(e.message, true); }
}

function studioOpenArcModal(jobId, gid) {
  const job = (studioState.data?.studio_jobs || []).find(j => j.id === jobId);
  const a = (job?.output?.arcs || []).find(x => x.group_id === gid);
  if (!a) return;
  const uk = a.union_knowers || [];
  openModal(`
    <div class="card-head"><h3>✏️ Редактировать ${a.is_chapter ? 'главу' : 'арку'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название</span><input type="text" id="stArcTitle" value="${esc(a.title || '')}"></label>
    <div class="two-col">
      <label class="fld"><span>Начало (YYYY-MM-DD)</span><input type="text" id="stArcStart" value="${esc(a.game_date || a.date || '')}"></label>
      <label class="fld"><span>Конец (YYYY-MM-DD)</span><input type="text" id="stArcEnd" value="${esc(a.game_date_end || a.date || '')}"></label>
    </div>
    <label class="fld"><span>Пересказ (summary)</span><textarea id="stArcSum" rows="5">${esc(a.summary || '')}</textarea></label>
    <label class="fld"><span>Несгораемые якоря (по одному на строку)</span><textarea id="stArcAnchors" rows="4">${esc((a.anchors || []).join('\n'))}</textarea></label>
    <label class="fld"><span>Свидетели (known_by)</span>${charPickerHtml('stArcKb', { multi: true, includeProtagonist: true, selected: a.known_by || [] })}</label>
    ${uk.length ? `<div style="font-size:12px;color:var(--muted);margin-bottom:8px">Все участники: ${esc(charNamesList(uk))} <button class="btn sm" style="margin-left:6px" onclick='if(_pickers.stArcKb){_pickers.stArcKb.selected=[...new Set(${jsAttr(uk)})];mountCharPicker("stArcKb")}'>Подставить всех</button></div>` : ''}
    <label class="fld"><span>Примечание о свидетелях (witness_notes)</span><input type="text" id="stArcWNotes" value="${esc(a.witness_notes || '')}"></label>
    <label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:8px">
      <input type="checkbox" id="stArcIsChap" ${a.is_chapter ? 'checked' : ''} style="width:auto">
      <span>📚 Сохранить как Главу (is_chapter)</span>
    </label>
    <label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:12px">
      <input type="checkbox" id="stArcImp" ${a.important ? 'checked' : ''} style="width:auto">
      <span>⭐ Пометить как важное воспоминание (пол остывания ≥ 55%)</span>
    </label>
    <div class="btn-row">
      <button class="btn primary" onclick='studioSaveArcModal(${jsAttr(jobId)},${jsAttr(gid)})'>💾 Сохранить</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>`);
  mountCharPicker('stArcKb');
}

async function studioSaveArcModal(jobId, gid) {
  try {
    const anchors = (document.getElementById('stArcAnchors').value || '').split('\n').map(s => s.trim()).filter(Boolean);
    await apiPost('/panel/api/arc-studio/arc/update', {
      job_id: jobId, group_id: gid,
      title: document.getElementById('stArcTitle').value,
      game_date: document.getElementById('stArcStart').value,
      game_date_end: document.getElementById('stArcEnd').value,
      summary: document.getElementById('stArcSum').value,
      anchors, known_by: cpVal('stArcKb'),
      witness_notes: document.getElementById('stArcWNotes').value,
      important: document.getElementById('stArcImp').checked,
      is_chapter: document.getElementById('stArcIsChap')?.checked,
    });
    closeModal(); toast('Арка обновлена'); render();
  } catch (e) { toast(e.message, true); }
}

function studioOpenLibraryAuditModal() {
  openModal(`
    <div class="card-head"><h3>🔍 Аудит библиотеки арок и глав</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
      Проверяет все активные арки и главы за 1 вызов модели: что можно влить в готовую главу, слить между собой, собрать в новую главу или поджать (&gt;3200 симв.).
    </div>
    <label class="fld"><span>Пожелание аудитору (опционально)</span><textarea id="stLibAudHint" style="min-height:60px" placeholder="Например: обрати внимание на арки про Синих Львов и переросшие записи"></textarea></label>
    <label class="fld"><span>Фокус на персонаже (опционально)</span>${charPickerHtml('stLibAudActor', { multi: false, npcOnly: true, selected: [] })}</label>
    <div class="btn-row">
      <button class="btn primary" id="btnRunLibAud" onclick="studioSubmitLibraryAudit()">🔍 Запустить аудит</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  mountCharPicker('stLibAudActor');
}

async function studioSubmitLibraryAudit() {
  const btn = document.getElementById('btnRunLibAud');
  if (btn) { btn.disabled = true; btn.textContent = 'Анализирую…'; }
  try {
    const r = await apiPost('/panel/api/arc-studio/library-audit', {
      hint: document.getElementById('stLibAudHint')?.value?.trim() || '',
      focus_actor: cpVal('stLibAudActor') || '',
    });
    closeModal();
    toast(`Аудит готов: найдено предложений — ${(r.audit?.recommendations || []).length}`);
    render();
  } catch (e) {
    toast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = '🔍 Запустить аудит'; }
  }
}

function studioOpenReviseFromAudit(rec) {
  studioOpenReviseModal(rec.target_arc_id, {
    addArcIds: rec.source_arc_ids || [],
    asChapter: !!rec.as_chapter,
    tighten: rec.kind === 'tighten',
    hint: rec.reason || '',
  });
}

function studioOpenReviseModal(targetId, opts = {}) {
  const m = studioState.data || {};
  const arcs = m.existing_arcs || [];
  const eps = m.compressible_episodes || [];
  const target = arcs.find(a => a.id === targetId);
  if (!target) { toast('Целевая арка не найдена', true); return; }
  const preArcs = new Set((opts.addArcIds || []).map(String));
  const asChapter = opts.asChapter != null ? !!opts.asChapter : !!target.is_chapter;
  const tighten = !!opts.tighten || Number(target.char_len || 0) > 3200;
  const otherArcs = arcs.filter(a => a.id !== targetId);

  openModal(`
    <div class="card-head"><h3>🔄 Пересмотр / дополнение: ${esc(target.title || targetId)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="item-card" style="padding:7px 10px;margin-bottom:10px;font-size:12px">
      <div><b>Цель:</b> ${target.is_chapter ? '📚 Глава' : '📦 Арка'} · ${Number(target.char_len || 0)} симв. · ${esc(charNamesList(target.known_by || []))}</div>
      <div class="muted" style="margin-top:3px">${esc(String(target.summary || '').slice(0, 220))}</div>
    </div>
    <div class="two-col">
      <label class="fld"><span>Итоговый формат</span><select id="rvAsChap">
        <option value="0" ${!asChapter ? 'selected' : ''}>📦 Оставить Аркой</option>
        <option value="1" ${asChapter ? 'selected' : ''}>📚 Сохранить как Главу</option>
      </select></label>
      <label style="display:flex;align-items:center;gap:7px;margin-top:20px;cursor:pointer">
        <input type="checkbox" id="rvTighten" ${tighten ? 'checked' : ''} style="width:auto">
        <span>✂️ Поджать без потерь</span>
      </label>
    </div>
    <label class="fld"><span>Пожелание Синтезатору (опционально)</span><textarea id="rvHint" style="min-height:54px" placeholder="Что подчеркнуть или объединить?">${esc(opts.hint || '')}</textarea></label>
    <input type="text" id="rvSearch" placeholder="Фильтр по названию или тексту…" style="margin-bottom:8px" oninput="studioFilterReviseLists()">
    <div style="font-size:12px;font-weight:600;margin:6px 0 4px">Влить другие арки / главы (${otherArcs.length})</div>
    <div id="rvArcsList" style="max-height:150px;overflow-y:auto;border:1px solid var(--border);border-radius:8px;padding:6px">
      ${otherArcs.map(a => `
        <label class="rv-row" data-hay="${esc(`${a.title || ''} ${a.summary || ''} ${charNamesList(a.known_by || [])}`.toLowerCase())}" style="display:flex;gap:7px;align-items:flex-start;padding:4px;border-bottom:1px solid var(--border);font-size:12px;cursor:pointer">
          <input type="checkbox" class="rv-arc-chk" value="${esc(a.id)}" ${preArcs.has(String(a.id)) ? 'checked' : ''} style="width:auto;margin-top:2px">
          <div><b>${a.is_chapter ? '📚 ' : '📦 '}${esc(a.title || a.id)}</b> <span class="badge">${Number(a.char_len || 0)} симв.</span> <span class="muted">${esc(charNamesList(a.known_by || []))}</span></div>
        </label>`).join('') || '<div class="muted" style="font-size:12px">Других арок нет</div>'}
    </div>
    <div style="font-size:12px;font-weight:600;margin:8px 0 4px">Влить сырые эпизоды (${eps.length})</div>
    <div id="rvEpsList" style="max-height:150px;overflow-y:auto;border:1px solid var(--border);border-radius:8px;padding:6px">
      ${eps.slice(0, 120).map(e => `
        <label class="rv-row" data-hay="${esc(`${e.date || ''} ${e.text || ''} ${charNamesList(e.known_by || [])}`.toLowerCase())}" style="display:flex;gap:7px;align-items:flex-start;padding:4px;border-bottom:1px solid var(--border);font-size:12px;cursor:pointer">
          <input type="checkbox" class="rv-ep-chk" value="${Number(e.id)}" style="width:auto;margin-top:2px">
          <div><span class="badge accent">${esc(e.date || '')}</span> ${esc(String(e.text || '').slice(0, 150))}</div>
        </label>`).join('') || '<div class="muted" style="font-size:12px">Свободных эпизодов нет</div>'}
    </div>
    <div class="btn-row" style="margin-top:12px">
      <button class="btn primary" id="btnRvSubmit" onclick='studioSubmitRevise(${jsAttr(targetId)})'>✍️ Собрать черновик пересмотра</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `, true);
}

function studioFilterReviseLists() {
  const q = (document.getElementById('rvSearch')?.value || '').trim().toLowerCase();
  document.querySelectorAll('.rv-row').forEach(el => {
    const hay = el.getAttribute('data-hay') || '';
    el.style.display = (!q || hay.includes(q)) ? 'flex' : 'none';
  });
}

async function studioSubmitRevise(targetId) {
  const btn = document.getElementById('btnRvSubmit');
  if (btn) { btn.disabled = true; btn.textContent = 'Синтезирую…'; }
  const addArcIds = [...document.querySelectorAll('.rv-arc-chk:checked')].map(el => el.value);
  const addEpIds = [...document.querySelectorAll('.rv-ep-chk:checked')].map(el => Number(el.value));
  try {
    const r = await apiPost('/panel/api/arc-studio/revise', {
      target_arc_id: targetId,
      add_arc_ids: addArcIds,
      add_episode_ids: addEpIds,
      as_chapter: document.getElementById('rvAsChap')?.value === '1',
      tighten: !!document.getElementById('rvTighten')?.checked,
      hint: document.getElementById('rvHint')?.value?.trim() || '',
      auto_synthesize: true,
    });
    studioState.activeJobId = r.draft.job_id;
    closeModal();
    toast('Черновик пересмотра готов — проверь Аудитором потерь и примени!');
    render();
  } catch (e) {
    toast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = '✍️ Собрать черновик пересмотра'; }
  }
}

function renderExistingArcsDetails(arcs) {
  if (!arcs || !arcs.length) return '';
  return `<div class="card"><details open>
    <summary style="cursor:pointer;font-size:13px;font-weight:600">📦 Уже созданные арки и главы (${arcs.length})</summary>
    <div style="margin-top:8px">
      ${arcs.map(a => {
        const dLbl = _studioDateLbl(a.game_date || a.date, a.game_date_end || a.date);
        const isCh = !!a.is_chapter;
        const cnt = isCh ? (a.source_arc_ids || a.folded_event_ids || []).length : (a.folded_event_ids || []).length;
        const unit = isCh ? 'ар.' : 'эп.';
        const clen = Number(a.char_len || 0);
        return `<div class="item-card" style="padding:8px 10px">
          <div class="item-top">
            <div><span class="item-title">${isCh ? '📚 Глава:' : '📦'} ${esc(a.title || a.id)}</span>
              <span class="badge ok">${cnt} ${unit}</span>
              ${clen ? `<span class="badge ${clen > 3200 ? 'warn' : ''}">${clen} симв.</span>` : ''}
              <span class="badge accent">📅 ${esc(dLbl)}</span>
              ${a.important ? '<span class="badge warn">⭐ Важное</span>' : ''}
            </div>
            <div class="btn-row">
              <button class="btn sm accent" onclick='studioOpenReviseModal(${jsAttr(a.id)})' title="Влить свежие эпизоды/арки или поджать без потерь">🔄 Дополнить</button>
              <button class="btn sm warn" onclick='unfoldArc(${jsAttr(a.id)},${jsAttr(a.title || a.id)})' title="${isCh ? 'Откатить главу обратно в исходные арки без потерь' : 'Вернуть все свёрнутые эпизоды обратно в активную память'}">↩️ Развернуть</button>
            </div>
          </div>
          <div class="item-body" style="font-size:12.5px">${esc(a.summary || '')}</div>
          ${(a.anchors || []).length ? `<div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:4px">${a.anchors.map(x => `<span class="badge purple">${esc(x)}</span>`).join('')}</div>` : ''}
          <div class="item-meta"><span>Знают все: ${esc(charNamesList(a.known_by || []))}</span>${a.witness_notes ? `<span>${esc(a.witness_notes)}</span>` : ''}</div>
        </div>`;
      }).join('')}
    </div>
  </details></div>`;
}
