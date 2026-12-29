/* ===================== 4. PROTAGONIST (PC + REPUTATION + FACTS) ===================== */
let pcTab = 'profile';
async function renderProtagonistView(app) {
  app.innerHTML = `<div class="subtabs">
    <button class="subtab ${pcTab==='profile'?'active':''}" onclick="pcTab='profile';render()">Статус и факты</button>
    <button class="subtab ${pcTab==='fact_studio'?'active':''}" onclick="pcTab='fact_studio';render()">🔬 Студия фактов</button>
    <button class="subtab ${pcTab==='keepsakes'?'active':''}" onclick="pcTab='keepsakes';render()">🗝️ Вещи и метки</button>
  </div><div id="pcTabBody"></div>`;
  const body=document.getElementById('pcTabBody');
  if (pcTab==='keepsakes') return renderKeepsakes(body);
  if (pcTab==='fact_studio') return renderFactStudio(body);
  return renderPcProfile(body);
}

async function renderPcProfile(app) {
  const [data, living] = await Promise.all([apiGet('/panel/api/protagonist'), apiGet('/panel/api/living-world')]);
  cache.living = living;
  const st = data.status || {};
  const rep = living.reputation || [];
  window._pcFacts = data.facts || [];
  window._pcOutfitTags = data.outfit_tags || { study: 'Учёба / академия', combat: 'Бой / доспех', casual: 'Город / повседневное', rest: 'Отдых / домашнее', formal: 'Парадное / бал', other: 'Другое' };
  window._pcWardrobe = Array.isArray(st.wardrobe) ? st.wardrobe.map(o => ({ ...o })) : [];
  window._pcActiveOutfitId = String(st.active_outfit_id || '');
  window._pcGearTags = data.gear_tags || { combat: 'Бой', training: 'Тренировка', stealth: 'Скрытое', travel: 'Поход', everyday: 'Повседневное' };
  window._pcGear = Array.isArray(st.gear) ? st.gear.map(g => ({ ...g, tags: [...(g.tags || [])] })) : [];
  window._pcGearReplace = !!st.gear_replace_native;
  window._pcId = data.protagonist.id;

  app.innerHTML = `
    <div class="card">
      <div class="card-head">
        <h2>🛡️ Протагонист: ${esc(data.protagonist.name)} <span class="badge">${esc(data.protagonist.id)}</span></h2>
        <button class="btn primary sm" onclick="savePcStatus()">💾 Сохранить статус</button>
      </div>
      <label class="fld"><span>Внешность</span><textarea id="pcApp" style="min-height:60px">${esc((st.appearance && st.appearance.text) || '')}</textarea></label>
      <label class="fld"><span>Одежда</span><textarea id="pcOut" style="min-height:60px">${esc((st.outfit && st.outfit.text) || '')}</textarea></label>
      <label class="fld"><span>Здоровье, раны и ограничения</span><textarea id="pcWnd" style="min-height:60px">${esc((st.wounds && st.wounds.text) || '')}</textarea></label>
      <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
        <input type="checkbox" id="pcWndVis" style="width:auto" ${(st.wounds && st.wounds.scene_visible)?'checked':''}>
        <span>Раны/ограничения заметны окружающим в сцене</span>
      </label>
      <label class="fld" style="margin-top:10px"><span>Способности, навыки и слабости</span><textarea id="pcAbil" style="min-height:110px" placeholder="Заземлённое описание компетенций, приёмов и уязвимостей героя (без пафоса и +14 из AIR)…">${esc((st.abilities && st.abilities.text) || '')}</textarea></label>
      <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
        <input type="checkbox" id="pcAbilReplace" style="width:auto" ${(st.abilities && st.abilities.replace_native !== false)?'checked':''}>
        <span>Скрыть от Писателя нативные «Player class» и «Your available abilities» из AIR (Слепой Арбитр продолжит их видеть для бросков)</span>
      </label>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>🧥 Гардероб ${esc(data.protagonist.name)} (${window._pcWardrobe.length})</h3>
          <div style="font-size:12px;color:var(--muted)">Заранее сохранённые наряды — при переключении автоматически обновляется поле «Одежда» выше</div>
        </div>
        <button class="btn sm primary" onclick="openPcOutfitModal()">+ Добавить наряд</button>
      </div>
      <div id="pcWardrobeList"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>⚔️ Снаряжение и оружие ${esc(data.protagonist.name)} (${window._pcGear.length})</h3>
          <div style="font-size:12px;color:var(--muted)">Отмечай галочками всё, что сейчас надето поверх наряда (панцирь, плащ, мечи, кинжалы, цепь)</div>
        </div>
        <button class="btn sm primary" onclick="openPcGearModal()">+ Добавить предмет</button>
      </div>
      <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer">
        <input type="checkbox" id="pcGearReplace" style="width:auto" ${window._pcGearReplace?'checked':''} onchange="savePcGearReplaceNative(this.checked)">
        <span>Скрыть от Писателя нативную строку «Your currently equipped items» из AIR (Слепой Арбитр продолжит её видеть для бросков)</span>
      </label>
      <div id="pcGearList"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>🏛️ Репутация по кругам (${rep.length})</h3>
        <div class="btn-row">
          <button class="btn sm purple" onclick="openSuggestModal('reputation')">✨ Предложить</button>
          <button class="btn sm primary" onclick="openReputationModal()">+ Добавить круг</button>
        </div>
      </div>
      ${rep.length ? rep.map(r => `
        <div class="item-card">
          <div class="item-top">
            <div><span class="item-title">${esc(r.title)}</span> ${r.standing ? `<span class="badge accent">${esc(r.standing)}</span>` : ''}</div>
            <button class="btn sm" onclick='openReputationModal(${JSON.stringify(r)})'>✏️ Править</button>
          </div>
          ${r.text ? `<div class="item-body" style="font-size:13px">${esc(r.text)}</div>` : ''}
          ${(r.members || []).length ? `<div class="item-meta"><span>Участники: ${esc(charNamesList(r.members))}</span></div>` : ''}
        </div>
      `).join('') : '<div class="empty">Кругов репутации пока нет — добавь вручную или нажми «✨ Предложить»</div>'}
    </div>

    <div class="card">
      <div class="card-head">
        <div class="btn-row" style="flex:1">
          <input type="text" id="pcFactSearch" value="${esc(uiFilters.pcFactSearch)}" placeholder="Поиск по фактам и секретам о ${esc(data.protagonist.name)} (${window._pcFacts.length})…" style="max-width:340px" oninput="uiFilters.pcFactSearch=this.value;drawPcFacts()">
          <select id="pcFactWho" style="max-width:210px" onchange="uiFilters.pcFactWho=this.value;drawPcFacts()">
            <option value="">Фильтр: кто знает (все)</option>
            ${(cache.chars || []).map(c => `<option value="${esc(c.id)}" ${uiFilters.pcFactWho===c.id?'selected':''}>${esc(c.name)}</option>`).join('')}
          </select>
        </div>
        <div class="btn-row">
          <button class="btn purple sm" onclick="pcTab='fact_studio';render()">🔬 Студия и аудитор фактов</button>
          <button class="btn primary sm" onclick="openPcFactModal()">+ Добавить факт</button>
        </div>
      </div>
      <div id="pcFactList"></div>
    </div>
  `;
  drawPcFacts();
  renderPcWardrobeList();
  renderPcGearList();
}

function renderPcGearList() {
  const host = document.getElementById('pcGearList');
  if (!host) return;
  const tags = window._pcGearTags || {};
  const list = window._pcGear || [];
  if (!list.length) {
    host.innerHTML = '<div class="empty" style="padding:12px">Список снаряжения пуст — добавь оружие, панцирь, плащ или цепь кнопкой «+ Добавить предмет».</div>';
    return;
  }
  host.innerHTML = list.map((g, idx) => `
    <div class="item-card" style="padding:9px 12px;margin-bottom:7px;${g.equipped ? 'border-color:var(--ok);' : ''}">
      <div class="item-top" style="align-items:center">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex:1;min-width:0">
          <input type="checkbox" style="width:auto" ${g.equipped ? 'checked' : ''} onchange='togglePcGearItem(${jsAttr(g.id)}, this.checked)'>
          <span class="item-title" style="font-size:13.5px">${esc(g.name || 'Предмет')}</span>
          ${g.hidden ? '<span class="badge warn">скрыто</span>' : ''}
          ${(g.tags || []).map(t => `<span class="badge accent">${esc(tags[t] || t)}</span>`).join('')}
        </label>
        <div class="btn-row">
          <button class="btn sm" type="button" onclick="openPcGearModal(${idx})">✏️</button>
          <button class="btn sm bad" type="button" onclick="deletePcGearItem(${idx})">🗑️</button>
        </div>
      </div>
      ${g.text ? `<div class="item-body" style="font-size:12.5px;margin-left:24px">${esc(g.text)}</div>` : ''}
    </div>
  `).join('');
}

async function savePcGearReplaceNative(checked) {
  window._pcGearReplace = !!checked;
  try {
    const r = await apiPost('/panel/api/protagonist/gear', { gear_replace_native: !!checked });
    toast(checked ? 'Нативные предметы AIR скрыты от Писателя (точка #' + r.commit_id + ')' : 'Нативные предметы AIR снова видны Писателю');
  } catch (e) { toast(e.message, true); }
}

async function togglePcGearItem(itemId, equipped) {
  const item = (window._pcGear || []).find(g => g.id === itemId);
  if (item) item.equipped = !!equipped;
  renderPcGearList();
  try {
    const r = await apiPost('/panel/api/gear/toggle', { actor_id: window._pcId || '__protagonist__', item_id: itemId, equipped: !!equipped });
    toast((equipped ? 'Надето: ' : 'Снято: ') + (r.item_name || ''));
  } catch (e) { toast(e.message, true); }
}

function openPcGearModal(idx = -1) {
  const existing = idx >= 0 ? (window._pcGear[idx] || {}) : { tags: ['combat'], hidden: false, equipped: true };
  const tags = window._pcGearTags || { combat: 'Бой', training: 'Тренировка', stealth: 'Скрытое', travel: 'Поход', everyday: 'Повседневное' };
  const selTags = new Set(existing.tags || []);
  openModal(`
    <div class="card-head"><h3>${idx >= 0 ? 'Править предмет' : 'Новый предмет снаряжения'} (${esc(PROTAGONIST_NAME)})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название</span><input type="text" id="pcgName" value="${esc(existing.name || '')}" placeholder="Например: Полуторник «Клык» или Волчий плащ"></label>
    <label class="fld"><span>Краткое описание (как выглядит / где висит)</span><textarea id="pcgText" style="min-height:80px" placeholder="Например: Чернёный клинок на поясе слева">${esc(existing.text || '')}</textarea></label>
    <div class="fld"><span>Теги (для кнопок быстрого снаряжения сцены)</span>
      <div class="btn-row" style="margin-top:4px;flex-wrap:wrap">
        ${Object.entries(tags).map(([k, lbl]) => `
          <label style="display:flex;align-items:center;gap:5px;cursor:pointer;font-size:13px">
            <input type="checkbox" class="pcgTagCb" value="${esc(k)}" style="width:auto" ${selTags.has(k) ? 'checked' : ''}>
            <span>${esc(lbl)}</span>
          </label>`).join('')}
      </div>
    </div>
    <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer">
      <input type="checkbox" id="pcgHidden" style="width:auto" ${existing.hidden ? 'checked' : ''}>
      <span>Скрыто под одеждой (не видно NPC на вид и не рисуется на иллюстрациях)</span>
    </label>
    <div class="btn-row">
      <button class="btn primary" type="button" onclick="savePcGearModal(${idx})">${idx >= 0 ? 'Сохранить' : 'Добавить'}</button>
      <button class="btn" type="button" onclick="closeModal()">Отмена</button>
    </div>
  `);
}

async function savePcGearModal(idx) {
  const name = (document.getElementById('pcgName').value || '').trim();
  const text = (document.getElementById('pcgText').value || '').trim();
  if (!name && !text) { toast('Укажи название или описание предмета', true); return; }
  const tags = Array.from(document.querySelectorAll('.pcgTagCb:checked')).map(el => el.value);
  const hidden = !!document.getElementById('pcgHidden').checked;
  const nextList = (window._pcGear || []).map(g => ({ ...g, tags: [...(g.tags || [])] }));
  const gid = idx >= 0 && nextList[idx] ? nextList[idx].id : ('gear_' + Math.random().toString(36).slice(2, 10));
  const equipped = idx >= 0 && nextList[idx] ? !!nextList[idx].equipped : true;
  const rec = { id: gid, name: name || 'Предмет', text, tags, hidden, equipped };
  if (idx >= 0) nextList[idx] = rec;
  else nextList.push(rec);
  try {
    const r = await apiPost('/panel/api/protagonist/gear', { gear: nextList });
    window._pcGear = r.gear || nextList;
    closeModal();
    renderPcGearList();
    toast('Снаряжение сохранено (точка #' + r.commit_id + ')');
  } catch (e) { toast(e.message, true); }
}

async function deletePcGearItem(idx) {
  const nextList = (window._pcGear || []).map(g => ({ ...g, tags: [...(g.tags || [])] }));
  nextList.splice(idx, 1);
  try {
    const r = await apiPost('/panel/api/protagonist/gear', { gear: nextList });
    window._pcGear = r.gear || nextList;
    renderPcGearList();
    toast('Предмет удалён');
  } catch (e) { toast(e.message, true); }
}

function renderPcWardrobeList() {
  const host = document.getElementById('pcWardrobeList');
  if (!host) return;
  const tags = window._pcOutfitTags || {};
  const list = window._pcWardrobe || [];
  if (!list.length) {
    host.innerHTML = '<div class="empty" style="padding:12px">Пресеты одежды пока не добавлены — нажми «+ Добавить наряд».</div>';
    return;
  }
  host.innerHTML = list.map((o, idx) => {
    const isActive = window._pcActiveOutfitId && window._pcActiveOutfitId === o.id;
    return `
      <div class="item-card" style="padding:10px 12px;margin-bottom:8px;${isActive ? 'border-color:var(--ok);' : ''}">
        <div class="item-top">
          <div>
            ${isActive ? '<span class="badge ok">✓ Надето</span> ' : ''}
            <span class="badge accent">${esc(tags[o.tag] || o.tag || 'Другое')}</span>
            <span class="item-title" style="margin-left:6px;font-size:13.5px">${esc(o.name || 'Без названия')}</span>
          </div>
          <div class="btn-row">
            ${isActive ? `<button class="btn sm" type="button" onclick="switchPcOutfit('')">Снять выбор</button>` : `<button class="btn sm ok" type="button" onclick='switchPcOutfit(${jsAttr(o.id)})'>Надеть</button>`}
            <button class="btn sm" type="button" onclick="openPcOutfitModal(${idx})">✏️</button>
            <button class="btn sm bad" type="button" onclick="deletePcOutfit(${idx})">🗑️</button>
          </div>
        </div>
        <div class="item-body" style="font-size:13px">${esc(o.text || '')}</div>
      </div>`;
  }).join('');
}

function openPcOutfitModal(idx = -1) {
  const existing = idx >= 0 ? (window._pcWardrobe[idx] || {}) : {};
  const tags = window._pcOutfitTags || { study: 'Учёба / академия', combat: 'Бой / доспех', casual: 'Город / повседневное', rest: 'Отдых / домашнее', formal: 'Парадное / бал', other: 'Другое' };
  const opts = Object.entries(tags).map(([k, lbl]) =>
    `<option value="${esc(k)}" ${(existing.tag || 'other') === k ? 'selected' : ''}>${esc(lbl)}</option>`
  ).join('');
  openModal(`
    <div class="card-head"><h3>${idx >= 0 ? 'Править наряд' : 'Новый наряд'} (${esc(PROTAGONIST_NAME)})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Название</span><input type="text" id="pcoName" value="${esc(existing.name || '')}" placeholder="Например: Боевой / без плаща"></label>
      <label class="fld"><span>Тег</span><select id="pcoTag">${opts}</select></label>
    </div>
    <label class="fld"><span>Описание одежды</span><textarea id="pcoText" style="min-height:110px">${esc(existing.text || '')}</textarea></label>
    <div class="btn-row">
      <button class="btn primary" type="button" onclick="savePcOutfitModal(${idx})">${idx >= 0 ? 'Сохранить' : 'Добавить'}</button>
      <button class="btn" type="button" onclick="closeModal()">Отмена</button>
    </div>
  `);
}

async function savePcOutfitModal(idx) {
  const name = (document.getElementById('pcoName').value || '').trim();
  const tag = document.getElementById('pcoTag').value || 'other';
  const text = (document.getElementById('pcoText').value || '').trim();
  if (!name && !text) { toast('Укажи название или описание наряда', true); return; }
  const nextList = (window._pcWardrobe || []).map(o => ({ ...o }));
  const oid = idx >= 0 && nextList[idx] ? nextList[idx].id : ('out_' + Math.random().toString(36).slice(2, 10));
  const rec = { id: oid, name: name || 'Без названия', tag, text };
  if (idx >= 0) nextList[idx] = rec;
  else nextList.push(rec);
  const nextActive = window._pcActiveOutfitId || (idx < 0 ? oid : '');
  try {
    const r = await apiPost('/panel/api/protagonist/wardrobe', { wardrobe: nextList, active_outfit_id: nextActive });
    window._pcWardrobe = r.wardrobe || nextList;
    window._pcActiveOutfitId = r.active_outfit_id || '';
    const activeObj = window._pcWardrobe.find(o => o.id === window._pcActiveOutfitId);
    if (activeObj && document.getElementById('pcOut')) document.getElementById('pcOut').value = activeObj.text;
    closeModal();
    renderPcWardrobeList();
    toast('Гардероб сохранён (точка #' + r.commit_id + ')');
  } catch (e) { toast(e.message, true); }
}

async function deletePcOutfit(idx) {
  const nextList = (window._pcWardrobe || []).map(o => ({ ...o }));
  const removed = nextList.splice(idx, 1)[0];
  const nextActive = removed && window._pcActiveOutfitId === removed.id ? '' : window._pcActiveOutfitId;
  try {
    const r = await apiPost('/panel/api/protagonist/wardrobe', { wardrobe: nextList, active_outfit_id: nextActive });
    window._pcWardrobe = r.wardrobe || nextList;
    window._pcActiveOutfitId = r.active_outfit_id || '';
    renderPcWardrobeList();
    toast('Наряд удалён');
  } catch (e) { toast(e.message, true); }
}

async function switchPcOutfit(oid) {
  try {
    const r = await apiPost('/panel/api/wardrobe/switch', { actor_id: window._pcId || '__protagonist__', outfit_id: oid });
    window._pcActiveOutfitId = oid || '';
    if (r.outfit_text && document.getElementById('pcOut')) document.getElementById('pcOut').value = r.outfit_text;
    renderPcWardrobeList();
    toast(oid ? ('Надет наряд: ' + r.outfit_name) : 'Выбор пресета снят');
  } catch (e) { toast(e.message, true); }
}

function drawPcFacts() {
  const q = (document.getElementById('pcFactSearch')?.value || '').trim().toLowerCase();
  const who = document.getElementById('pcFactWho')?.value || '';
  const list = (window._pcFacts || []).filter(f => {
    if (q && !(f.title||'').toLowerCase().includes(q) && !(f.truth||'').toLowerCase().includes(q)) return false;
    if (who && !(f.known_by || []).includes(who)) return false;
    return true;
  });
  document.getElementById('pcFactList').innerHTML = list.slice(0, 100).map(f => `
    <div class="item-card">
      <div class="item-top">
        <div>
          ${f.is_consolidated ? `<span class="badge accent">📦 Блок (${(f.folded_fact_ids || []).length})</span> ` : ''}
          <span class="badge ${f.public?'ok':'purple'}">${f.public?'публично':'ограничено'}</span>
          <span class="item-title" style="margin-left:6px">${esc(f.title || f.id)}</span>
        </div>
        <div class="btn-row">
          <span style="font-size:12px;color:var(--muted)">Правду знают: ${esc(charNamesList(f.known_by || []))}</span>
          <button class="btn sm" onclick='openPcFactModal(${jsAttr(f)})'>✏️ Править</button>
        </div>
      </div>
      <div class="item-body">${esc(f.truth || f.text || '')}</div>
      ${(f.anchors || []).length ? `<div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap">${f.anchors.map(an => `<span class="badge">⚓ ${esc(an)}</span>`).join('')}</div>` : ''}
      ${(f.versions || []).length ? `<div style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border)">
        <div style="font-size:11.5px;color:var(--warn);font-weight:600;margin-bottom:4px">Версии (полуправда / ложь):</div>
        ${f.versions.map(v => `<div style="font-size:12.5px;margin-bottom:4px"><span class="badge warn">${esc(v.kind || 'half')}</span> <b>${esc(charNamesList(v.heard_by || []))}:</b> ${esc(v.text || '')}</div>`).join('')}
      </div>` : ''}
    </div>
  `).join('') || '<div class="empty">Фактов не найдено</div>';
}

async function savePcStatus() {
  try {
    const r = await apiPost('/panel/api/protagonist/status', {
      appearance: document.getElementById('pcApp').value,
      outfit: document.getElementById('pcOut').value,
      wounds: document.getElementById('pcWnd').value,
      wounds_visible: document.getElementById('pcWndVis').checked,
      abilities: document.getElementById('pcAbil').value,
      abilities_replace_native: document.getElementById('pcAbilReplace').checked,
    });
    toast('Статус протагониста сохранён (точка #' + r.commit_id + ')');
  } catch (e) { toast(e.message, true); }
}

function openReputationModal(existing={}) {
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править круг репутации' : 'Новый круг репутации'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Название круга / фракции</span><input type="text" id="repTitle" value="${esc(existing.title || '')}" placeholder="Например: Рыцари Сейрос"></label>
      <label class="fld"><span>Статус / отношение</span><input type="text" id="repStand" value="${esc(existing.standing || '')}" placeholder="Например: настороженное уважение"></label>
    </div>
    <label class="fld"><span>Что говорят о ${esc(PROTAGONIST_NAME)}</span><textarea id="repText">${esc(existing.text || '')}</textarea></label>
    <label class="fld"><span>Ключевые представители круга</span>${charPickerHtml('repMem', { multi: true, selected: existing.members || [] })}</label>
    <div class="btn-row"><button class="btn primary" onclick="saveReputationForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('repMem');
}
async function saveReputationForm(id) {
  try {
    await apiPost('/panel/api/reputation/save', {
      id: id || undefined,
      title: document.getElementById('repTitle').value,
      standing: document.getElementById('repStand').value,
      text: document.getElementById('repText').value,
      members: cpVal('repMem'),
    });
    closeModal(); toast('Репутация сохранена'); render();
  } catch (e) { toast(e.message, true); }
}

let _pcFactVersDraft = [];

function _renderFactVersionsEditor(containerId, pickerPrefix) {
  const host = document.getElementById(containerId);
  if (!host) return;
  host.innerHTML = (_pcFactVersDraft || []).map((v, idx) => `
    <div class="item-card" style="padding:8px 10px;margin-bottom:8px">
      <div class="btn-row" style="justify-content:space-between;margin-bottom:6px">
        <select style="max-width:170px" onchange="_pcFactVersDraft[${idx}].kind=this.value">
          <option value="half" ${(v.kind||'half')==='half'?'selected':''}>half (полуправда)</option>
          <option value="partial" ${v.kind==='partial'?'selected':''}>partial (частичное)</option>
          <option value="lie" ${v.kind==='lie'?'selected':''}>lie (ложь)</option>
          <option value="rumor" ${v.kind==='rumor'?'selected':''}>rumor (слух)</option>
        </select>
        <button class="btn sm danger" type="button" onclick="_removeFactVersionRow(${idx},'${containerId}','${pickerPrefix}')">✕ Удалить версию</button>
      </div>
      <textarea style="min-height:56px;margin-bottom:6px" placeholder="Что именно слышал(а) этот круг NPC…"
        oninput="_pcFactVersDraft[${idx}].text=this.value">${esc(v.text || '')}</textarea>
      <label class="fld" style="margin-bottom:0"><span style="font-size:11.5px">Кто слышал эту версию</span>
        ${charPickerHtml(pickerPrefix + '_' + idx, { multi: true, selected: v.heard_by || [] })}
      </label>
    </div>
  `).join('') || '<div style="font-size:12px;color:var(--muted);margin-bottom:8px">Отдельных версий пока нет.</div>';
  (_pcFactVersDraft || []).forEach((_, idx) => mountCharPicker(pickerPrefix + '_' + idx));
}

function _syncFactVersionsFromPickers(pickerPrefix) {
  return (_pcFactVersDraft || []).map((v, idx) => ({
    kind: v.kind || 'half',
    text: (v.text || '').trim(),
    heard_by: cpVal(pickerPrefix + '_' + idx),
  })).filter(v => v.text && v.heard_by.length);
}

function _addFactVersionRow(containerId, pickerPrefix) {
  _pcFactVersDraft = (_pcFactVersDraft || []).map((v, idx) => ({
    ...v,
    heard_by: document.getElementById(pickerPrefix + '_' + idx) ? cpVal(pickerPrefix + '_' + idx) : (v.heard_by || []),
  }));
  _pcFactVersDraft.push({ kind: 'partial', text: '', heard_by: [] });
  _renderFactVersionsEditor(containerId, pickerPrefix);
}

function _removeFactVersionRow(idx, containerId, pickerPrefix) {
  _pcFactVersDraft = (_pcFactVersDraft || []).map((v, i) => ({
    ...v,
    heard_by: document.getElementById(pickerPrefix + '_' + i) ? cpVal(pickerPrefix + '_' + i) : (v.heard_by || []),
  }));
  _pcFactVersDraft.splice(idx, 1);
  _renderFactVersionsEditor(containerId, pickerPrefix);
}

function openPcFactModal(existing={}) {
  _pcFactVersDraft = (existing.versions || []).map(v => ({
    kind: v.kind || 'half',
    text: v.text || '',
    heard_by: [...(v.heard_by || v.who || [])],
  }));
  const isBlock = Boolean(existing.is_consolidated);
  openModal(`
    <div class="card-head">
      <h3>${existing.id ? (isBlock ? 'Править блок (арку фактов)' : 'Править факт') : 'Новый факт'} о ${esc(PROTAGONIST_NAME)}</h3>
      <button class="btn sm" onclick="closeModal()">✕</button>
    </div>
    <label class="fld"><span>Название факта / блока</span><input type="text" id="pfTitle" value="${esc(existing.title || '')}"></label>
    <label class="fld"><span>Правда (основной текст)</span><textarea id="pfTruth" style="min-height:110px">${esc(existing.truth || existing.text || '')}</textarea></label>
    <label class="fld"><span>Якоря — ключевые детали (по одному на строку, опционально)</span>
      <textarea id="pfAnchors" style="min-height:68px" placeholder="Например: Лира («медведица»)\nкапитан Абдель\nубежище «Жемчужина»">${esc((existing.anchors || []).join('\n'))}</textarea>
    </label>
    <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer"><input type="checkbox" id="pfPub" style="width:auto" ${existing.public?'checked':''}><span>Публичный факт (известен всем)</span></label>
    <label class="fld"><span>Кто знает полную правду</span>${charPickerHtml('pfWho', { multi: true, selected: existing.known_by || [] })}</label>
    <div style="margin:10px 0 12px">
      <div class="btn-row" style="justify-content:space-between;margin-bottom:6px">
        <span style="font-size:12.5px;font-weight:600">Версии (полуправда / частичное знание / ложь)</span>
        <button class="btn sm" type="button" onclick="_addFactVersionRow('pfVersBox','pfVerWho')">+ Добавить версию</button>
      </div>
      <div id="pfVersBox"></div>
    </div>
    <div class="btn-row"><button class="btn primary" onclick="savePcFact('${esc(existing.id || '')}')">💾 Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('pfWho');
  _renderFactVersionsEditor('pfVersBox', 'pfVerWho');
}
async function savePcFact(existingId='') {
  try {
    const anchors = (document.getElementById('pfAnchors')?.value || '').split('\n').map(s => s.trim()).filter(Boolean);
    const versions = _syncFactVersionsFromPickers('pfVerWho');
    await apiPost('/panel/api/protagonist/fact', {
      id: existingId || undefined,
      title: document.getElementById('pfTitle').value,
      truth: document.getElementById('pfTruth').value,
      anchors,
      public: document.getElementById('pfPub').checked,
      known_by: cpVal('pfWho'),
      versions,
    });
    closeModal(); toast(existingId ? 'Факт / блок обновлён' : 'Факт добавлен'); render();
  } catch (e) { toast(e.message, true); }
}
