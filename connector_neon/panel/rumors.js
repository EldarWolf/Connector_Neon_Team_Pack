/* Structured Rumors catalog, editor, sandbox preview, reputation bridge, and X-Ray/Review helpers. */
let rmData = null;
let rmStatusFilter = 'active';
let rmCircleFilter = '';
let rmStageFilter = '';
let rmSearch = '';

const rmStatuses = { active: 'Активные', paused: 'На паузе', closed: 'Закрытые', archived: 'Архив' };
const rmStages = {
  fresh: { label: '🔥 Свежий', cls: 'ok' },
  circulating: { label: '🗣️ В обороте', cls: 'accent' },
  fading: { label: '🌫️ Утихает', cls: 'warn' },
  expired: { label: '⌛ Истёк', cls: 'bad' },
};
const rmTruths = {
  true: 'Правда',
  partial: 'Полуправда / искажено',
  false: 'Ложь / вымысел',
  unknown: 'Неизвестно',
};
const rmSpreads = {
  none: 'Не распространяется',
  slow: 'Медленно (раз в 2 дня)',
  normal: 'Обычно (+1 круг/день)',
  fast: 'Быстро (+2 круга/день)',
};
const rmReasons = {
  direct_mention: 'прямое упоминание',
  reaction: 'адресная реакция',
  about_present: 'о присутствующем',
  recent_topic: 'недавняя тема',
  circle_chatter: 'молва круга',
  circle_mismatch: 'не в кругах присутствующих',
  cooldown: 'пауза после недавнего хода',
  already_discussed: 'уже обсуждали с героем',
  expired: 'срок жизни истёк',
  ego_zero: 'ползунок слухов 1–2',
  scene_tag: 'запрещённый тег сцены',
  solo_scene: 'соло-сцена без NPC',
  budget: 'сверх бюджета хода',
};
const rmUpdateActions = {
  heard_by_aiden: 'Обсудили при герое',
  reaction_triggered: 'Реакция сработала',
  add_circle: 'Утёк в новый круг',
  add_version: 'Новая искажённая версия',
  close: 'Закрыть слух',
};

const rmEl = id => document.getElementById('rm' + id);

function rmCircleLabel(cid) {
  const m = rmData?.circles_map?.[cid];
  return m ? (m.closed ? '🔒 ' : '') + m.label : cid;
}

function rmTraceLabel(r) {
  const parts = [r.title || r.id];
  if (r.stage) parts.push(rmStages[r.stage]?.label || r.stage);
  if (r.reason) parts.push(rmReasons[r.reason] || r.reason);
  if (r.surface_source === 'version') parts.push('версия');
  if (r.heard_by?.length) parts.push('в курсе: ' + charNamesList(r.heard_by));
  return parts.join(' · ');
}

function rumorsTrace(tr) {
  const rm = tr.rumors;
  if (!rm) return '';
  const sel = rm.selected || [];
  const skip = rm.skipped || [];
  const blocked = rm.blocked_reason || '';
  if (!sel.length && !skip.length && !blocked) return '';
  const blockedTxt = blocked ? `<span class="badge warn">Заблокировано · ${esc(rmReasons[blocked] || blocked)}</span>` : '';
  return `<div class="item-meta"><b>💬 Слухи в сцене</b>
    <span class="badge">Бюджет · ${Number(rm.budget ?? 0)}</span>
    ${blockedTxt}
    ${sel.map(r => `<span class="chip">${esc(rmTraceLabel(r))}</span>`).join('')}
    ${skip.length ? `<details style="display:inline-block;margin-left:6px"><summary style="cursor:pointer;color:var(--muted)">Отсеяно · ${skip.length}</summary>
      <div style="margin-top:4px">${skip.map(s => `<span class="chip">${esc(s.title || s.id)}: ${esc(rmReasons[s.reason] || s.reason)}</span>`).join('')}</div>
    </details>` : ''}
  </div>`;
}

function rmReviewCard(r, i, chkHtml) {
  const circles = (r.circles || []).map(c => `<span class="badge">${esc(rmCircleLabel(c))}</span>`).join(' ');
  const truthLbl = rmTruths[r.truth] || r.truth || 'unknown';
  const spreadLbl = rmSpreads[r.spread] || r.spread || 'normal';
  return `<div class="item-card">
    <div class="item-top">
      <div>
        ${chkHtml}
        <span class="badge ok">💬 Новый слух</span>
        ${r.title ? `<span class="item-title" style="margin-left:6px">${esc(r.title)}</span>` : ''}
        ${circles}
      </div>
      <button class="btn sm" onclick="editDraftText('step2','rumors',${i},'text')">✎ Править</button>
    </div>
    <div class="item-body" style="font-size:13px">${esc(r.text || '')}</div>
    ${r.initial_version ? `<div class="item-meta"><span>🗣️ Стартовая версия: ${esc(r.initial_version)}</span></div>` : ''}
    ${r.note ? `<div class="item-meta" style="color:var(--purple)"><span>🔒 GM (${esc(truthLbl)}): ${esc(r.note)}</span></div>` : `<div class="item-meta"><span>Правда: ${esc(truthLbl)} · Скорость: ${esc(spreadLbl)}${r.fade_days ? ' · ' + Number(r.fade_days) + ' дн.' : ''}</span></div>`}
    ${(r.about || []).length ? `<div class="item-meta"><span>О ком: ${esc(charNamesList(r.about))}</span></div>` : ''}
    ${(r.reactions || []).length ? `<div class="item-meta"><span>Реакции: ${r.reactions.map(rc => `${esc(charName(rc.who))}: ${esc(rc.what)}`).join(' · ')}</span></div>` : ''}
  </div>`;
}

function rmUpdateReviewCard(u, i, chkHtml) {
  const actLbl = rmUpdateActions[u.action] || u.action || 'Обновление';
  return `<div class="item-card" style="border-color:color-mix(in srgb, var(--accent) 45%, var(--border))">
    <div class="item-top">
      <div>
        ${chkHtml}
        <span class="badge accent">🗣️ Обновление слуха · ${esc(actLbl)}</span>
        <span class="item-title" style="margin-left:6px">${esc(u.rumor_title || u.rumor_id)}</span>
      </div>
    </div>
    <div class="item-meta">
      ${u.who ? `<span>Кто: <b>${esc(charName(u.who))}</b></span>` : ''}
      ${u.circle ? `<span>Круг: <b>${esc(rmCircleLabel(u.circle))}</b></span>` : ''}
      ${u.reason ? `<span>${esc(u.reason)}</span>` : ''}
    </div>
    ${u.text ? `<div class="item-body" style="font-size:13px">${esc(u.text)}</div>` : ''}
  </div>`;
}

async function renderRumors(box) {
  const data = await apiGet('/panel/api/rumors');
  if (!box.isConnected) return;
  rmData = data;
  const circles = data.circles || [];
  box.innerHTML = `
    <section class="card">
      <div class="card-head">
        <div>
          <h3>💬 Слухи мира и круги молвы</h3>
          <div class="item-meta">Дата · ${esc(data.current_day || '—')} &nbsp; Ползунок слухов (Ego) · <b>${Number(data.ego_rumors ?? 5)}/10</b> &nbsp; Всего · ${(data.rumors || []).length}</div>
        </div>
        <div class="btn-row">
          <button class="btn sm purple" onclick="openSuggestModal('rumors')">✨ Предложить слухи</button>
          <button class="btn sm" onclick="rmPreviewModal()">🧪 Песочница отбора</button>
          <button class="btn primary sm" onclick="rmEdit()">+ Новый слух</button>
        </div>
      </div>
      <div class="btn-row" id="rmStatusBtns" style="margin-bottom:8px;flex-wrap:wrap"></div>
      <div class="btn-row" style="margin-bottom:10px;flex-wrap:wrap">
        <input type="search" id="rmSearchInput" value="${esc(rmSearch)}" placeholder="Поиск по заголовку, тексту, заметке или имени…" style="max-width:290px" oninput="rmSearch=this.value;drawRumorsCatalog()">
        <select id="rmCircleSel" style="max-width:220px" onchange="rmCircleFilter=this.value;drawRumorsCatalog()">
          <option value="">Все круги</option>
          ${circles.map(c => `<option value="${esc(c.id)}" ${rmCircleFilter === c.id ? 'selected' : ''}>${c.closed ? '🔒 ' : ''}${esc(c.label)}</option>`).join('')}
        </select>
        <select id="rmStageSel" style="max-width:170px" onchange="rmStageFilter=this.value;drawRumorsCatalog()">
          <option value="">Все стадии</option>
          ${Object.entries(rmStages).map(([k, v]) => `<option value="${esc(k)}" ${rmStageFilter === k ? 'selected' : ''}>${esc(v.label)}</option>`).join('')}
        </select>
      </div>
      <div id="rmCatalogList"></div>
    </section>`;
  drawRumorsCatalog();
}

function drawRumorsCatalog() {
  if (!rmData) return;
  const all = rmData.rumors || [];
  const counts = { all: all.length, active: 0, paused: 0, closed: 0, archived: 0 };
  all.forEach(r => { if (counts[r.status] !== undefined) counts[r.status]++; });
  const tabs = [
    ['active', 'Активные'],
    ['paused', 'На паузе'],
    ['closed', 'Закрытые'],
    ['archived', 'Архив'],
    ['all', 'Все'],
  ];
  const sb = rmEl('StatusBtns');
  if (sb) {
    sb.innerHTML = tabs.map(([k, lbl]) =>
      `<button class="btn sm ${rmStatusFilter === k ? 'primary' : ''}" onclick="rmStatusFilter='${k}';drawRumorsCatalog()">${esc(lbl)} · ${counts[k] ?? 0}</button>`
    ).join('');
  }
  const q = rmSearch.trim().toLowerCase().replaceAll('ё', 'е');
  const filtered = all.filter(r => {
    if (rmStatusFilter !== 'all' && r.status !== rmStatusFilter) return false;
    if (rmCircleFilter && !(r.circles || []).includes(rmCircleFilter)) return false;
    if (rmStageFilter && r.stage !== rmStageFilter) return false;
    if (q) {
      const hay = [
        r.title, r.text, r.surface_text, r.note,
        ...(r.versions || []).map(v => v.text || ''),
        ...(r.about || []).map(charName),
      ].join(' ').toLowerCase().replaceAll('ё', 'е');
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const listEl = rmEl('CatalogList');
  if (!listEl) return;
  listEl.innerHTML = filtered.map(r => {
    const st = rmStages[r.stage] || { label: r.stage || 'в обороте', cls: '' };
    const idAttr = jsAttr(r.id);
    const ageLbl = r.age_days != null
      ? (r.fade_days ? `день ${r.age_days} из ${r.fade_days}` : `возраст: ${r.age_days} дн.`)
      : (r.started_at ? `с ${r.started_at}` : 'без даты');
    const circlesHtml = (r.circles || []).length
      ? r.circles.map(cid => {
        const cm = rmData.circles_map?.[cid];
        const cls = cm?.closed ? 'purple' : (cm?.external ? 'warn' : '');
        return `<span class="badge ${cls}">${esc(rmCircleLabel(cid))}</span>`;
      }).join(' ')
      : '<span class="badge warn">legacy · круги не заданы</span>';
    const vers = r.versions || [];
    const showDiff = r.surface_source === 'version' && r.surface_text && r.surface_text !== r.text;
    const active = r.status === 'active';
    const nextPause = r.status === 'paused' ? 'active' : 'paused';
    const nextArch = r.status === 'archived' ? 'active' : 'archived';
    const truthLbl = rmTruths[r.truth] || r.truth || 'unknown';
    const spreadLbl = rmSpreads[r.spread] || r.spread || 'normal';
    return `<article class="item-card" data-rumor="${esc(r.id)}">
      <div class="item-top">
        <div>
          <span class="badge ${st.cls}">${esc(st.label)}</span>
          <span class="badge">${esc(ageLbl)}</span>
          ${r.status !== 'active' ? `<span class="badge warn">${esc(rmStatuses[r.status] || r.status)}</span>` : ''}
          ${(r.promoted_circles || []).length ? '<span class="badge ok">⬆️ В репутации</span>' : ''}
          <h4 style="margin:6px 0 4px">${esc(r.title || r.id)}</h4>
        </div>
        <div class="btn-row">
          <button class="btn sm" onclick='rmEdit(${idAttr})'>✏️ Править</button>
          <button class="btn sm" title="Вплести в репутацию круга" onclick='rmPromoteModal(${idAttr})'>⬆️ В репутацию</button>
          <button class="btn sm" onclick='rmQuickStatus(${idAttr},"${nextPause}")'>${r.status === 'paused' ? '▶ Возобновить' : '⏸ Пауза'}</button>
          <button class="btn sm" onclick='rmQuickStatus(${idAttr},"${nextArch}")'>${r.status === 'archived' ? '↩ Вернуть' : '📦 В архив'}</button>
          <button class="btn sm bad" onclick='rmDelete(${idAttr})'>🗑️</button>
        </div>
      </div>
      <div class="btn-row" style="margin-bottom:6px;flex-wrap:wrap">${circlesHtml}</div>
      <div class="item-body" style="font-size:13.5px">${esc(r.surface_text || r.text)}</div>
      ${showDiff ? `<div class="item-meta"><span>Исходник: ${esc(r.text)}</span></div>` : ''}
      <div class="item-meta">
        <span>Распространение: ${esc(spreadLbl)}</span>
        ${(r.about || []).length ? `<span>О ком: <b>${esc(charNamesList(r.about))}</b></span>` : ''}
        ${(r.with_aiden || []).length ? `<span>Обсудили с ${esc(PROTAGONIST_NAME)}: ${r.with_aiden.includes('__all__') ? 'все' : esc(charNamesList(r.with_aiden))}</span>` : ''}
      </div>
      <div style="margin-top:8px;padding:7px 10px;border-radius:6px;background:color-mix(in srgb, var(--purple) 9%, transparent);border:1px solid color-mix(in srgb, var(--purple) 30%, var(--border));font-size:12.5px">
        <b style="color:var(--purple)">🔒 Слой ГМ (не уходит в бой):</b> правда — <b>${esc(truthLbl)}</b>${r.note ? ' · ' + esc(r.note) : ' · заметка не задана'}
      </div>
      ${(r.reactions || []).length ? `<div style="margin-top:6px;font-size:12.5px">
        <b>🎯 Адресные реакции:</b>
        ${r.reactions.map(rc => `<div style="margin-top:2px;${rc.triggered ? 'opacity:.6;text-decoration:line-through' : ''}">
          <span class="badge ${rc.triggered ? '' : 'warn'}">${rc.triggered ? '✓ сработала' : 'ждёт'}</span>
          <b>${esc(charName(rc.who))}</b>: ${esc(rc.what)}
        </div>`).join('')}
      </div>` : ''}
      ${vers.length ? `<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--accent)">🗣️ Цепочка искажений («испорченный телефон» · ${vers.length})</summary>
        ${vers.map((v, idx) => `<div style="border-left:2px solid var(--accent);padding-left:8px;margin-top:6px;font-size:12.5px">
          <div style="color:var(--muted);font-size:11.5px">Версия #${idx + 1}${v.circle ? ' · ' + esc(rmCircleLabel(v.circle)) : ''}${v.added_on ? ' · ' + esc(v.added_on) : ''}</div>
          <div>${esc(v.text)}</div>
        </div>`).join('')}
      </details>` : ''}
    </article>`;
  }).join('') || '<div class="empty">В этой подборке слухов пока нет.</div>';
}

async function rmReloadPreserveScroll() {
  const scrollY = window.scrollY;
  const data = await apiGet('/panel/api/rumors');
  rmData = data;
  drawRumorsCatalog();
  updateTopbar();
  window.scrollTo(0, scrollY);
}

async function rmQuickStatus(id, status) {
  try {
    const r = await apiPost('/panel/api/rumors/save', { id, status, expected_commit: rmData?.commit_id });
    setTopbarCommit(r.commit_id);
    toast('Статус слуха обновлён');
    await rmReloadPreserveScroll();
  } catch (e) { toast(e.message, true); }
}

async function rmDelete(id) {
  const item = rmData?.items?.[id];
  if (!confirm(`Удалить слух «${item?.title || id}» из текущей ветки?`)) return;
  try {
    const r = await apiPost('/panel/api/rumors/delete', { id, expected_commit: rmData?.commit_id });
    setTopbarCommit(r.commit_id);
    toast('Слух удалён');
    await rmReloadPreserveScroll();
  } catch (e) { toast(e.message, true); }
}

function rmEdit(id = '') {
  const r = (id && rmData?.items?.[id]) ? rmData.items[id] : {
    title: '', text: '', versions: [], truth: 'unknown', note: '', about: [],
    circles: ['other'], spread: 'normal', reactions: [], started_at: rmData?.current_day || '',
    fade_days: 14, with_aiden: [], status: 'active',
  };
  const circles = rmData?.circles || [];
  const selCircles = new Set(r.circles || []);
  const versLines = (r.versions || []).map(v => `${v.circle || ''} | ${v.text || ''}`).join('\n');
  const reactLines = (r.reactions || []).map(rc => `${rc.who} | ${rc.what} | ${rc.triggered ? '1' : '0'}`).join('\n');
  const waSelected = (r.with_aiden || []).filter(x => x !== '__all__');
  const waAll = (r.with_aiden || []).includes('__all__');

  openModal(`
    <div class="card-head"><h3>${r.id ? '✏️ Править слух' : '+ Новый слух мира'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <form id="rmEditForm">
      <label class="fld"><span>Короткий заголовок</span><input id="rmEdTitle" value="${esc(r.title || '')}" placeholder="Например: Рассветный «ритуал» у пруда"></label>
      <label class="fld"><span>Исходный текст слуха (молва)</span><textarea id="rmEdText" rows="3" required>${esc(r.text || '')}</textarea></label>
      <div class="fld">
        <span>Круги распространения (🔒 — закрытые круги не утекают наружу автоматически)</span>
        <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-top:4px">
          ${circles.map(c => `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--border);border-radius:6px;font-size:12.5px;cursor:pointer">
            <input type="checkbox" class="rmEdCircle" value="${esc(c.id)}" ${selCircles.has(c.id) ? 'checked' : ''} style="width:auto">
            <span>${c.closed ? '🔒 ' : ''}${esc(c.label)}</span>
          </label>`).join('')}
        </div>
      </div>
      <div class="two-col" style="margin-top:8px">
        <label class="fld"><span>Скорость распространения</span><select id="rmEdSpread">
          ${Object.entries(rmSpreads).map(([k, v]) => `<option value="${esc(k)}" ${r.spread === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}
        </select></label>
        <label class="fld"><span>Статус</span><select id="rmEdStatus">
          ${Object.entries(rmStatuses).map(([k, v]) => `<option value="${esc(k)}" ${r.status === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}
        </select></label>
      </div>
      <div class="two-col">
        <label class="fld"><span>Дата старта (YYYY-MM-DD)</span><input id="rmEdStart" value="${esc(r.started_at || '')}" placeholder="1180-06-01"></label>
        <label class="fld"><span>Срок жизни (дней; пусто/0 — без авто-истечения)</span><input id="rmEdFade" type="number" min="0" max="60" value="${r.fade_days != null ? Number(r.fade_days) : ''}"></label>
      </div>
      <div class="fld"><span>О ком этот слух</span>${charPickerHtml('rmEdAbout', { multi: true, includeProtagonist: true, selected: r.about || [] })}</div>
      <div class="two-col" style="margin-top:8px">
        <label class="fld"><span>Правда (🔒 только ГМ)</span><select id="rmEdTruth">
          ${Object.entries(rmTruths).map(([k, v]) => `<option value="${esc(k)}" ${r.truth === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}
        </select></label>
        <label class="fld"><span>Заметка ГМ (не уходит Писателю и Режиссёру)</span><input id="rmEdNote" value="${esc(r.note || '')}" placeholder="Что произошло на самом деле"></label>
      </div>
      <label class="fld"><span>Искажённые версии («испорченный телефон» — по одной на строку: <code>круг | текст</code>)</span>
        <textarea id="rmEdVersions" rows="3" placeholder="church | Говорят, вода в пруду аж закипела...">${esc(versLines)}</textarea>
      </label>
      <label class="fld"><span>Адресные реакции (по одной на строку: <code>actor_id | что делает | 0 или 1 (сработала)</code>)</span>
        <textarea id="rmEdReactions" rows="3" placeholder="seteth | Проверяет, не замешана ли запретная магия | 0">${esc(reactLines)}</textarea>
      </label>
      <div class="fld">
        <span>Кто уже обсудил этот слух при ${esc(PROTAGONIST_NAME)} (анти-повтор)</span>
        <label style="display:inline-flex;align-items:center;gap:6px;margin-bottom:6px;font-size:12.5px">
          <input type="checkbox" id="rmEdWaAll" ${waAll ? 'checked' : ''} style="width:auto"> Обсуждали в целом (никто не поднимает сам без запроса игрока)
        </label>
        ${charPickerHtml('rmEdWa', { multi: true, selected: waSelected })}
      </div>
      <div class="btn-row" style="margin-top:12px">
        <button class="btn primary" id="rmEdSave">💾 Сохранить</button>
        <button class="btn" type="button" onclick="closeModal()">Отмена</button>
      </div>
    </form>
  `, true);
  mountCharPicker('rmEdAbout');
  mountCharPicker('rmEdWa');

  rmEl('EditForm').onsubmit = async ev => {
    ev.preventDefault();
    const selC = [...document.querySelectorAll('#rmEditForm .rmEdCircle:checked')].map(el => el.value);
    if (!selC.length) {
      toast('Выбери хотя бы один круг распространения слуха.', true);
      return;
    }
    const prevByText = new Map((r.versions || []).map(v => [String(v.text || '').trim(), v]));
    const versions = rmEl('EdVersions').value.split('\n').map(l => l.trim()).filter(Boolean).map(line => {
      const idx = line.indexOf('|');
      let c = '', t = line;
      if (idx > 0) {
        c = line.slice(0, idx).trim();
        t = line.slice(idx + 1).trim();
      }
      const prev = prevByText.get(t);
      return {
        circle: c,
        circles: c ? [c] : [],
        text: t,
        added_on: prev?.added_on || '',
        stage: prev?.stage || '',
      };
    }).filter(v => v.text);
    const reactions = rmEl('EdReactions').value.split('\n').map(l => l.trim()).filter(Boolean).map(line => {
      const parts = line.split('|').map(s => s.trim());
      return { who: parts[0] || '', what: parts[1] || '', triggered: parts[2] === '1' || parts[2] === 'true' };
    }).filter(rc => rc.who && rc.what);
    const fadeRaw = rmEl('EdFade').value.trim();
    const fadeDays = fadeRaw === '' ? null : Number(fadeRaw);
    const waList = cpVal('rmEdWa');
    if (rmEl('EdWaAll').checked) waList.unshift('__all__');

    const payload = {
      id: r.id || undefined,
      title: rmEl('EdTitle').value.trim(),
      text: rmEl('EdText').value.trim(),
      circles: selC,
      spread: rmEl('EdSpread').value,
      status: rmEl('EdStatus').value,
      started_at: rmEl('EdStart').value.trim(),
      fade_days: fadeDays,
      about: cpVal('rmEdAbout'),
      truth: rmEl('EdTruth').value,
      note: rmEl('EdNote').value.trim(),
      versions,
      reactions,
      with_aiden: waList,
      expected_commit: rmData?.commit_id,
    };
    const btn = rmEl('EdSave');
    btn.disabled = true;
    try {
      const res = await apiPost('/panel/api/rumors/save', payload);
      setTopbarCommit(res.commit_id);
      closeModal();
      toast(r.id ? 'Слух обновлён' : 'Слух добавлен');
      await rmReloadPreserveScroll();
    } catch (e) {
      toast(e.message, true);
      btn.disabled = false;
    }
  };
}

function rmPromoteModal(id) {
  const r = rmData?.items?.[id];
  if (!r) return;
  const reps = rmData.reputation_circles || [];
  if (!reps.length) {
    toast('В базе пока нет кругов репутации.', true);
    return;
  }
  const repOptions = reps.map(c => {
    const cid = c.key || c.id;
    const done = (r.promoted_circles || []).includes(cid) ? ' (уже добавлен)' : '';
    return `<option value="${esc(cid)}">${esc(c.label || cid)}${done}</option>`;
  }).join('');
  openModal(`
    <div class="card-head"><h3>⬆️ Повысить слух в репутацию</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <p style="font-size:12.5px;color:var(--muted)">Слух «<b>${esc(r.title)}</b>» можно аккуратно вплести в репутацию выбранного круга (старый текст сохранится, добавится новая строка).</p>
    <label class="fld"><span>Круг репутации</span><select id="rmPromCircle" onchange="rmUpdatePromotePreview()">${repOptions}</select></label>
    <div id="rmPromCurrent" class="item-card" style="font-size:12.5px"></div>
    <label class="fld"><span>Что добавить к репутации (можно отредактировать)</span>
      <textarea id="rmPromText" rows="3">${esc(r.surface_text || r.text)}</textarea>
    </label>
    <div class="btn-row">
      <button class="btn primary" id="rmPromSave" onclick='rmSubmitPromote(${jsAttr(id)})'>✓ Добавить в репутацию</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
  `);
  rmUpdatePromotePreview();
}

function rmUpdatePromotePreview() {
  const cid = rmEl('PromCircle')?.value;
  const rep = (rmData?.reputation_circles || []).find(c => (c.key || c.id) === cid);
  const box = rmEl('PromCurrent');
  if (box) {
    box.innerHTML = rep
      ? `<b>Сейчас у «${esc(rep.label || cid)}»:</b><div style="margin-top:4px;color:var(--muted)">${esc(rep.text || '—')}</div>`
      : '—';
  }
}

async function rmSubmitPromote(rumorId) {
  const btn = rmEl('PromSave');
  if (btn) btn.disabled = true;
  try {
    const res = await apiPost('/panel/api/rumors/promote', {
      rumor_id: rumorId,
      circle_id: rmEl('PromCircle').value,
      note_text: rmEl('PromText').value.trim(),
      expected_commit: rmData?.commit_id,
    });
    setTopbarCommit(res.commit_id);
    closeModal();
    toast('Репутация круга обновлена · #' + res.commit_id);
    await rmReloadPreserveScroll();
  } catch (e) {
    toast(e.message, true);
    if (btn) btn.disabled = false;
  }
}

function rmPreviewModal() {
  const curPresent = cache.overview?.present || [];
  const curPlace = cache.overview?.place_key || '';
  openModal(`
    <div class="card-head"><h3>🧪 Песочница отбора слухов</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="fld"><span>Присутствующие NPC</span>${charPickerHtml('rmPvPresent', { multi: true, selected: curPresent })}</div>
    <div class="two-col" style="margin-top:8px">
      <label class="fld"><span>Локация</span><input id="rmPvPlace" value="${esc(curPlace)}" placeholder="Главный плац"></label>
      <label class="fld"><span>Тег сцены</span><select id="rmPvTag">
        <option value="">Мирная / обычная</option>
        <option value="combat">combat (бой — блок)</option>
        <option value="stealth">stealth (скрытность — блок)</option>
        <option value="intimate">intimate (интимная — блок)</option>
      </select></label>
    </div>
    <div class="two-col">
      <label class="fld"><span>Ползунок слухов (ego.rumors, 1–10)</span><input id="rmPvEgo" type="number" min="1" max="10" value="${Number(rmData?.ego_rumors ?? 5)}"></label>
      <label class="fld"><span>Дата проверки (YYYY-MM-DD)</span><input id="rmPvDay" value="${esc(rmData?.current_day || '')}"></label>
    </div>
    <label class="fld"><span>Текст хода игрока (для проверки прямого упоминания)</span>
      <input id="rmPvText" placeholder="Например: Что там шепчутся про пруд и Байлет?">
    </label>
    <div class="btn-row"><button class="btn primary" onclick="rmRunPreview()">▶ Проверить подбор</button></div>
    <div id="rmPvOut" style="margin-top:12px"></div>
  `, true);
  mountCharPicker('rmPvPresent');
  rmRunPreview();
}

async function rmRunPreview() {
  const out = rmEl('PvOut');
  if (!out) return;
  out.innerHTML = 'Расчёт…';
  try {
    const tag = rmEl('PvTag')?.value || '';
    const r = await apiPost('/panel/api/rumors/preview', {
      present: cpVal('rmPvPresent'),
      place_key: rmEl('PvPlace')?.value || '',
      context_tags: tag ? [tag] : [],
      ego_rumors: Number(rmEl('PvEgo')?.value || 5),
      current_day: rmEl('PvDay')?.value || '',
      player_text: rmEl('PvText')?.value || '',
    });
    const circles = (r.present_circles || []).map(rmCircleLabel).join(', ') || 'нет';
    out.innerHTML = `
      <div class="item-meta" style="margin-bottom:8px">
        <span>Круги присутствующих: <b>${esc(circles)}</b></span>
        <span>Бюджет: <b>${Number(r.budget ?? 0)}</b></span>
        ${r.blocked_reason ? `<span class="badge warn">Блок: ${esc(rmReasons[r.blocked_reason] || r.blocked_reason)}</span>` : ''}
      </div>
      <div class="item-card">
        <b>📤 Что получит Писатель (публичный слой, без note/truth):</b>
        <pre style="white-space:pre-wrap;margin-top:6px;font-size:12px">${esc(r.writer_block || '(пусто — слухи не попали в сцену)')}</pre>
      </div>
      ${(r.director_lines || []).length ? `<div class="item-card">
        <b>🎬 Что получит Режиссёр:</b>
        ${r.director_lines.map(l => `<div style="font-size:12.5px;margin-top:4px">• ${esc(l)}</div>`).join('')}
      </div>` : ''}
      <div class="item-card">
        <b>Отсеянные слухи (${(r.skipped || []).length}):</b>
        ${(r.skipped || []).length
          ? `<div style="margin-top:6px">${r.skipped.map(s => `<span class="chip">${esc(s.title || s.id)}: ${esc(rmReasons[s.reason] || s.reason)}</span>`).join('')}</div>`
          : '<div class="item-meta">Нет отсеянных</div>'}
      </div>`;
  } catch (e) {
    out.innerHTML = `<div class="badge bad">${esc(e.message)}</div>`;
  }
}

// Compatibility shim for legacy callers
function openRumorModal(existing = {}) {
  rmEdit(existing?.id || '');
}
