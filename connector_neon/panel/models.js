/* ===================== 8. MODELS & SETTINGS (ALL 10 ROLES + TIMEOUT/CORRECTOR/SELECTOR) ===================== */
const ALL_ROLES = [
  ['writer', 'Писатель (основная сцена)'],
  ['fallback', 'Запасной писатель (fallback при ошибке/таймауте)'],
  ['arbiter', 'Слепой арбитр (броски и сложность)'],
  ['clerk', 'Клерк (форматирование JSON AIR)'],
  ['director', 'Режиссёр сцены (план и биты)'],
  ['corrector', 'Корректор сцены (биты и npc_state)'],
  ['screenwriter', 'Сценарист (граф узлов и ветки)'],
  ['review', 'Разбор сцены и предложения (2 шага / ✨)'],
  ['selector', 'Подборщик памяти (LLM Selector)'],
  ['utility', 'Служебный (локации и утилиты)'],
];

async function renderModelsView(app) {
  const [data, pacing] = await Promise.all([apiGet('/panel/api/presets'), apiGet('/panel/api/pacing')]);
  const presets = data.presets || {};
  const contract = (pacing && pacing.contract) || {};
  const ego = (pacing && pacing.ego) || {};
  const names = Object.keys(presets);
  const active = data.active || {};

  app.innerHTML = `
    <div class="two-col">
      <div class="card">
        <div class="card-head"><h2>Роли и маршрутизация (10 ролей)</h2><button class="btn primary sm" onclick="saveRoleMappings()">💾 Сохранить</button></div>
        ${ALL_ROLES.map(([rk, rlbl]) => `
          <label class="fld">
            <span>${rlbl}</span>
            <select id="role_${rk}">
              ${rk==='fallback' ? `<option value="" ${!active[rk]?'selected':''}>(Не задан)</option>` : ''}
              ${names.map(n => `<option value="${esc(n)}" ${active[rk]===n?'selected':''}>${esc(n)} (${esc(presets[n].transport)} · ${esc(presets[n].model)})</option>`).join('')}
            </select>
          </label>
        `).join('')}
      </div>

      <div class="card">
        <div class="card-head"><h2>Режимы работы коннектора</h2><button class="btn primary sm" onclick="saveRoleMappings()">💾 Сохранить</button></div>
        <div class="switch-row">
          <div><b>Режим прозы (Арбитр → Писатель → Клерк)</b><div style="font-size:12px;color:var(--muted)">Отделяет механику бросков от художественного текста</div></div>
          <input type="checkbox" id="optProse" style="width:auto" ${data.prose_mode?'checked':''}>
        </div>
        <div class="switch-row">
          <div><b>Spotlight в людных сценах (≥ 5 NPC)</b><div style="font-size:12px;color:var(--muted)">Полные досье собеседникам, фоновым — компактная выжимка</div></div>
          <input type="checkbox" id="optSpot" style="width:auto" ${data.spotlight?'checked':''}>
        </div>
        <div class="switch-row">
          <div><b>Фоновый корректор после хода</b><div style="font-size:12px;color:var(--muted)">Автоматически обновляет биты и состояния NPC</div></div>
          <input type="checkbox" id="optCorrEn" style="width:auto" ${data.corrector_enabled!==false?'checked':''}>
        </div>
        <div class="switch-row">
          <div><b>Фоновый авто-режиссёр (1+ NPC)</b><div style="font-size:12px;color:var(--muted)">Сам собирает лёгкий план и живые конфликты, если у сцены ещё нет битов</div></div>
          <input type="checkbox" id="optAutoDirEn" style="width:auto" ${data.auto_director_enabled!==false?'checked':''}>
        </div>
        <div class="switch-row">
          <div><b>Частота корректора (раз в N ходов)</b><div style="font-size:12px;color:var(--muted)">1 = после каждого хода</div></div>
          <input type="number" id="optCorrN" min="1" max="10" style="width:90px" value="${Number(data.corrector_every_n_turns || 1)}">
        </div>
        <div class="switch-row">
          <div><b>Бюджет контекста Neon (символов)</b><div style="font-size:12px;color:var(--muted)">Лимит для Писателя и Режиссёра на каждый запрос. По умолчанию 80 000 символов.</div></div>
          <input type="number" id="optMaxCtx" min="16000" max="250000" step="4000" style="width:110px" value="${Number(data.max_context_chars || 80000)}">
        </div>
        <div class="switch-row">
          <div><b>Таймаут хода до Fallback (сек)</b><div style="font-size:12px;color:var(--muted)">Ограничение ожидания основного писателя</div></div>
          <input type="number" id="optTout" min="30" max="600" style="width:90px" value="${Number(data.turn_timeout || 180)}">
        </div>
        <div class="switch-row">
          <div><b>LLM Подборщик памяти (Selector)</b><div style="font-size:12px;color:var(--muted)">Один вызов на ход или ручной запуск Режиссёра. До 40 кандидатов и 4 ходов истории. В режиме «Тень» выбор виден в Рентгене без изменения рейтинга.</div></div>
          <select id="optSelMode" style="width:160px">
            <option value="off" ${data.selector_mode==='off'?'selected':''}>Выключен</option>
            <option value="shadow" ${data.selector_mode==='shadow'?'selected':''}>Тень (в лог)</option>
            <option value="live" ${data.selector_mode==='live'?'selected':''}>Активен (live)</option>
          </select>
        </div>
        <div class="switch-row">
          <div><b>Изоляция истории при смене сцены (эпистемика)</b><div style="font-size:12px;color:var(--muted)">Защита от утечки реплик из прошлой комнаты к новым NPC</div></div>
          <select id="optHistIso" style="width:205px">
            <option value="auto" ${(data.history_isolation||'auto')==='auto'?'selected':''}>Авто (обрезка + метки)</option>
            <option value="tag_only" ${data.history_isolation==='tag_only'?'selected':''}>Только метки (без обрезки)</option>
            <option value="off" ${data.history_isolation==='off'?'selected':''}>Выключена (как в AIR)</option>
          </select>
        </div>
        <div class="switch-row">
          <div><b>Пост-аудит ответа</b><div style="font-size:12px;color:var(--muted)">Проверка утечки секретов и правил кампании</div></div>
          <select id="optAudit" style="width:160px">
            <option value="off" ${data.post_audit_mode==='off'?'selected':''}>Выключен</option>
            <option value="background" ${data.post_audit_mode==='background'?'selected':''}>Фоновый отчёт</option>
            <option value="repair" ${data.post_audit_mode==='repair'?'selected':''}>Авто-ремонт</option>
          </select>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>Контракт кампании и Эго рассказчика</h2>
        <button class="btn primary sm" onclick="savePacing()">💾 Сохранить темп и контракт</button>
      </div>
      <div class="two-col">
        <div>
          <label class="fld"><span>Летальность</span><select id="ctLeth"><option value="forgiving" ${contract.lethality==='forgiving'?'selected':''}>Мягкая</option><option value="grounded" ${contract.lethality==='grounded'?'selected':''}>Приземлённая</option><option value="harsh" ${contract.lethality==='harsh'?'selected':''}>Жёсткая</option></select></label>
          <label class="fld"><span>Раны и последствия</span><select id="ctWnd"><option value="light" ${contract.wounds==='light'?'selected':''}>Лёгкие</option><option value="persistent" ${contract.wounds==='persistent'?'selected':''}>Стойкие</option><option value="severe" ${contract.wounds==='severe'?'selected':''}>Тяжёлые</option></select></label>
          <label class="fld"><span>Сопротивление NPC</span><select id="ctRes"><option value="cooperative" ${contract.npc_resistance==='cooperative'?'selected':''}>Уступчивые</option><option value="realistic" ${contract.npc_resistance==='realistic'?'selected':''}>Реалистичное</option><option value="stubborn" ${contract.npc_resistance==='stubborn'?'selected':''}>Упрямое</option></select></label>
        </div>
        <div>
          <label class="fld"><span>Быт и паузы (1–10): <b id="evDown">${ego.downtime ?? 5}</b></span><input type="range" min="1" max="10" id="egDown" value="${ego.downtime ?? 5}" oninput="document.getElementById('evDown').textContent=this.value"></label>
          <label class="fld"><span>Давление сюжета (1–10): <b id="evPres">${ego.pressure ?? 5}</b></span><input type="range" min="1" max="10" id="egPres" value="${ego.pressure ?? 5}" oninput="document.getElementById('evPres').textContent=this.value"></label>
          <label class="fld"><span>Неожиданности / хаос (1–10): <b id="evCh">${ego.chaos ?? 4}</b></span><input type="range" min="1" max="10" id="egCh" value="${ego.chaos ?? 4}" oninput="document.getElementById('evCh').textContent=this.value"></label>
          <label class="fld"><span>Фокус на арках (1–10): <b id="evFoc">${ego.focus ?? 6}</b></span><input type="range" min="1" max="10" id="egFoc" value="${ego.focus ?? 6}" oninput="document.getElementById('evFoc').textContent=this.value"></label>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>Пресеты (HTTP API и Codex CLI)</h2>
        <div class="btn-row">
          <button class="btn sm ok" onclick="importEvoPresets()">📥 Импортировать из Evo</button>
          <button class="btn primary sm" onclick="openPresetModal()">+ Новый пресет</button>
        </div>
      </div>
      ${names.map(n => {
        const p = presets[n];
        return `
          <div class="item-card">
            <div class="item-top">
              <div>
                <span class="item-title">${esc(n)}</span>
                <span class="badge ${p.transport==='codex_cli'?'purple':'accent'}">${esc(p.transport)}</span>
                ${p.has_api_key ? '<span class="badge ok">Ключ сохранён</span>' : ''}
              </div>
              <div class="btn-row">
                <button class="btn sm" onclick='openPresetModal(${JSON.stringify(n + "_copy")}, ${JSON.stringify(p)})'>📋 Копия</button>
                <button class="btn sm" onclick='openPresetModal(${JSON.stringify(n)}, ${JSON.stringify(p)})'>✏️ Изменить</button>
                <button class="btn sm bad" onclick="deletePreset('${esc(n)}')">Удалить</button>
              </div>
            </div>
            <div class="item-meta">
              <span>Модель: <b>${esc(p.model || '—')}</b></span>
              ${p.base_url ? `<span>URL: ${esc(p.base_url)}</span>` : ''}
              ${p.api_key_env ? `<span>ENV: ${esc(p.api_key_env)}</span>` : ''}
              <span>Таймаут: ${p.timeout_seconds || 120}с</span>
            </div>
          </div>`;
      }).join('')}
    </div>
  `;
}

async function saveRoleMappings() {
  const active = {};
  ALL_ROLES.forEach(([rk]) => {
    const el = document.getElementById('role_' + rk);
    if (el) active[rk] = el.value;
  });
  try {
    await apiPost('/panel/api/presets/save', {
      active,
      prose_mode: document.getElementById('optProse').checked,
      spotlight: document.getElementById('optSpot').checked,
      corrector_enabled: document.getElementById('optCorrEn').checked,
      auto_director_enabled: document.getElementById('optAutoDirEn').checked,
      corrector_every_n_turns: Number(document.getElementById('optCorrN').value || 1),
      max_context_chars: Number(document.getElementById('optMaxCtx').value || 80000),
      turn_timeout: Number(document.getElementById('optTout').value || 180),
      selector_mode: document.getElementById('optSelMode').value,
      history_isolation: document.getElementById('optHistIso').value,
      post_audit_mode: document.getElementById('optAudit').value,
    });
    toast('Настройки маршрутов и режимов сохранены');
  } catch (e) { toast(e.message, true); }
}

function openPresetModal(name='', p={}) {
  openModal(`
    <div class="card-head"><h3>${name ? 'Пресет: ' + esc(name) : 'Новый пресет модели'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Имя пресета</span><input type="text" id="prName" value="${esc(name)}" placeholder="например: openrouter-sonnet"></label>
    <div class="two-col">
      <label class="fld"><span>Транспорт</span><select id="prTr"><option value="http_api" ${(p.transport||'http_api')==='http_api'?'selected':''}>HTTP API (OpenAI / OpenRouter)</option><option value="codex_cli" ${p.transport==='codex_cli'?'selected':''}>Codex CLI</option></select></label>
      <label class="fld"><span>Модель</span><input type="text" id="prMod" value="${esc(p.model || '')}" placeholder="anthropic/claude-sonnet-4.6"></label>
    </div>
    <label class="fld"><span>Base URL (для HTTP API)</span><input type="text" id="prUrl" value="${esc(p.base_url || 'https://openrouter.ai/api/v1')}"></label>
    <div class="two-col">
      <label class="fld"><span>API-ключ (оставь пустым, чтобы не менять)</span><input type="password" id="prKey" placeholder="${p.has_api_key ? '•••••••• (уже сохранён)' : 'sk-...'}"></label>
      <label class="fld"><span>Или переменная ENV</span><input type="text" id="prEnv" value="${esc(p.api_key_env || '')}" placeholder="OPENROUTER_API_KEY"></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Лимит ответа модели, токенов (пусто = авто 16384)</span><input type="number" id="prMaxTok" value="${p.max_tokens || ''}" placeholder="например: 32768 или 122288"></label>
      <label class="fld"><span>Reasoning</span><select id="prReas">
        <option value="auto" ${(p.reasoning||'auto')==='auto'?'selected':''}>auto (как у провайдера)</option>
        <option value="low" ${p.reasoning==='low'?'selected':''}>low</option>
        <option value="medium" ${p.reasoning==='medium'?'selected':''}>medium</option>
        <option value="high" ${p.reasoning==='high'?'selected':''}>high</option>
        <option value="off" ${p.reasoning==='off'?'selected':''}>off (выключить)</option>
      </select></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Temperature (пусто = как в запросе)</span><input type="number" step="0.05" min="0" max="2" id="prTemp" value="${p.temperature ?? ''}" placeholder="пусто — как у провайдера"></label>
      <label class="fld"><span>Таймаут (сек)</span><input type="number" id="prTout" value="${p.timeout_seconds || 180}"></label>
    </div>
    <div class="btn-row"><button class="btn primary" onclick="savePresetForm()">Сохранить пресет</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function savePresetForm() {
  try {
    const rawMt = document.getElementById('prMaxTok').value.trim();
    const rawTemp = document.getElementById('prTemp').value.trim();
    await apiPost('/panel/api/presets/upsert', {
      name: document.getElementById('prName').value,
      transport: document.getElementById('prTr').value,
      model: document.getElementById('prMod').value,
      base_url: document.getElementById('prUrl').value,
      api_key: document.getElementById('prKey').value,
      api_key_env: document.getElementById('prEnv').value,
      max_tokens: rawMt ? Number(rawMt) : null,
      reasoning: document.getElementById('prReas').value,
      temperature: rawTemp !== '' ? Number(rawTemp) : null,
      timeout_seconds: Number(document.getElementById('prTout').value || 180),
    });
    closeModal(); toast('Пресет сохранён'); render();
  } catch (e) { toast(e.message, true); }
}
async function deletePreset(name) {
  try { await apiPost('/panel/api/presets/delete', { name }); toast('Пресет удалён'); render(); }
  catch (e) { toast(e.message, true); }
}
async function importEvoPresets() {
  try {
    const r = await apiPost('/panel/api/presets/import-evo', {});
    toast(`Импортировано пресетов: ${r.imported.length}, пропущено Claude CLI: ${r.skipped_claude_cli.length}`);
    render();
  } catch (e) { toast(e.message, true); }
}
async function savePacing() {
  try {
    await apiPost('/panel/api/pacing/save', {
      contract: { lethality: document.getElementById('ctLeth').value, wounds: document.getElementById('ctWnd').value, npc_resistance: document.getElementById('ctRes').value },
      ego: { downtime: Number(document.getElementById('egDown').value), pressure: Number(document.getElementById('egPres').value), chaos: Number(document.getElementById('egCh').value), focus: Number(document.getElementById('egFoc').value) },
    });
    toast('Контракт и Эго рассказчика сохранены');
  } catch (e) { toast(e.message, true); }
}
