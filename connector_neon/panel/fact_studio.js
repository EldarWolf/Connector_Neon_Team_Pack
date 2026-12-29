/* ===================== PROTAGONIST FACT STUDIO (3-STAGE PLAN -> SYNTH -> AUDIT -> APPLY + UNFOLD) ===================== */
const factStudioState = {
  selectedIds: new Set(),
  search: '',
  filterMode: 'all', // 'all' | 'versions' | 'consolidated'
  hint: '',
  activeJobId: '',
  draft: null,
  jobs: [],
  commitId: null,
  busy: '',
};

async function renderFactStudio(app) {
  const [pcData, jobsData] = await Promise.all([
    apiGet('/panel/api/protagonist'),
    apiGet('/panel/api/fact-studio/jobs?limit=15'),
  ]);
  window._pcFacts = pcData.facts || [];
  window._pcArchivedFacts = pcData.archived_facts || [];
  factStudioState.jobs = jobsData.jobs || [];
  factStudioState.commitId = jobsData.commit_id || null;

  // Auto-open the newest open draft if none selected yet
  if (!factStudioState.draft) {
    const openJob = factStudioState.jobs.find(j => j.status === 'draft');
    if (openJob) {
      factStudioState.activeJobId = openJob.id;
      factStudioState.draft = openJob.output || null;
    }
  } else if (factStudioState.activeJobId) {
    const cur = factStudioState.jobs.find(j => j.id === factStudioState.activeJobId);
    if (cur && cur.status === 'draft') factStudioState.draft = cur.output || factStudioState.draft;
    else if (cur && cur.status !== 'draft') {
      factStudioState.activeJobId = '';
      factStudioState.draft = null;
    }
  }

  // Prune stale IDs from selection
  const validSet = new Set(window._pcFacts.map(f => f.id));
  factStudioState.selectedIds = new Set([...factStudioState.selectedIds].filter(id => validSet.has(id)));

  const d = factStudioState.draft;
  const stage = d ? (d.stage || 'planned') : 'idle';
  const busy = factStudioState.busy;
  const consolidatedFacts = window._pcFacts.filter(f => f.is_consolidated);
  const archivedFacts = window._pcArchivedFacts || [];

  app.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div>
          <h3>🔬 Студия и аудитор фактов о ${esc(pcData.protagonist.name)}</h3>
          <div style="font-size:12.5px;color:var(--muted);margin-top:2px">
            Разбирает разросшийся список фактов (${window._pcFacts.length} активных, ${archivedFacts.length} в архиве) в 3 шага:
            <b>1) Разбор и план групп</b> → <b>2) Синтез блоков с сохранением кругов знания и версий</b> → <b>3) Независимый аудитор потерь и эпистемики</b> → <b>Применение</b> (всё обратимо через «Развернуть»).
          </div>
        </div>
        ${d ? `<button class="btn sm danger" ${busy?'disabled':''} onclick="fsDiscardDraft()">🗑️ Отбросить черновик</button>` : ''}
      </div>

      ${busy ? `<div class="notice warn" style="margin-bottom:12px">⏳ ${esc(busy)}…</div>` : ''}

      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">
        <span class="badge ${stage==='idle'?'accent':'ok'}">0. Отбор пула</span>
        <span class="badge ${stage==='planned'?'accent':(stage==='synthesized'||stage==='audited'?'ok':'')}">1. Картограф (план)</span>
        <span class="badge ${stage==='synthesized'?'accent':(stage==='audited'?'ok':'')}">2. Синтезатор блоков</span>
        <span class="badge ${stage==='audited'?'accent':''}">3. Аудитор потерь и эпистемики</span>
      </div>

      ${!d ? renderFsPoolPicker() : renderFsDraftWorkbench(d)}
    </div>

    <div class="card">
      <div class="card-head">
        <h3>📦 Объединённые блоки (${consolidatedFacts.length}) и архив (${archivedFacts.length})</h3>
        <span style="font-size:12px;color:var(--muted)">Любой свёрнутый блок или архивный факт можно вернуть обратно без потерь</span>
      </div>
      ${consolidatedFacts.length ? `
        <div style="margin-bottom:14px">
          <div style="font-size:12px;font-weight:600;color:var(--accent);margin-bottom:6px">Объединённые блоки («арки фактов»):</div>
          ${consolidatedFacts.map(f => `
            <div class="item-card">
              <div class="item-top">
                <div>
                  <span class="badge accent">📦 Блок (${(f.folded_fact_ids || []).length})</span>
                  <span class="item-title" style="margin-left:6px">${esc(f.title || f.id)}</span>
                </div>
                <div class="btn-row">
                  <button class="btn sm" ${busy?'disabled':''} onclick='openPcFactModal(${jsAttr(f)})'>✏️ Править блок</button>
                  <button class="btn sm" ${busy?'disabled':''} onclick="fsUnfoldFact('${esc(f.id)}')">↩️ Развернуть исходные</button>
                </div>
              </div>
              <div class="item-body" style="font-size:13px">${esc(f.truth || '')}</div>
              ${(f.anchors || []).length ? `<div class="item-meta"><span>Якоря: ${esc(f.anchors.join(' · '))}</span></div>` : ''}
              <div class="item-meta"><span>Знают правду: ${f.public ? 'все (публично)' : esc(charNamesList(f.known_by || []))}</span></div>
            </div>
          `).join('')}
        </div>
      ` : ''}
      ${archivedFacts.length ? `
        <details ${!consolidatedFacts.length ? 'open' : ''}>
          <summary style="cursor:pointer;font-size:13px;font-weight:600;margin-bottom:8px">Архивные и свёрнутые исходники (${archivedFacts.length})</summary>
          ${archivedFacts.slice(0, 120).map(f => `
            <div class="item-card" style="opacity:0.85">
              <div class="item-top">
                <div>
                  <span class="badge">${f.folded_into ? 'свёрнут в блок' : 'в архиве'}</span>
                  <span class="item-title" style="margin-left:6px">${esc(f.title || f.id)}</span>
                </div>
                ${!f.folded_into ? `<button class="btn sm" ${busy?'disabled':''} onclick="fsUnfoldFact('${esc(f.id)}')">↩️ Вернуть в активные</button>` : `<span style="font-size:11.5px;color:var(--muted)">Разворачивается через свой блок выше</span>`}
              </div>
              ${f.archived_reason ? `<div style="font-size:12px;color:var(--muted);margin-bottom:4px">Причина архивации: ${esc(f.archived_reason)}</div>` : ''}
              <div class="item-body" style="font-size:12.5px">${esc(f.truth || '')}</div>
            </div>
          `).join('')}
        </details>
      ` : '<div class="empty">Объединённых блоков и архивных фактов пока нет.</div>'}
    </div>
  `;
}

function renderFsPoolPicker() {
  const busy = factStudioState.busy;
  const all = window._pcFacts || [];
  const q = (factStudioState.search || '').trim().toLowerCase();
  const fm = factStudioState.filterMode || 'all';
  const visible = all.filter(f => {
    if (fm === 'versions' && !(f.versions || []).length) return false;
    if (fm === 'consolidated' && !f.is_consolidated) return false;
    if (q && !(f.title || '').toLowerCase().includes(q) && !(f.truth || '').toLowerCase().includes(q)) return false;
    return true;
  });
  const selCount = factStudioState.selectedIds.size;

  return `
    <div class="btn-row" style="margin-bottom:10px;flex-wrap:wrap">
      <input type="text" value="${esc(factStudioState.search)}" placeholder="Поиск по фактам (${all.length})…" style="max-width:260px"
        oninput="factStudioState.search=this.value;renderFactStudio(document.getElementById('pcTabBody'))">
      <select style="max-width:200px" onchange="factStudioState.filterMode=this.value;renderFactStudio(document.getElementById('pcTabBody'))">
        <option value="all" ${fm==='all'?'selected':''}>Все активные (${all.length})</option>
        <option value="versions" ${fm==='versions'?'selected':''}>Только с версиями</option>
        <option value="consolidated" ${fm==='consolidated'?'selected':''}>Только блоки</option>
      </select>
      <button class="btn sm" onclick="fsSelectAllVisible()">✓ Выбрать показанные (${visible.length})</button>
      <button class="btn sm" onclick="factStudioState.selectedIds.clear();renderFactStudio(document.getElementById('pcTabBody'))">✕ Снять выбор</button>
    </div>

    <label class="fld">
      <span>Пожелание Картографу (опционально)</span>
      <input type="text" id="fsHintInput" value="${esc(factStudioState.hint)}"
        placeholder="Например: объедини дубли по темам (детство, Волки, Знак, боевые навыки, быт); мелкий разовый шум — в архив"
        oninput="factStudioState.hint=this.value">
    </label>

    <div class="btn-row" style="margin-bottom:12px">
      <button class="btn primary" ${busy?'disabled':''} onclick="fsRunPlan(false)">
        🗺️ Шаг 1: Разобрать выбранные (${selCount || 'все ' + all.length})
      </button>
      ${selCount ? `<button class="btn purple" ${busy?'disabled':''} onclick="fsRunPlan(true)">🗺️ Разобрать вообще все (${all.length})</button>` : ''}
    </div>

    <div style="max-height:380px;overflow:auto;border:1px solid var(--border);border-radius:10px;padding:8px">
      ${visible.map(f => {
        const checked = factStudioState.selectedIds.has(f.id);
        return `
          <label style="display:flex;gap:8px;align-items:flex-start;padding:7px 8px;border-bottom:1px solid var(--border);cursor:pointer">
            <input type="checkbox" style="width:auto;margin-top:3px" ${checked?'checked':''}
              onchange="fsTogglePoolId('${esc(f.id)}', this.checked)">
            <div style="flex:1;min-width:0">
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                ${f.is_consolidated ? `<span class="badge accent">📦 Блок</span>` : ''}
                <span class="badge ${f.public?'ok':'purple'}">${f.public?'публично':'ограничено'}</span>
                <b style="font-size:13px">${esc(f.title || f.id)}</b>
                ${(f.versions||[]).length ? `<span class="badge warn">версий: ${f.versions.length}</span>` : ''}
                <span style="font-size:11.5px;color:var(--muted)">Знают: ${f.public?'все':esc(charNamesList(f.known_by||[]))}</span>
              </div>
              <div style="font-size:12px;color:var(--muted);margin-top:3px">${esc((f.truth || '').slice(0, 220))}${(f.truth||'').length>220?'…':''}</div>
            </div>
          </label>
        `;
      }).join('') || '<div class="empty">Подходящих фактов нет</div>'}
    </div>
  `;
}

function renderFsDraftWorkbench(d) {
  const busy = factStudioState.busy;
  const stage = d.stage || 'planned';
  const plan = d.plan || {};
  const groups = plan.groups || [];
  const prune = plan.prune || [];
  const keep = plan.keep_separate || [];
  const cons = d.consolidated || [];
  const poolById = Object.fromEntries((d.pool_items || []).map(x => [x.id, x]));

  const actionBar = `
    <div class="btn-row" style="margin-bottom:14px;flex-wrap:wrap">
      ${stage === 'planned' ? `
        <button class="btn primary" ${busy?'disabled':''} onclick="fsRunSynthesize()">✍️ Шаг 2: Синтезировать выбранные блоки</button>
      ` : `
        <button class="btn purple" ${busy?'disabled':''} onclick="fsRunAudit()">🔍 Шаг 3: Прогнать аудитора потерь и эпистемики</button>
        <button class="btn primary" ${busy?'disabled':''} onclick="fsApplyDraft()">✅ Применить выбранные изменения в базу</button>
        <button class="btn sm" ${busy?'disabled':''} onclick="fsRunSynthesize()">↻ Пересинтезировать Шаг 2</button>
      `}
      <span style="font-size:12px;color:var(--muted)">
        В пуле: ${(d.pool_ids || []).length} фактов · Групп объединения: ${groups.length} · В архив: ${prune.filter(p=>p.selected!==false).length} · Оставить как есть: ${keep.length}
      </span>
    </div>
  `;

  if (stage === 'planned') {
    const groupedSet = new Set(groups.flatMap(g => g.fact_ids || []));
    const freePool = (d.pool_items || []).filter(it => !groupedSet.has(it.id));
    return `
      ${actionBar}
      <div style="margin-bottom:16px">
        <div class="btn-row" style="justify-content:space-between;margin-bottom:8px">
          <h4 style="margin:0">🗂️ Группы объединения (${groups.length})</h4>
          ${freePool.length >= 2 ? `<button class="btn sm" onclick="fsCreateCustomPlanGroup()">+ Собрать свою группу</button>` : ''}
        </div>
        ${groups.map(g => `
          <div class="item-card">
            <div class="item-top">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex-wrap:wrap">
                <input type="checkbox" style="width:auto" ${g.selected!==false?'checked':''}
                  onchange="fsTogglePlanGroup('${esc(g.group_id)}', this.checked)">
                <span class="item-title">${esc(g.title)}</span>
                <span class="badge accent">${(g.fact_ids||[]).length} факт.</span>
                ${g.mixed_knowers ? `<span class="badge warn" title="У фактов разные known_by: синтезатор сохранит общее ядро и разнесёт частичное знание по версиям">⚠️ Разные круги знания</span>` : ''}
              </label>
              <button class="btn sm" onclick="fsRenamePlanGroup('${esc(g.group_id)}')">✏️ Название</button>
            </div>
            ${g.rationale ? `<div style="font-size:12.5px;color:var(--muted);margin-bottom:6px">${esc(g.rationale)}</div>` : ''}
            <div style="font-size:12px;color:var(--muted);margin-bottom:8px">
              Общие знающие: <b>${g.all_public ? 'все (публично)' : esc(charNamesList(g.common_knowers||[]))}</b>
              ${g.mixed_knowers ? ` · Всего затрагивает: ${esc(charNamesList(g.union_knowers||[]))}` : ''}
            </div>
            <div style="display:flex;flex-direction:column;gap:4px">
              ${(g.fact_ids || []).map(fid => {
                const f = poolById[fid] || { title: fid, truth: '', known_by: [] };
                return `<div style="display:flex;justify-content:space-between;gap:8px;padding:5px 8px;background:var(--bg);border-radius:6px;font-size:12.5px">
                  <div>
                    <b>${esc(f.title)}</b>
                    <span style="color:var(--muted);margin-left:6px">(${f.public?'публично':esc(charNamesList(f.known_by||[]))})</span>
                    <div style="color:var(--muted);font-size:11.5px;margin-top:2px">${esc((f.truth||'').slice(0,180))}${(f.truth||'').length>180?'…':''}</div>
                  </div>
                  <button class="btn sm" title="Убрать из группы и оставить отдельным фактом" onclick="fsRemoveFromPlanGroup('${esc(g.group_id)}','${esc(fid)}')">✕</button>
                </div>`;
              }).join('')}
            </div>
            ${freePool.length ? `
              <div class="btn-row" style="margin-top:8px">
                <select id="fsAdd_${esc(g.group_id)}" style="max-width:340px;font-size:12px">
                  <option value="">+ Добавить свободный факт в эту группу…</option>
                  ${freePool.map(fp => `<option value="${esc(fp.id)}">${esc(fp.title)} (${fp.public?'публично':esc(charNamesList(fp.known_by||[]))})</option>`).join('')}
                </select>
                <button class="btn sm" onclick="fsAddToPlanGroup('${esc(g.group_id)}')">Добавить</button>
              </div>
            ` : ''}
          </div>
        `).join('') || '<div class="empty">Картограф не нашёл групп для объединения.</div>'}
      </div>

      ${renderFsPruneSection(prune, poolById, false)}

      ${keep.length ? `
        <details style="margin-top:12px">
          <summary style="cursor:pointer;font-size:13px;font-weight:600">✓ Оставить отдельно без изменений (${keep.length})</summary>
          <div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:6px">
            ${keep.map(k => `<span class="badge" title="${esc(k.reason||'')}">${esc(k.title || k.fact_id)}</span>`).join('')}
          </div>
        </details>
      ` : ''}
    `;
  }

  // Synthesized or Audited stage
  return `
    ${actionBar}
    <div style="margin-bottom:16px">
      <h4 style="margin:0 0 8px">✨ Синтезированные блоки фактов (${cons.length})</h4>
      ${cons.map(c => {
        const a = c.audit || null;
        const vBadge = a
          ? (a.verdict === 'ok' ? '<span class="badge ok">✅ Аудитор: чисто</span>'
            : a.verdict === 'fix_needed' ? '<span class="badge danger">🛠️ Аудитор: нужна правка</span>'
            : '<span class="badge warn">⚠️ Аудитор: замечания</span>')
          : '';
        return `
          <div class="item-card">
            <div class="item-top">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex-wrap:wrap">
                <input type="checkbox" style="width:auto" ${c.selected!==false?'checked':''}
                  onchange="fsToggleConsGroup('${esc(c.group_id)}', this.checked)">
                <span class="badge accent">📦 ${(c.fact_ids||[]).length} → 1</span>
                <span class="item-title">${esc(c.title)}</span>
                <span class="badge ${c.public?'ok':'purple'}">${c.public?'публично':'ограничено'}</span>
                ${vBadge}
              </label>
              <button class="btn sm" onclick="fsOpenEditConsModal('${esc(c.group_id)}')">✏️ Править</button>
            </div>
            <div class="item-body" style="font-size:13px;margin-top:6px">${esc(c.truth || '')}</div>
            ${(c.anchors || []).length ? `<div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap">${c.anchors.map(an => `<span class="badge">⚓ ${esc(an)}</span>`).join('')}</div>` : ''}
            <div class="item-meta" style="margin-top:6px">
              <span>Правду знают: <b>${c.public ? 'все (публично)' : esc(charNamesList(c.known_by || []))}</b></span>
            </div>
            ${(c.uncovered_knowers || []).length ? `
              <div class="notice warn" style="margin-top:6px;font-size:12px">
                ⚠️ В исходных фактах знали, но не попали ни в правду, ни в версии: <b>${esc(charNamesList(c.uncovered_knowers))}</b> — прогони Шаг 3 (Аудитор) или поправь вручную.
              </div>
            ` : ''}
            ${(c.versions || []).length ? `
              <div style="margin-top:8px;padding-top:6px;border-top:1px solid var(--border)">
                <div style="font-size:11.5px;color:var(--warn);font-weight:600;margin-bottom:4px">Версии / частичное знание:</div>
                ${c.versions.map(v => `<div style="font-size:12.5px;margin-bottom:3px"><span class="badge warn">${esc(v.kind||'half')}</span> <b>${esc(charNamesList(v.heard_by||[]))}:</b> ${esc(v.text||'')}</div>`).join('')}
              </div>
            ` : ''}
            ${a ? `
              <div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--bg);border:1px solid var(--border);font-size:12.5px">
                <div><b>Аудитор:</b> ${esc(a.note || 'Проверено.')}</div>
                ${(a.missing_details||[]).length ? `<div style="color:var(--warn);margin-top:4px"><b>Упущенные детали:</b> ${esc(a.missing_details.join('; '))}</div>` : ''}
                ${(a.epistemic_issues||[]).length ? `<div style="color:var(--danger);margin-top:4px"><b>Эпистемика:</b> ${esc(a.epistemic_issues.join('; '))}</div>` : ''}
                ${(a.suggested_truth || (a.suggested_known_by||[]).length || (a.suggested_versions||[]).length) && !a.applied ? `
                  <div style="margin-top:6px">
                    <button class="btn sm primary" onclick="fsApplyAudit('group','${esc(c.group_id)}')">✨ Применить правку аудитора</button>
                  </div>
                ` : ''}
              </div>
            ` : ''}
            <details style="margin-top:6px">
              <summary style="cursor:pointer;font-size:11.5px;color:var(--muted)">Показать исходные факты (${(c.fact_ids||[]).length})</summary>
              ${(c.fact_ids||[]).map(fid => {
                const f = poolById[fid] || { title: fid, truth: '' };
                return `<div style="font-size:12px;margin-top:4px;padding:4px 6px;border-left:2px solid var(--border)"><b>${esc(f.title)}</b> (${esc(charNamesList(f.known_by||[]))}): ${esc(f.truth||'')}</div>`;
              }).join('')}
            </details>
          </div>
        `;
      }).join('') || '<div class="empty">Нет объединённых блоков (будут применены только выбранные переносы в архив).</div>'}
    </div>

    ${renderFsPruneSection(prune, poolById, true)}
  `;
}

function renderFsPruneSection(prune, poolById, showAudit) {
  if (!prune || !prune.length) return '';
  return `
    <div style="margin-top:14px">
      <h4 style="margin:0 0 8px">🧹 Кандидаты на перенос в архив (${prune.length})</h4>
      ${prune.map(p => {
        const f = poolById[p.fact_id] || { title: p.title || p.fact_id, truth: '', known_by: [] };
        const a = showAudit ? p.audit : null;
        const badge = a
          ? (a.verdict === 'keep_recommended' ? '<span class="badge danger">🛡️ Аудитор советует ОСТАВИТЬ</span>'
            : a.verdict === 'warn' ? '<span class="badge warn">⚠️ Спорно</span>'
            : '<span class="badge ok">✅ Безопасно в архив</span>')
          : '';
        return `
          <div class="item-card">
            <div class="item-top">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex-wrap:wrap">
                <input type="checkbox" style="width:auto" ${p.selected!==false?'checked':''}
                  onchange="fsTogglePrune('${esc(p.fact_id)}', this.checked)">
                <span class="item-title">${esc(f.title)}</span>
                <span style="font-size:11.5px;color:var(--muted)">(${f.public?'публично':esc(charNamesList(f.known_by||[]))})</span>
                ${badge}
              </label>
              ${a && a.verdict === 'keep_recommended' && p.selected !== false ? `
                <button class="btn sm primary" onclick="fsApplyAudit('prune','${esc(p.fact_id)}')">↩️ Оставить факт</button>
              ` : ''}
            </div>
            <div style="font-size:12px;color:var(--muted);margin-top:3px">Причина: ${esc(p.reason || '')}</div>
            <div style="font-size:12px;margin-top:3px">${esc((f.truth||'').slice(0,240))}${(f.truth||'').length>240?'…':''}</div>
            ${a && a.note ? `<div style="font-size:12px;color:var(--accent);margin-top:4px"><b>Аудитор:</b> ${esc(a.note)}</div>` : ''}
          </div>
        `;
      }).join('')}
    </div>
  `;
}

function fsTogglePoolId(id, on) {
  if (on) factStudioState.selectedIds.add(id);
  else factStudioState.selectedIds.delete(id);
  renderFactStudio(document.getElementById('pcTabBody'));
}

function fsSelectAllVisible() {
  const q = (factStudioState.search || '').trim().toLowerCase();
  const fm = factStudioState.filterMode || 'all';
  for (const f of (window._pcFacts || [])) {
    if (fm === 'versions' && !(f.versions || []).length) continue;
    if (fm === 'consolidated' && !f.is_consolidated) continue;
    if (q && !(f.title || '').toLowerCase().includes(q) && !(f.truth || '').toLowerCase().includes(q)) continue;
    factStudioState.selectedIds.add(f.id);
  }
  renderFactStudio(document.getElementById('pcTabBody'));
}

async function fsRunPlan(forceAll) {
  const ids = forceAll ? [] : [...factStudioState.selectedIds];
  factStudioState.busy = 'Шаг 1: Картограф разбирает факты и ищет дубли';
  renderFactStudio(document.getElementById('pcTabBody'));
  try {
    const r = await apiPost('/panel/api/fact-studio/plan', {
      fact_ids: ids,
      hint: factStudioState.hint || '',
    });
    factStudioState.activeJobId = r.draft.job_id;
    factStudioState.draft = r.draft;
    toast(`План готов: ${(r.draft.plan.groups||[]).length} групп, ${(r.draft.plan.prune||[]).length} в архив`);
  } catch (e) { toast(e.message, true); }
  finally {
    factStudioState.busy = '';
    renderFactStudio(document.getElementById('pcTabBody'));
  }
}

async function fsTogglePlanGroup(gid, on) {
  const d = factStudioState.draft;
  if (!d) return;
  const groups = (d.plan.groups || []).map(g => g.group_id === gid ? { ...g, selected: on } : g);
  try {
    const r = await apiPost('/panel/api/fact-studio/plan/update', { job_id: d.job_id, groups });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsRemoveFromPlanGroup(gid, fid) {
  const d = factStudioState.draft;
  if (!d) return;
  const groups = (d.plan.groups || []).map(g =>
    g.group_id === gid ? { ...g, fact_ids: (g.fact_ids || []).filter(x => x !== fid) } : g
  );
  try {
    const r = await apiPost('/panel/api/fact-studio/plan/update', { job_id: d.job_id, groups });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsTogglePrune(fid, on) {
  const d = factStudioState.draft;
  if (!d) return;
  try {
    const r = await apiPost('/panel/api/fact-studio/prune/update', { job_id: d.job_id, fact_id: fid, selected: on });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsRunSynthesize() {
  const d = factStudioState.draft;
  if (!d) return;
  factStudioState.busy = 'Шаг 2: Синтезатор собирает тематические блоки с якорями и версиями';
  renderFactStudio(document.getElementById('pcTabBody'));
  try {
    const r = await apiPost('/panel/api/fact-studio/synthesize', { job_id: d.job_id });
    factStudioState.draft = r.draft;
    toast(`Синтезировано блоков: ${(r.draft.consolidated||[]).length}`);
  } catch (e) { toast(e.message, true); }
  finally {
    factStudioState.busy = '';
    renderFactStudio(document.getElementById('pcTabBody'));
  }
}

async function fsRunAudit() {
  const d = factStudioState.draft;
  if (!d) return;
  factStudioState.busy = 'Шаг 3: Независимый аудитор проверяет потери деталей и эпистемику';
  renderFactStudio(document.getElementById('pcTabBody'));
  try {
    const r = await apiPost('/panel/api/fact-studio/audit', { job_id: d.job_id });
    factStudioState.draft = r.draft;
    toast('Аудит завершён — смотри вердикты по каждому блоку и архиву');
  } catch (e) { toast(e.message, true); }
  finally {
    factStudioState.busy = '';
    renderFactStudio(document.getElementById('pcTabBody'));
  }
}

async function fsToggleConsGroup(gid, on) {
  const d = factStudioState.draft;
  if (!d) return;
  try {
    const r = await apiPost('/panel/api/fact-studio/group/update', { job_id: d.job_id, group_id: gid, selected: on });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsRenamePlanGroup(gid) {
  const d = factStudioState.draft;
  if (!d) return;
  const g = (d.plan.groups || []).find(x => x.group_id === gid);
  if (!g) return;
  const nextTitle = prompt('Новое название группы:', g.title || '');
  if (!nextTitle || !nextTitle.trim()) return;
  const groups = (d.plan.groups || []).map(x => x.group_id === gid ? { ...x, title: nextTitle.trim() } : x);
  try {
    const r = await apiPost('/panel/api/fact-studio/plan/update', { job_id: d.job_id, groups });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsAddToPlanGroup(gid) {
  const d = factStudioState.draft;
  const sel = document.getElementById('fsAdd_' + gid);
  const fid = sel ? sel.value : '';
  if (!d || !fid) return;
  const groups = (d.plan.groups || []).map(x =>
    x.group_id === gid ? { ...x, fact_ids: [...(x.fact_ids || []), fid] } : x
  );
  const prune = (d.plan.prune || []).filter(p => p.fact_id !== fid);
  try {
    const r = await apiPost('/panel/api/fact-studio/plan/update', { job_id: d.job_id, groups, prune });
    factStudioState.draft = r.draft;
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

function fsCreateCustomPlanGroup() {
  const d = factStudioState.draft;
  if (!d) return;
  const groupedSet = new Set((d.plan.groups || []).flatMap(g => g.fact_ids || []));
  const freePool = (d.pool_items || []).filter(it => !groupedSet.has(it.id));
  openModal(`
    <div class="card-head"><h3>Новая группа объединения</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название группы</span><input type="text" id="fsNewGrpTitle" placeholder="Например: Боевые навыки и шрамы"></label>
    <div style="font-size:12px;color:var(--muted);margin-bottom:6px">Выбери минимум 2 факта:</div>
    <div style="max-height:260px;overflow:auto;border:1px solid var(--border);border-radius:8px;padding:6px;margin-bottom:12px">
      ${freePool.map(f => `
        <label style="display:flex;gap:8px;padding:5px 4px;border-bottom:1px solid var(--border);cursor:pointer;font-size:12.5px">
          <input type="checkbox" class="fsNewGrpChk" value="${esc(f.id)}" style="width:auto">
          <span><b>${esc(f.title)}</b> <span style="color:var(--muted)">(${f.public?'публично':esc(charNamesList(f.known_by||[]))})</span></span>
        </label>
      `).join('')}
    </div>
    <div class="btn-row"><button class="btn primary" onclick="fsSaveCustomPlanGroup()">Создать группу</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}

async function fsSaveCustomPlanGroup() {
  const d = factStudioState.draft;
  if (!d) return;
  const title = (document.getElementById('fsNewGrpTitle')?.value || '').trim() || 'Новая группа';
  const fids = [...document.querySelectorAll('.fsNewGrpChk:checked')].map(el => el.value);
  if (fids.length < 2) { toast('Выбери минимум 2 факта', true); return; }
  const groups = [...(d.plan.groups || []), { group_id: 'fg_custom_' + Date.now(), title, rationale: 'Собрано вручную', fact_ids: fids, selected: true }];
  const pickedSet = new Set(fids);
  const prune = (d.plan.prune || []).filter(p => !pickedSet.has(p.fact_id));
  try {
    const r = await apiPost('/panel/api/fact-studio/plan/update', { job_id: d.job_id, groups, prune });
    factStudioState.draft = r.draft;
    closeModal();
    toast('Группа добавлена в план');
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

function fsOpenEditConsModal(gid) {
  const d = factStudioState.draft;
  const c = d && (d.consolidated || []).find(x => x.group_id === gid);
  if (!c) return;
  _pcFactVersDraft = (c.versions || []).map(v => ({
    kind: v.kind || 'half',
    text: v.text || '',
    heard_by: [...(v.heard_by || [])],
  }));
  openModal(`
    <div class="card-head"><h3>Править объединённый блок</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название блока</span><input type="text" id="fsEdTitle" value="${esc(c.title || '')}"></label>
    <label class="fld"><span>Правда (синтез)</span><textarea id="fsEdTruth" style="min-height:110px">${esc(c.truth || '')}</textarea></label>
    <label class="fld"><span>Якоря (через перенос строки)</span><textarea id="fsEdAnchors" style="min-height:70px">${esc((c.anchors || []).join('\n'))}</textarea></label>
    <label style="display:flex;align-items:center;gap:8px;margin-bottom:10px;cursor:pointer"><input type="checkbox" id="fsEdPub" style="width:auto" ${c.public?'checked':''}><span>Публичный блок (известен всем)</span></label>
    <label class="fld"><span>Кто знает полную правду</span>${charPickerHtml('fsEdWho', { multi: true, selected: c.known_by || [] })}</label>
    <div style="margin:10px 0 12px">
      <div class="btn-row" style="justify-content:space-between;margin-bottom:6px">
        <span style="font-size:12.5px;font-weight:600">Версии и частичное знание</span>
        <button class="btn sm" type="button" onclick="_addFactVersionRow('fsEdVersBox','fsEdVerWho')">+ Добавить версию</button>
      </div>
      <div id="fsEdVersBox"></div>
    </div>
    <div class="btn-row">
      <button class="btn primary" onclick="fsSaveEditCons('${esc(gid)}')">💾 Сохранить</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  mountCharPicker('fsEdWho');
  _renderFactVersionsEditor('fsEdVersBox', 'fsEdVerWho');
}

async function fsSaveEditCons(gid) {
  const d = factStudioState.draft;
  if (!d) return;
  try {
    const anchors = document.getElementById('fsEdAnchors').value.split('\n').map(s => s.trim()).filter(Boolean);
    const versions = _syncFactVersionsFromPickers('fsEdVerWho');
    const r = await apiPost('/panel/api/fact-studio/group/update', {
      job_id: d.job_id,
      group_id: gid,
      title: document.getElementById('fsEdTitle').value,
      truth: document.getElementById('fsEdTruth').value,
      anchors,
      public: document.getElementById('fsEdPub').checked,
      known_by: cpVal('fsEdWho'),
      versions,
    });
    factStudioState.draft = r.draft;
    closeModal();
    toast('Блок обновлён');
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsApplyAudit(targetType, targetId) {
  const d = factStudioState.draft;
  if (!d) return;
  try {
    const r = await apiPost('/panel/api/fact-studio/audit/apply', {
      job_id: d.job_id,
      target_type: targetType,
      target_id: targetId,
    });
    factStudioState.draft = r.draft;
    toast('Правка аудитора применена');
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsApplyDraft() {
  const d = factStudioState.draft;
  if (!d) return;
  factStudioState.busy = 'Применяю изменения в базу';
  renderFactStudio(document.getElementById('pcTabBody'));
  try {
    const r = await apiPost('/panel/api/fact-studio/apply', {
      job_id: d.job_id,
      expected_commit: factStudioState.commitId,
    });
    factStudioState.activeJobId = '';
    factStudioState.draft = null;
    factStudioState.selectedIds.clear();
    toast(`Применено (точка #${r.commit_id}): создано блоков ${(r.created_fact_ids||[]).length}, свернуто/архивировано ${(r.archived_fact_ids||[]).length}`);
    updateTopbar();
  } catch (e) { toast(e.message, true); }
  finally {
    factStudioState.busy = '';
    renderFactStudio(document.getElementById('pcTabBody'));
  }
}

async function fsDiscardDraft() {
  const d = factStudioState.draft;
  if (!d) return;
  try {
    await apiPost('/panel/api/fact-studio/discard', { job_id: d.job_id });
    factStudioState.activeJobId = '';
    factStudioState.draft = null;
    toast('Черновик отброшен');
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}

async function fsUnfoldFact(fid) {
  try {
    const r = await apiPost('/panel/api/fact-studio/unfold', { fact_id: fid });
    toast(`Развёрнуто (точка #${r.commit_id}): восстановлено ${(r.restored_ids||[]).length} факт.`);
    updateTopbar();
    renderFactStudio(document.getElementById('pcTabBody'));
  } catch (e) { toast(e.message, true); }
}
