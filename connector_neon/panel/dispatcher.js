/* ===================== 9. DISPATCHER (ALL OUTGOING LLM CALLS, ROLES, TOKENS, USD PRICING) ===================== */
const ROLE_BADGE_RU = {
  writer: ['✍️ Писатель', 'accent'],
  fallback: ['🛟 Запасной', 'warn'],
  arbiter: ['⚖️ Арбитр', 'purple'],
  clerk: ['📋 Клерк', ''],
  director: ['🎬 Режиссёр', 'ok'],
  corrector: ['📖 Корректор', 'ok'],
  screenwriter: ['🗺️ Сценарист', 'purple'],
  review: ['📝 Разбор', 'warn'],
  selector: ['🔎 Подборщик', 'accent'],
  utility: ['🔧 Служебный', ''],
};

async function renderDispatcherView(app) {
  const data = await apiGet('/panel/api/dispatcher?limit=100');
  const t = data.totals || {};
  const byRole = data.by_role || {};
  const wc = data.writer_cache || {};
  window._dispItems = data.items || [];

  app.innerHTML = `
    <div class="stats-grid">
      <div class="stat-card" title="Средняя доля прочитанных из кэша токенов за последние 20 успешных ходов. Учитываются только ответы с метрикой.">
        <div class="stat-num">${wc.cache_hit_pct == null ? '—' : wc.cache_hit_pct+'%'}</div>
        <div class="stat-lbl">Кэш Писателя · данные за ${wc.reported || 0} из ${wc.turns || 0} ходов</div>
      </div>
      <div class="stat-card"><div class="stat-num">${t.calls ?? 0}</div><div class="stat-lbl">Запросов (посл. 100)</div></div>
      <div class="stat-card"><div class="stat-num">${(t.prompt_tokens || 0).toLocaleString('ru-RU')}</div><div class="stat-lbl">Prompt-токены</div></div>
      <div class="stat-card"><div class="stat-num">${(t.completion_tokens || 0).toLocaleString('ru-RU')}</div><div class="stat-lbl">Completion-токены</div></div>
      <div class="stat-card"><div class="stat-num" style="color:var(--ok)">$${Number(t.usd || 0).toFixed(4)}</div><div class="stat-lbl">Оценка USD (${t.price_models_loaded || 0} цен)</div></div>
    </div>

    ${Object.keys(byRole).length ? `
      <div class="card" style="padding:12px 16px">
        <div class="btn-row">
          <span style="font-size:12px;color:var(--muted);font-weight:600">По ролям:</span>
          ${Object.entries(byRole).map(([rk, info]) => {
            const [lbl, cls] = ROLE_BADGE_RU[rk] || [rk, ''];
            return `<span class="badge ${cls}" style="cursor:pointer" onclick="document.getElementById('dispRole').value='${esc(rk)}';drawDispatcherTable()">${lbl}: ${info.count} ($${Number(info.usd||0).toFixed(4)})</span>`;
          }).join('')}
        </div>
      </div>
    ` : ''}

    <div class="card">
      <div class="card-head">
        <div class="btn-row">
          <h2 style="margin:0">📊 Все запросы от коннектора</h2>
          <select id="dispRole" style="width:170px" onchange="drawDispatcherTable()">
            <option value="">Все роли</option>
            ${Object.entries(ROLE_BADGE_RU).map(([rk, [lbl]]) => `<option value="${rk}">${lbl}</option>`).join('')}
          </select>
          <select id="dispSt" style="width:130px" onchange="drawDispatcherTable()">
            <option value="">Все статусы</option>
            <option value="ok">Только ok</option>
            <option value="error">Только ошибки</option>
          </select>
          <input type="text" id="dispSearch" placeholder="Модель / назначение…" style="max-width:210px" oninput="drawDispatcherTable()">
        </div>
        <div class="btn-row">
          <button class="btn sm ok" id="btnRefPrice" onclick="refreshOpenRouterPrices()">↻ Обновить цены OpenRouter</button>
          <button class="btn sm" onclick="render()">↻ Обновить</button>
        </div>
      </div>
      <div id="dispTbl" style="overflow-x:auto"></div>
    </div>
  `;
  drawDispatcherTable();
}

function drawDispatcherTable() {
  const q = (document.getElementById('dispSearch')?.value || '').trim().toLowerCase();
  const st = document.getElementById('dispSt')?.value || '';
  const role = document.getElementById('dispRole')?.value || '';
  const list = (window._dispItems || []).filter(it => {
    if (st && it.status !== st) return false;
    if (role && it.role !== role) return false;
    if (q && !(it.model||'').toLowerCase().includes(q) && !(it.route_name||'').toLowerCase().includes(q) && !(it.purpose||'').toLowerCase().includes(q)) return false;
    return true;
  });
  document.getElementById('dispTbl').innerHTML = list.length ? `
    <table class="tbl">
      <thead><tr><th>Время / Ход</th><th>Роль и назначение</th><th>Статус</th><th>Модель / Пресет</th><th>Время</th><th>Токены (in / out)</th><th>USD</th><th></th></tr></thead>
      <tbody>
        ${list.map(it => {
          const [rlbl, rcls] = ROLE_BADGE_RU[it.role] || [it.role || '—', ''];
          const detailBtn = it.source === 'dispatch' && it.dispatch_id
            ? `<button class="btn sm" onclick="openDispatchDetailModal(${it.dispatch_id})">👁 Запрос</button>`
            : (it.call_id ? `<button class="btn sm" onclick="openCallDetailModal('${esc(it.call_id)}')">👁 Ход</button>` : '');
          const turnBtn = it.source === 'dispatch' && it.call_id && it.role === 'writer'
            ? ` <button class="btn sm primary" onclick="openCallDetailModal('${esc(it.call_id)}')">📤 Промпт</button>` : '';
          return `
          <tr>
            <td>
              <div><b>${esc((it.created_at||'').slice(11,19) || '—')}</b></div>
              <div style="font-size:11px;color:var(--muted)">${it.seq ? ('Ход #' + it.seq) : (it.dispatch_id ? ('#' + it.dispatch_id) : '—')}</div>
            </td>
            <td>
              <span class="badge ${rcls}">${rlbl}</span>
              <div style="font-size:12px;color:var(--text);margin-top:3px">${esc(it.purpose || '')}</div>
              ${it.error ? `<div style="font-size:11.5px;color:var(--bad);margin-top:2px">${esc(it.error.slice(0, 120))}</div>` : ''}
            </td>
            <td><span class="badge ${it.status==='ok'?'ok':'bad'}">${esc(it.status)}</span></td>
            <td><div><b>${esc(it.model || '—')}</b></div><div style="font-size:11.5px;color:var(--muted)">${esc(it.route_name || '')} ${it.transport ? ('· ' + esc(it.transport)) : ''}</div></td>
            <td>${it.elapsed != null ? (Number(it.elapsed).toFixed(1) + 'с') : '—'}</td>
            <td>${it.prompt_tokens || 0} / ${it.completion_tokens || 0}
              ${it.cache_hit_pct!=null ? `<div class="badge accent">Кэш ${it.cached_tokens} · ${it.cache_hit_pct}%</div>` : ''}
            </td>
            <td><b>$${Number(it.usd || 0).toFixed(4)}</b></td>
            <td style="white-space:nowrap">${detailBtn}${turnBtn}</td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>
  ` : '<div class="empty">Записей по этому фильтру не найдено</div>';
}

async function openDispatchDetailModal(dispatchId) {
  openModal(`<div class="card-head"><h3>Детали запроса #${dispatchId}</h3><button class="btn sm" onclick="closeModal()">✕</button></div><div class="empty">Загрузка…</div>`, true);
  try {
    const d = await apiGet('/panel/api/dispatch/detail?id=' + dispatchId);
    const [rlbl, rcls] = ROLE_BADGE_RU[d.role] || [d.role, ''];
    const msgs = (d.request && Array.isArray(d.request.messages)) ? d.request.messages : [];
    let respText = '';
    try {
      respText = d.response && d.response.choices && d.response.choices[0] && d.response.choices[0].message && d.response.choices[0].message.content || '';
    } catch (e) {}
    openModal(`
      <div class="card-head">
        <div><span class="badge ${rcls}">${rlbl}</span> <b style="margin-left:6px">${esc(d.purpose || '')}</b> <span class="badge ${d.status==='ok'?'ok':'bad'}" style="margin-left:6px">${esc(d.status)}</span></div>
        <button class="btn sm" onclick="closeModal()">✕</button>
      </div>
      <div class="item-meta" style="margin-bottom:10px">
        <span>Модель: <b>${esc(d.model || '—')}</b> (${esc(d.route_name || '')})</span>
        <span>Время: <b>${d.elapsed != null ? Number(d.elapsed).toFixed(2) + 'с' : '—'}</b></span>
        <span>Токены: <b>${d.prompt_tokens || 0} / ${d.completion_tokens || 0}</b></span>
        ${d.cost_usd ? `<span>Стоимость: <b>$${Number(d.cost_usd).toFixed(5)}</b></span>` : ''}
      </div>
      ${d.error ? `<div class="item-card" style="border-color:var(--bad);color:var(--bad)">Ошибка: ${esc(d.error)}</div>` : ''}
      <div style="font-size:12px;font-weight:600;color:var(--accent);margin:8px 0 4px">📤 Что ушло в модель (${msgs.length} сообщ.):</div>
      ${msgs.map((m, i) => `
        <details ${i === msgs.length - 1 ? 'open' : ''} style="margin-bottom:6px">
          <summary style="cursor:pointer;font-size:12px;color:var(--muted)">[${i}] role=${esc(m.role)} (${String(m.content||'').length} симв.)</summary>
          <div class="pre-box" style="margin-top:4px">${esc(String(m.content || '').slice(0, 18000))}</div>
        </details>`).join('')}
      <div style="font-size:12px;font-weight:600;color:var(--ok);margin:10px 0 4px">📥 Ответ модели:</div>
      <div class="pre-box">${esc(respText || JSON.stringify(d.response || {}, null, 2).slice(0, 14000))}</div>
    `, true);
  } catch (e) { toast(e.message, true); closeModal(); }
}

async function refreshOpenRouterPrices() {
  const btn = document.getElementById('btnRefPrice');
  if (btn) { btn.disabled = true; btn.textContent = 'Загрузка…'; }
  try {
    const r = await apiPost('/panel/api/prices/refresh', {});
    toast('Каталог цен OpenRouter обновлён: ' + r.models + ' моделей');
    render();
  } catch (e) { toast('Ошибка обновления цен: ' + e.message, true); if (btn) { btn.disabled = false; btn.textContent = '↻ Обновить цены OpenRouter'; } }
}
