window._callDetailData = null;
window._callDetailTab = 'sent';
window._callDetailJsonStore = {};

function renderExpandableJson(key, fullStr, limit, extraStyle = '') {
  const txt = String(fullStr || '');
  window._callDetailJsonStore[key] = txt;
  const totalFmt = txt.length.toLocaleString('ru-RU');
  if (txt.length <= limit) {
    return `
      <div class="btn-row" style="margin:6px 0;align-items:center">
        <span style="font-size:11.5px;color:var(--muted)">Весь JSON (${totalFmt} симв.)</span>
        <button class="btn sm" type="button" onclick="copyCallDetailJson('${key}')">📋 Скопировать JSON</button>
      </div>
      <div class="pre-box" id="cdJson_${key}" style="${extraStyle}">${esc(txt)}</div>
    `;
  }
  const shownFmt = limit.toLocaleString('ru-RU');
  return `
    <div class="btn-row" style="margin:6px 0;align-items:center;flex-wrap:wrap">
      <span id="cdJsonMeta_${key}" style="font-size:11.5px;color:var(--warn)">Показано ${shownFmt} из ${totalFmt} симв.</span>
      <button class="btn sm primary" type="button" onclick="expandCallDetailJson('${key}', this)">Показать весь JSON</button>
      <button class="btn sm" type="button" onclick="copyCallDetailJson('${key}')">📋 Скопировать JSON</button>
    </div>
    <div class="pre-box" id="cdJson_${key}" style="${extraStyle}">${esc(txt.slice(0, limit))}</div>
  `;
}

function expandCallDetailJson(key, btn) {
  const full = window._callDetailJsonStore[key] || '';
  const box = document.getElementById('cdJson_' + key);
  if (box) box.textContent = full;
  const meta = document.getElementById('cdJsonMeta_' + key);
  if (meta) {
    meta.style.color = 'var(--ok)';
    meta.textContent = `Показан весь JSON (${full.length.toLocaleString('ru-RU')} симв.)`;
  }
  if (btn && btn.remove) btn.remove();
}

async function copyCallDetailJson(key) {
  const full = window._callDetailJsonStore[key] || '';
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(full);
    } else {
      const ta = document.createElement('textarea');
      ta.value = full;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast('JSON скопирован');
  } catch (e) {
    toast('Не удалось скопировать JSON: ' + e.message, true);
  }
}

async function openCallDetailModal(callId) {
  openModal(`<div class="card-head"><h3>Детали вызова ${esc(callId)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div><div class="empty">Загрузка…</div>`, true);
  try {
    const d = await apiGet('/panel/api/call/detail?id=' + encodeURIComponent(callId));
    window._callDetailData = d;
    window._callDetailTab = 'sent';
    drawCallDetailModal();
  } catch (e) { toast(e.message, true); closeModal(); }
}

function drawCallDetailModal() {
  const d = window._callDetailData;
  if (!d) return;
  const tab = window._callDetailTab || 'sent';
  const tr = d.trace || {};
  const sw = tr.sent_to_writer || null;

  let bodyHtml = '';
  if (tab === 'sent') {
    if (sw) {
      const adj = sw.adjudication || null;
      const ar = (adj && adj.air_resolution) || null;
      bodyHtml = `
        <div class="item-meta" style="margin-bottom:10px">
          <span>Режим: <b>${sw.prose_mode ? 'Проза (Арбитр → Писатель → Клерк)' : 'Прямой JSON'}</b></span>
          <span>Контекст: <b>${tr.total_chars || 0}/${tr.max_chars || 0}</b> симв.</span>
          <span>Эпизодов: <b>${tr.episodes_selected ?? 0}</b></span>
          <span>В фокусе: <b>${esc(charNamesList(tr.spotlight_focused || []))}</b></span>
          ${(tr.mentioned_offscene || []).length ? `<span>Упомянуты вне сцены: <b>${esc(charNamesList(tr.mentioned_offscene))}</b></span>` : ''}
          ${(tr.history_epistemics && ((tr.history_epistemics.newcomers || []).length || tr.history_epistemics.trimmed_count)) ? `<span>Эпистемика истории (${esc(tr.history_epistemics.mode)}): <b>отрезано ${tr.history_epistemics.trimmed_count || 0} х., новички: ${esc(charNamesList(tr.history_epistemics.newcomers || []))}</b></span>` : ''}
        </div>
        ${traceBudget(tr)}
        ${tracePreflight(tr)}
        ${tr.address_block ? `<details class="item-card"><summary>Обращения к герою · начало системного сообщения</summary><div class="pre-box">${esc(tr.address_block)}</div></details>` : ''}
        ${traceXray(tr)}
        ${loreTrace(tr)}
        ${keepsakeTrace(tr)}
        ${storyTrace(tr)}
        ${sw.player_action ? `<div class="item-card"><div style="font-size:11.5px;color:var(--muted);font-weight:600;margin-bottom:4px">Действие игрока</div><div class="item-body">${esc(sw.player_action)}</div></div>` : ''}
        ${adj ? `
          <div class="item-card" style="border-color:var(--purple)">
            <div style="font-size:12px;color:var(--purple);font-weight:600;margin-bottom:6px">🎲 Вердикт слепого арбитра (ушло писателю)</div>
            <div style="font-size:13px;margin-bottom:6px">
              <span class="badge accent">${esc(adj.plausibility || '—')}</span>
              ${ar && ar.final_roll !== undefined ? `<span class="badge ok">Итог: ${ar.final_roll} (${esc(ar.final_roll_outcome || '')})</span>` : `<span class="badge">${esc(adj.outcome || '')}</span>`}
              <span style="margin-left:6px">${esc(adj.summary || '')}</span>
            </div>
            ${ar && ar.plausibility === 'roll_check' ? `
              <div style="font-size:12.5px;line-height:1.55;color:var(--text)">
                ${ar.physical_plausibility !== undefined ? `<div>• <b>Физическая выполнимость (${ar.physical_plausibility >= 0 ? '+' : ''}${ar.physical_plausibility}):</b> ${esc(ar.physical_plausibility_reason || '')}</div>` : ''}
                ${ar.likelihood_of_success !== undefined ? `<div>• <b>Шанс успеха (${ar.likelihood_of_success >= 0 ? '+' : ''}${ar.likelihood_of_success}):</b> ${esc(ar.likelihood_of_success_reason || '')}</div>` : ''}
                ${ar.free_form !== undefined ? `<div>• <b>${esc(ar.free_form_name || 'Фактор')} (${ar.free_form >= 0 ? '+' : ''}${ar.free_form}):</b> ${esc(ar.free_form_reason || '')}</div>` : ''}
                ${ar.ability_mod ? `<div>• <b>Способность (${esc(ar.ability || '')}):</b> ${ar.ability_mod >= 0 ? '+' : ''}${ar.ability_mod}</div>` : ''}
                ${ar.target_modifier ? `<div>• <b>Цель (${esc(ar.target_entity || '')}):</b> ${ar.target_modifier >= 0 ? '+' : ''}${ar.target_modifier}</div>` : ''}
                ${ar.attr_roll_outcome ? `<div style="color:var(--muted);margin-top:4px">Характеристика: <b>${esc(ar.attr_roll_outcome)}</b> · Навык: <b>${esc(ar.skill_roll_outcome)}</b> → Итог: <b>${esc(ar.final_roll_outcome)}</b></div>` : ''}
              </div>` : ''}
            ${adj.selected_stake ? `<div style="font-size:12px;color:var(--warn);margin-top:6px"><b>Ставка выбранного исхода:</b> ${esc(adj.selected_stake)}</div>` : ''}
          </div>` : ''}
        <div style="font-size:12px;font-weight:600;color:var(--accent);margin:10px 0 4px">Динамический блок хода (время, ансамбль, биты, состояния NPC, эпизоды, слухи):</div>
        <div class="pre-box" style="margin-bottom:10px">${esc(sw.turn_block || '(пусто)')}</div>
        <div style="font-size:12px;font-weight:600;color:var(--ok);margin:10px 0 4px">Стабильный блок (протагонист, досье, авторские основы, убеждения):</div>
        <div class="pre-box" style="margin-bottom:10px">${esc(sw.stable_block || '(пусто)')}</div>
        <details style="margin-bottom:8px">
          <summary style="cursor:pointer;font-size:12.5px;color:var(--accent)">Показать системный промпт писателя (system)</summary>
          <div class="pre-box" style="margin-top:6px">${esc(sw.system_prompt || '')}</div>
        </details>
        <details>
          <summary style="cursor:pointer;font-size:12.5px;color:var(--muted)">Показать полный массив messages, ушедший в LLM</summary>
          ${renderExpandableJson('messages_sent', JSON.stringify(sw.messages_sent || [], null, 2), 30000, 'margin-top:6px')}
        </details>
      `;
    } else {
      bodyHtml = `<div class="empty">Этот ход был сыгран до сохранения снимка <code>sent_to_writer</code>. Начиная со следующего хода здесь будут видны все блоки, ушедшие ведущему (арбитр, биты, досье, эпизоды, system-промпт).</div>`;
    }
  } else if (tab === 'resp') {
    const respStr = typeof d.response === 'string' ? d.response : JSON.stringify(d.response || {}, null, 2);
    let parsedContent = null;
    try {
      const rawC = d.response && d.response.choices && d.response.choices[0] && d.response.choices[0].message && d.response.choices[0].message.content;
      if (typeof rawC === 'string') parsedContent = JSON.parse(rawC);
    } catch (e) {}
    bodyHtml = `
      ${parsedContent && parsedContent.story ? `<div class="item-card"><div style="font-size:12px;color:var(--muted);font-weight:600;margin-bottom:4px">Текст сцены (story)</div><div class="item-body">${esc(parsedContent.story)}</div></div>` : ''}
      ${parsedContent && parsedContent.resolution ? `<div class="item-card"><div style="font-size:12px;color:var(--muted);font-weight:600;margin-bottom:4px">Итог resolution для AIR</div><div class="pre-box" style="max-height:180px">${esc(JSON.stringify(parsedContent.resolution, null, 2))}</div></div>` : ''}
      <details><summary style="cursor:pointer;font-size:12.5px;color:var(--muted)">Полный JSON ответа</summary>${renderExpandableJson('response', respStr, 14000, 'margin-top:6px')}</details>
    `;
  } else {
    const reqStr = typeof d.request === 'string' ? d.request : JSON.stringify(d.request || {}, null, 2);
    bodyHtml = renderExpandableJson('request', reqStr, 24000, 'max-height:420px');
  }

  openModal(`
    <div class="card-head">
      <h3>Ход #${d.seq ?? '—'} · <span class="badge ${d.status==='ok'?'ok':'bad'}">${esc(d.status)}</span></h3>
      ${sw ? `<button class="btn sm" onclick="openTraceDiff(window._callDetailData.id)">Сравнить с родителем</button>` : ''}
      <button class="btn sm" onclick="closeModal()">✕</button>
    </div>
    ${d.error ? `<div class="item-card" style="border-color:var(--bad);color:var(--bad)">Ошибка: ${esc(d.error)}</div>` : ''}
    <div class="subtabs" style="margin-bottom:12px">
      <button class="subtab ${tab==='sent'?'active':''}" onclick="window._callDetailTab='sent';drawCallDetailModal()">📤 Что ушло ведущему</button>
      <button class="subtab ${tab==='resp'?'active':''}" onclick="window._callDetailTab='resp';drawCallDetailModal()">📥 Что вернул ведущий</button>
      <button class="subtab ${tab==='raw'?'active':''}" onclick="window._callDetailTab='raw';drawCallDetailModal()">🎮 Сырой запрос AIR</button>
    </div>
    ${bodyHtml}
  `, true);
}
