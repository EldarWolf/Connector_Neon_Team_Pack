/* ===================== 5. CHARACTERS (DOSSIERS + BONDS + LIVES + BELIEF AUDIT) ===================== */
async function renderCharacters(app) {
  const [data, living] = await Promise.all([apiGet('/panel/api/characters/catalog'), apiGet('/panel/api/living-world')]);
  cache.chars = data.characters || [];
  cache.charCommit = data.commit_id;
  cache.outfitTags = data.outfit_tags || { study: 'Учёба / академия', combat: 'Бой / доспех', casual: 'Город / повседневное', rest: 'Отдых / домашнее', formal: 'Парадное / бал', other: 'Другое' };
  cache.gearTags = data.gear_tags || { combat: 'Бой', training: 'Тренировка', stealth: 'Скрытое', travel: 'Поход', everyday: 'Повседневное' };
  cache.living = living;
  if (!selectedCharId && cache.chars.length) selectedCharId = cache.chars[0].id;
  const auditCount = (living.belief_audit || []).length;

  app.innerHTML = `
    <div class="subtabs">
      <button class="subtab ${charSubtab==='roster'?'active':''}" onclick="charSubtab='roster';render()">👤 Досье NPC (${cache.chars.length})</button>
      <button class="subtab ${charSubtab==='bonds'?'active':''}" onclick="charSubtab='bonds';render()">🤝 Отношения NPC↔NPC (${(living.bonds||[]).length})</button>
      <button class="subtab ${charSubtab==='lives'?'active':''}" onclick="charSubtab='lives';render()">🌿 Чем живут NPC (${(living.lives||[]).length})</button>
      <button class="subtab ${charSubtab==='belief_audit'?'active':''}" onclick="charSubtab='belief_audit';render()">🧹 Аудит убеждений ${auditCount ? `<span class="badge warn">${auditCount}</span>` : ''}</button>
    </div>
    <div id="charTabBody"></div>
  `;
  const body = document.getElementById('charTabBody');

  if (charSubtab === 'roster') {
    body.innerHTML = `
      <div class="master-detail">
        <div class="list-pane">
          <div class="list-search"><input type="text" id="charSearch" placeholder="Поиск персонажа…" oninput="renderCharList()"></div>
          <div id="charList" class="list-scroll"></div>
        </div>
        <div id="charDetail"></div>
      </div>`;
    renderCharList();
    renderCharDetail();
  } else if (charSubtab === 'bonds') {
    const bonds = living.bonds || [];
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>🤝 Отношения между NPC (${bonds.length})</h3>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('bonds')">✨ Предложить связи</button>
            <button class="btn sm primary" onclick="openBondModal()">+ Добавить связь</button>
          </div>
        </div>
        ${bonds.length ? bonds.map(b => {
          const a = b.actor_a || b.from || '';
          const c = b.actor_b || b.to || '';
          return `
          <div class="item-card">
            <div class="item-top">
              <div>
                <span class="badge accent" style="cursor:pointer" onclick="go('characters',{charId:'${esc(a)}'})">${esc(charName(a))}</span>
                <span style="margin:0 4px">↔</span>
                <span class="badge purple" style="cursor:pointer" onclick="go('characters',{charId:'${esc(c)}'})">${esc(charName(c))}</span>
                ${b.tone ? `<span class="badge">${esc(b.tone)}</span>` : ''}
              </div>
              <div class="btn-row">
                <button class="btn sm" onclick='openBondModal(${jsAttr(b)})'>✏️ Править</button>
                <button class="btn sm danger" title="Удалить связь" onclick='deleteBond(${jsAttr(b.id || "")})'>🗑️</button>
              </div>
            </div>
            <div class="item-body">${esc(b.summary || b.text || '')}</div>
          </div>`;
        }).join('') : '<div class="empty">Связей NPC↔NPC пока нет — добавь вручную или нажми «✨ Предложить»</div>'}
      </div>`;
  } else if (charSubtab === 'lives') {
    const lives = living.lives || [];
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>🌿 Чем живут NPC за кадром (${lives.length})</h3>
          <div class="btn-row">
            <button class="btn sm purple" onclick="openSuggestModal('lives')">✨ Предложить</button>
            <button class="btn sm primary" onclick="openLifeModal()">+ Добавить фокус</button>
          </div>
        </div>
        ${lives.length ? lives.map(l => `
          <div class="item-card">
            <div class="item-top">
              <div>
                <span class="item-title" style="cursor:pointer" onclick="go('characters',{charId:'${esc(l.actor_id)}'})">👤 ${esc(charName(l.actor_id))}</span>
                <span class="badge ok">${esc(l.status || 'active')}</span>
              </div>
              <div class="btn-row">
                <button class="btn sm" onclick='openLifeModal(${jsAttr(l)})'>✏️ Править</button>
                <button class="btn sm danger" title="Удалить фокус" onclick='deleteLife(${jsAttr(l.actor_id || "")})'>🗑️</button>
              </div>
            </div>
            <div class="item-body">${esc(l.current_focus || '')}</div>
            ${l.notes ? `<div class="item-meta"><span>${esc(l.notes)}</span></div>` : ''}
          </div>
        `).join('') : '<div class="empty">Фокусов жизни NPC пока нет</div>'}
      </div>`;
  } else if (charSubtab === 'belief_audit') {
    const rep = living.belief_audit || [];
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h3>🧹 Аудит убеждений NPC</h3>
            <div style="font-size:12.5px;color:var(--muted)">Поиск перегруженных (>20 убеждений), слишком длинных (>260 симв.) и дублирующихся записей</div>
          </div>
          <button class="btn sm" onclick="openSuggestJobsModal()">📋 Черновики сжатия</button>
        </div>
        ${rep.length ? rep.map(r => `
          <div class="item-card">
            <div class="item-top">
              <div>
                <span class="item-title" style="cursor:pointer" onclick="go('characters',{charId:'${esc(r.actor_id)}'})">👤 ${esc(charName(r.actor_id))}</span>
                <span class="badge warn">${r.active_count} активных · ${r.flags.length} замечаний</span>
              </div>
              <button class="btn sm primary" onclick="compressActorBeliefs('${esc(r.actor_id)}')">🗜️ Сжать убеждения</button>
            </div>
            <div class="item-meta">${r.flags.slice(0, 6).map(f => `<span class="chip">${esc(f.kind)}: ${esc(f.detail)}</span>`).join('')}</div>
          </div>
        `).join('') : '<div class="empty">Замечаний по убеждениям нет — все списки чистые!</div>'}
      </div>`;
  }
}

function renderCharList() {
  const q = (document.getElementById('charSearch')?.value || '').trim().toLowerCase();
  const list = (cache.chars || []).filter(c => !q || c.name.toLowerCase().includes(q) || c.id.toLowerCase().includes(q));
  const groups = {};
  list.forEach(c => { const g = c.group_label || 'Прочие'; (groups[g] = groups[g] || []).push(c); });
  let html = '';
  Object.keys(groups).sort().forEach(g => {
    html += `<div class="group-hdr"><span>${esc(g)}</span><span>${groups[g].length}</span></div>`;
    groups[g].forEach(c => {
      const bCount = Object.values(c.beliefs || {}).filter(b=>!b?.conflict_id).length;
      const hCount = (c.hooks || []).filter(h => h.status === 'active' || h.status === 'touched').length;
      html += `
        <div class="char-row ${c.id === selectedCharId ? 'active' : ''}" onclick="selectedCharId='${esc(c.id)}';renderCharList();renderCharDetail()">
          <span style="color:${c.has_sheet?'var(--ok)':'var(--muted)'}">●</span>
          <span>${esc(c.name)}</span>
          <span class="char-meta">${bCount}у · ${hCount}п</span>
        </div>`;
    });
  });
  document.getElementById('charList').innerHTML = html || '<div class="empty">Никого не найдено</div>';
}

function addressFields(address) {
  if (!address) return '';
  return `
    <div class="item-card" style="margin:0 0 12px">
      <div class="item-title" style="margin-bottom:10px">Как NPC обращается к герою · ${esc(PROTAGONIST_NAME)}</div>
      <div style="display:flex;gap:12px;flex-wrap:wrap">
        <label class="fld" style="flex:1 1 144px"><span>Форма общения</span>
          <select id="chAddressMode">
            ${[['informal','Ты'],['situational','По ситуации'],['formal','Вы']].map(([value,label])=>
              `<option value="${value}"${address.mode===value?' selected':''}>${label}</option>`).join('')}
          </select>
        </label>
        <label class="fld" style="flex:3 1 230px;min-width:0"><span>Обращения через запятую</span>
          <input type="text" id="chAddressNames" maxlength="320" placeholder="Имя, прозвище, титул" value="${esc(address.names.join(', '))}">
        </label>
      </div>
      <div style="color:var(--muted);font-size:12px;line-height:1.55">Для этого NPC разрешены только перечисленные варианты. Можно отвечать без обращения. Пустое поле снимает ограничение на имена.</div>
    </div>`;
}

function renderCharDetail() {
  const el = document.getElementById('charDetail');
  const c = (cache.chars || []).find(x => x.id === selectedCharId);
  if (!c) { el.innerHTML = '<div class="card"><div class="empty">Выбери персонажа слева</div></div>'; return; }
  const beliefs = Object.entries(c.beliefs || {}).filter(([,b])=>!b?.conflict_id);
  const hooks = c.hooks || [];
  const contacts = c.contacts || [];
  const life = ((cache.living && cache.living.lives) || []).find(l => l.actor_id === c.id);

  el.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div><h2>${esc(c.name)} <span class="badge">${esc(c.id)}</span> <span class="badge accent">${esc(c.group_label)}</span></h2></div>
        <button class="btn primary" onclick='saveCharSheet(${jsAttr(c.id)},this)'>💾 Сохранить досье</button>
      </div>
      <label class="fld"><span>Имя</span><input type="text" id="chName" value="${esc(c.name)}"></label>
      ${addressFields(c.protagonist_address)}
      <label class="fld"><span>Описание и характер</span><textarea id="chSum">${esc(c.summary)}</textarea></label>
      <label class="fld"><span>Отношение к ${esc(PROTAGONIST_NAME)}</span><textarea id="chRel" style="min-height:64px">${esc(c.relationship)}</textarea></label>
      <label class="fld"><span>Текущая цель / фокус NPC</span><input type="text" id="chGoal" value="${esc(c.current_goal)}"></label>
    </div>

    <div class="two-col">
      <div class="card">
        <div class="card-head"><h3>🤝 Знакомства (${contacts.length})</h3></div>
        ${contacts.length ? contacts.map(ct => `
          <div class="item-card" style="padding:8px 10px;margin-bottom:6px">
            <div class="item-top" style="margin-bottom:2px">
              <span class="item-title" style="cursor:pointer;font-size:13px" onclick="go('characters',{charId:'${esc(ct.other)}'})">👤 ${esc(charName(ct.other))}</span>
              <span class="badge">${esc(ct.status || 'known')}</span>
            </div>
            ${ct.note ? `<div style="font-size:12px;color:var(--muted)">${esc(ct.note)}</div>` : ''}
          </div>
        `).join('') : '<div class="empty" style="padding:14px">Знакомства ещё не отмечены</div>'}
      </div>

      <div class="card">
        <div class="card-head">
          <h3>🌿 Чем живёт за кадром</h3>
          <button class="btn sm" onclick='openLifeModal(${JSON.stringify(life || { actor_id: c.id })})'>✏️ Править</button>
        </div>
        ${life && life.current_focus ? `<div class="item-body" style="font-size:13px">${esc(life.current_focus)}</div>${life.notes ? `<div class="item-meta"><span>${esc(life.notes)}</span></div>` : ''}` : '<div class="empty" style="padding:14px">Фокус не задан</div>'}
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>Основа персонажа (подмена нативного досье AIR)</h3>
          <div style="font-size:12px;color:var(--muted)">Когда включено — вырезает Personality/Background из AIR и подставляет твои 3 поля</div>
        </div>
        <button class="btn primary sm" onclick="saveCharBaseline('${esc(c.id)}')">💾 Сохранить основу</button>
      </div>
      <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer">
        <input type="checkbox" id="blEn" style="width:auto" ${(c.baseline && c.baseline.enabled)?'checked':''}>
        <b>Включить подмену досье AIR для этого NPC</b>
      </label>
      <label class="fld"><span>Базовый характер</span><textarea id="blChar" style="min-height:64px">${esc((c.baseline && c.baseline.character) || '')}</textarea></label>
      <label class="fld"><span>Манера речи</span><textarea id="blSpeech" style="min-height:52px">${esc((c.baseline && c.baseline.speech) || '')}</textarea></label>
      <label class="fld"><span>Предыстория</span><textarea id="blBg" style="min-height:64px">${esc((c.baseline && c.baseline.background) || '')}</textarea></label>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>👗 Внешность и гардероб (подмена описания из AIR)</h3>
          <div style="font-size:12px;color:var(--muted)">Отделяет постоянную внешность от одежды — чтобы на заданиях и после покупок не лезла школьная форма из AIR</div>
        </div>
        <div class="btn-row">
          <button class="btn sm purple" onclick='extractCharAirVisual(${jsAttr(c.id)}, this)'>📥 Вытянуть из AIR</button>
          <button class="btn sm" onclick='openCharOutfitModal(${jsAttr(c.id)})'>+ Наряд</button>
          <button class="btn primary sm" onclick='saveCharVisual(${jsAttr(c.id)})'>💾 Сохранить внешность и гардероб</button>
        </div>
      </div>
      <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer">
        <input type="checkbox" id="visEn" style="width:auto" ${(c.baseline && c.baseline.visual_override_enabled)?'checked':''}>
        <b>Включить подмену внешности и одежды из AIR для этого NPC</b>
      </label>
      <label class="fld"><span>Постоянная внешность (лицо, тело, волосы, шрамы — без одежды)</span><textarea id="visApp" style="min-height:76px">${esc((c.baseline && c.baseline.appearance) || '')}</textarea></label>
      <div id="visWardrobeList"></div>
      <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border)">
        <div class="card-head" style="margin-bottom:8px">
          <div style="font-size:13.5px;font-weight:700">⚔️ Снаряжение и оружие (галочки поверх наряда)</div>
          <button class="btn sm" type="button" onclick='openCharGearModal(${jsAttr(c.id)})'>+ Предмет</button>
        </div>
        <div id="visGearList"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>Убеждения (${beliefs.length})</h3>
        <div class="btn-row">
          ${beliefs.length >= 10 ? `<button class="btn sm warn" onclick="compressActorBeliefs('${esc(c.id)}')">🗜️ Сжать убеждения</button>` : ''}
          <button class="btn sm primary" onclick="openBeliefModal('${esc(c.id)}')">+ Добавить убеждение</button>
        </div>
      </div>
      ${beliefs.length ? beliefs.map(([bid, b]) => `
        <div class="item-card">
          <div class="item-top">
            <span class="badge purple">${esc(b.belief_kind || 'fact')}</span>
            <div class="btn-row">
              <button class="btn sm" onclick='openBeliefModal(${jsAttr(c.id)}, ${jsAttr(bid)}, ${jsAttr(b)})'>✏️ Править</button>
              <button class="btn sm bad" onclick="deleteBelief('${esc(c.id)}','${esc(bid)}')">Удалить</button>
            </div>
          </div>
          <div class="item-body">${esc(b.text || '')}</div>
          <div class="item-meta">
            ${b.available_from ? `<span>📅 С ${esc(b.available_from)}</span>` : ''}
            ${b.origin ? `<span>Источник: ${esc(b.origin)}</span>` : ''}
            ${b.evidence ? `<span>Цитата: «${esc(b.evidence)}»</span>` : ''}
          </div>
        </div>
      `).join('') : '<div class="empty">Убеждений пока нет</div>'}
    </div>

    <div class="card">
      <div class="card-head">
        <h3>Поводы и инициативы NPC (${hooks.length})</h3>
        <div class="btn-row">
          <button class="btn sm purple" onclick="openSuggestModal('hooks','${esc(c.id)}')">✨ Предложить</button>
          <button class="btn sm primary" onclick="openHookModal('${esc(c.id)}')">+ Новый повод</button>
        </div>
      </div>
      ${hooks.length ? hooks.map(h => renderHookItem(h)).join('') : '<div class="empty">У этого персонажа нет поводов</div>'}
    </div>
  `;
  initCharWardrobeDraft(c);
  initCharGearDraft(c);
}

let _charWardrobeDraft = { actorId: '', items: [], activeId: '' };
let _charGearDraft = { actorId: '', items: [] };

function gearTagLabel(tag) {
  const tags = cache.gearTags || { combat: 'Бой', training: 'Тренировка', stealth: 'Скрытое', travel: 'Поход', everyday: 'Повседневное' };
  return tags[tag] || tag;
}

function initCharGearDraft(c) {
  const bl = (c && c.baseline) || {};
  const items = Array.isArray(bl.gear) ? bl.gear.map(g => ({ ...g, tags: [...(g.tags || [])] })) : [];
  _charGearDraft = { actorId: c ? c.id : '', items };
  renderCharGearList();
}

function renderCharGearList() {
  const host = document.getElementById('visGearList');
  if (!host) return;
  const d = _charGearDraft || { actorId: '', items: [] };
  if (!d.items.length) {
    host.innerHTML = '<div class="empty" style="padding:10px">Снаряжения пока нет — добавь оружие, щит, панцирь или плащ кнопкой «+ Предмет».</div>';
    return;
  }
  host.innerHTML = d.items.map((g, idx) => `
    <div class="item-card" style="padding:8px 10px;margin-bottom:6px;${g.equipped ? 'border-color:var(--ok);' : ''}">
      <div class="item-top" style="align-items:center">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex:1;min-width:0">
          <input type="checkbox" style="width:auto" ${g.equipped ? 'checked' : ''} onchange='toggleCharGearItem(${jsAttr(d.actorId)}, ${jsAttr(g.id)}, this.checked)'>
          <span class="item-title" style="font-size:13px">${esc(g.name || 'Предмет')}</span>
          ${g.hidden ? '<span class="badge warn">скрыто</span>' : ''}
          ${(g.tags || []).map(t => `<span class="badge accent">${esc(gearTagLabel(t))}</span>`).join('')}
        </label>
        <div class="btn-row">
          <button class="btn sm" type="button" onclick='openCharGearModal(${jsAttr(d.actorId)}, ${idx})'>✏️</button>
          <button class="btn sm bad" type="button" onclick="deleteCharGearItem(${idx})">🗑️</button>
        </div>
      </div>
      ${g.text ? `<div class="item-body" style="font-size:12.5px;margin-left:24px">${esc(g.text)}</div>` : ''}
    </div>
  `).join('');
}

async function persistCharGearQuiet(aid, toastMsg) {
  const d = _charGearDraft;
  const items = d.actorId === aid ? d.items : [];
  try {
    const r = await apiPost('/panel/api/character/gear', { actor_id: aid, gear: items });
    const c = (cache.chars || []).find(x => x.id === aid);
    if (c) {
      c.baseline = { ...(c.baseline || {}), gear: items.map(g => ({ ...g, tags: [...(g.tags || [])] })) };
    }
    if (toastMsg) toast(toastMsg + ' (точка #' + r.commit_id + ')');
  } catch (e) { toast(e.message, true); }
}

async function toggleCharGearItem(aid, itemId, equipped) {
  const item = (_charGearDraft.items || []).find(g => g.id === itemId);
  if (item) item.equipped = !!equipped;
  renderCharGearList();
  try {
    const r = await apiPost('/panel/api/gear/toggle', { actor_id: aid, item_id: itemId, equipped: !!equipped });
    const c = (cache.chars || []).find(x => x.id === aid);
    if (c && c.baseline && Array.isArray(c.baseline.gear)) {
      const target = c.baseline.gear.find(g => g.id === itemId);
      if (target) target.equipped = !!equipped;
    }
    toast((equipped ? 'Надето: ' : 'Снято: ') + (r.item_name || ''));
  } catch (e) { toast(e.message, true); }
}

function openCharGearModal(actorId, idx = -1) {
  const existing = idx >= 0 ? (_charGearDraft.items[idx] || {}) : { tags: ['combat'], hidden: false, equipped: true };
  const tags = cache.gearTags || { combat: 'Бой', training: 'Тренировка', stealth: 'Скрытое', travel: 'Поход', everyday: 'Повседневное' };
  const selTags = new Set(existing.tags || []);
  openModal(`
    <div class="card-head"><h3>${idx >= 0 ? 'Править предмет' : 'Новый предмет снаряжения'} (${esc(charName(actorId))})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Название</span><input type="text" id="cgName" value="${esc(existing.name || '')}" placeholder="Например: Боевое копьё или Колчан со стрелами"></label>
    <label class="fld"><span>Краткое описание</span><textarea id="cgText" style="min-height:80px">${esc(existing.text || '')}</textarea></label>
    <div class="fld"><span>Теги (для кнопок быстрого снаряжения сцены)</span>
      <div class="btn-row" style="margin-top:4px;flex-wrap:wrap">
        ${Object.entries(tags).map(([k, lbl]) => `
          <label style="display:flex;align-items:center;gap:5px;cursor:pointer;font-size:13px">
            <input type="checkbox" class="cgTagCb" value="${esc(k)}" style="width:auto" ${selTags.has(k) ? 'checked' : ''}>
            <span>${esc(lbl)}</span>
          </label>`).join('')}
      </div>
    </div>
    <label style="display:flex;align-items:center;gap:8px;margin-bottom:12px;cursor:pointer">
      <input type="checkbox" id="cgHidden" style="width:auto" ${existing.hidden ? 'checked' : ''}>
      <span>Скрыто под одеждой (не видно NPC на вид и не рисуется на иллюстрациях)</span>
    </label>
    <div class="btn-row">
      <button class="btn primary" type="button" onclick="applyCharGearModal(${idx})">${idx >= 0 ? 'Сохранить' : 'Добавить'}</button>
      <button class="btn" type="button" onclick="closeModal()">Отмена</button>
    </div>
  `);
}

function applyCharGearModal(idx) {
  const name = (document.getElementById('cgName').value || '').trim();
  const text = (document.getElementById('cgText').value || '').trim();
  if (!name && !text) { toast('Укажи название или описание предмета', true); return; }
  const tags = Array.from(document.querySelectorAll('.cgTagCb:checked')).map(el => el.value);
  const hidden = !!document.getElementById('cgHidden').checked;
  const d = _charGearDraft;
  const gid = idx >= 0 && d.items[idx] ? d.items[idx].id : ('gear_' + Math.random().toString(36).slice(2, 10));
  const equipped = idx >= 0 && d.items[idx] ? !!d.items[idx].equipped : true;
  const rec = { id: gid, name: name || 'Предмет', text, tags, hidden, equipped };
  if (idx >= 0) d.items[idx] = rec;
  else d.items.push(rec);
  closeModal();
  renderCharGearList();
  if (d.actorId) {
    persistCharGearQuiet(d.actorId, idx >= 0 ? 'Предмет обновлён и сохранён' : 'Предмет добавлен и сохранён');
  }
}

function deleteCharGearItem(idx) {
  const d = _charGearDraft;
  d.items.splice(idx, 1);
  renderCharGearList();
  if (d.actorId) {
    persistCharGearQuiet(d.actorId, 'Предмет удалён');
  }
}

function outfitTagLabel(tag) {
  const tags = cache.outfitTags || {
    study: 'Учёба / академия',
    combat: 'Бой / доспех',
    casual: 'Город / повседневное',
    rest: 'Отдых / домашнее',
    formal: 'Парадное / бал',
    other: 'Другое',
  };
  return tags[tag] || tag || 'Другое';
}

function outfitTagOptions(selected) {
  const tags = cache.outfitTags || {
    study: 'Учёба / академия',
    combat: 'Бой / доспех',
    casual: 'Город / повседневное',
    rest: 'Отдых / домашнее',
    formal: 'Парадное / бал',
    other: 'Другое',
  };
  return Object.entries(tags).map(([k, lbl]) =>
    `<option value="${esc(k)}" ${(selected || 'other') === k ? 'selected' : ''}>${esc(lbl)}</option>`
  ).join('');
}

function initCharWardrobeDraft(c) {
  const bl = (c && c.baseline) || {};
  const items = Array.isArray(bl.wardrobe) ? bl.wardrobe.map(o => ({ ...o })) : [];
  _charWardrobeDraft = {
    actorId: c ? c.id : '',
    items,
    activeId: String(bl.active_outfit_id || ''),
  };
  renderCharWardrobeList();
}

function renderCharWardrobeList() {
  const host = document.getElementById('visWardrobeList');
  if (!host) return;
  const d = _charWardrobeDraft || { actorId: '', items: [], activeId: '' };
  if (!d.items.length) {
    host.innerHTML = '<div class="empty" style="padding:12px">Нарядов пока нет — добавь вручную кнопкой «+ Наряд» или нажми «📥 Вытянуть из AIR».</div>';
    return;
  }
  host.innerHTML = d.items.map((o, idx) => {
    const isActive = d.activeId && d.activeId === o.id;
    return `
      <div class="item-card" style="padding:10px 12px;margin-bottom:8px;${isActive ? 'border-color:var(--ok);' : ''}">
        <div class="item-top">
          <div>
            ${isActive ? '<span class="badge ok">✓ Надето</span> ' : ''}
            <span class="badge accent">${esc(outfitTagLabel(o.tag))}</span>
            <span class="item-title" style="margin-left:6px;font-size:13.5px">${esc(o.name || 'Без названия')}</span>
          </div>
          <div class="btn-row">
            ${isActive ? `<button class="btn sm" type="button" onclick="setCharOutfitDraftActive('')">Снять выбор</button>` : `<button class="btn sm ok" type="button" onclick='setCharOutfitDraftActive(${jsAttr(o.id)})'>Надеть</button>`}
            <button class="btn sm" type="button" onclick='openCharOutfitModal(${jsAttr(d.actorId)}, ${idx})'>✏️</button>
            <button class="btn sm bad" type="button" onclick="deleteCharOutfitDraft(${idx})">🗑️</button>
          </div>
        </div>
        <div class="item-body" style="font-size:13px">${esc(o.text || '')}</div>
      </div>`;
  }).join('');
}

async function persistCharVisualQuiet(aid, toastMsg) {
  const d = _charWardrobeDraft;
  const items = d.actorId === aid ? d.items : [];
  const activeId = d.actorId === aid ? d.activeId : '';
  const enabled = !!document.getElementById('visEn')?.checked;
  const appearance = document.getElementById('visApp')?.value ?? '';
  try {
    const r = await apiPost('/panel/api/character/visual', {
      actor_id: aid,
      visual_override_enabled: enabled,
      appearance,
      wardrobe: items,
      active_outfit_id: activeId,
    });
    const c = (cache.chars || []).find(x => x.id === aid);
    if (c) {
      c.baseline = {
        ...(c.baseline || {}),
        visual_override_enabled: enabled,
        appearance,
        wardrobe: items.map(o => ({ ...o })),
        active_outfit_id: activeId,
      };
    }
    if (toastMsg) toast(toastMsg + ' (точка #' + r.commit_id + ')');
  } catch (e) { toast(e.message, true); }
}

function setCharOutfitDraftActive(oid) {
  _charWardrobeDraft.activeId = oid || '';
  renderCharWardrobeList();
  if (_charWardrobeDraft.actorId) {
    persistCharVisualQuiet(_charWardrobeDraft.actorId, oid ? 'Наряд надет и сохранён' : 'Выбор наряда снят');
  }
}

function deleteCharOutfitDraft(idx) {
  const d = _charWardrobeDraft;
  const removed = d.items.splice(idx, 1)[0];
  if (removed && d.activeId === removed.id) d.activeId = '';
  renderCharWardrobeList();
  if (d.actorId) {
    persistCharVisualQuiet(d.actorId, 'Наряд удалён');
  }
}

function openCharOutfitModal(actorId, idx = -1) {
  const existing = idx >= 0 ? (_charWardrobeDraft.items[idx] || {}) : {};
  openModal(`
    <div class="card-head"><h3>${idx >= 0 ? 'Править наряд' : 'Новый наряд'} (${esc(charName(actorId))})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Название наряда</span><input type="text" id="coName" value="${esc(existing.name || '')}" placeholder="Например: Классовый доспех"></label>
      <label class="fld"><span>Тег (для быстрого переодевания сцены)</span><select id="coTag">${outfitTagOptions(existing.tag)}</select></label>
    </div>
    <label class="fld"><span>Описание одежды, доспеха и аксессуаров</span><textarea id="coText" style="min-height:110px" placeholder="Полное описание наряда…">${esc(existing.text || '')}</textarea></label>
    <div class="btn-row">
      <button class="btn primary" type="button" onclick="applyCharOutfitModal(${idx})">${idx >= 0 ? 'Обновить' : 'Добавить в гардероб'}</button>
      <button class="btn" type="button" onclick="closeModal()">Отмена</button>
    </div>
  `);
}

function applyCharOutfitModal(idx) {
  const name = (document.getElementById('coName').value || '').trim();
  const tag = document.getElementById('coTag').value || 'other';
  const text = (document.getElementById('coText').value || '').trim();
  if (!name && !text) { toast('Укажи название или описание наряда', true); return; }
  const d = _charWardrobeDraft;
  const oid = idx >= 0 && d.items[idx] ? d.items[idx].id : ('out_' + Math.random().toString(36).slice(2, 10));
  const rec = { id: oid, name: name || 'Без названия', tag, text };
  if (idx >= 0) d.items[idx] = rec;
  else {
    d.items.push(rec);
    if (!d.activeId) d.activeId = oid;
  }
  closeModal();
  renderCharWardrobeList();
  if (d.actorId) {
    persistCharVisualQuiet(d.actorId, idx >= 0 ? 'Наряд обновлён и сохранён' : 'Наряд добавлен и сохранён');
  }
}

async function saveCharVisual(aid) {
  const d = _charWardrobeDraft;
  const gd = _charGearDraft;
  try {
    const payload = {
      actor_id: aid,
      visual_override_enabled: document.getElementById('visEn').checked,
      appearance: document.getElementById('visApp').value,
      wardrobe: d.actorId === aid ? d.items : [],
      active_outfit_id: d.actorId === aid ? d.activeId : '',
    };
    if (gd.actorId === aid) payload.gear = gd.items;
    const r = await apiPost('/panel/api/character/visual', payload);
    toast('Внешность, гардероб и снаряжение сохранены (точка #' + r.commit_id + ')');
    render();
  } catch (e) { toast(e.message, true); }
}

async function extractCharAirVisual(aid, btn) {
  if (btn) { btn.disabled = true; btn.textContent = 'Разбираю AIR…'; }
  try {
    const res = await apiPost('/panel/api/character/visual/extract-air', { actor_id: aid });
    const visApp = document.getElementById('visApp');
    if (visApp) visApp.value = res.appearance || '';
    const visEn = document.getElementById('visEn');
    if (visEn) visEn.checked = true;
    const d = _charWardrobeDraft;
    if (res.outfit && res.outfit.text) {
      const oid = 'out_' + Math.random().toString(36).slice(2, 10);
      d.items.unshift({
        id: oid,
        name: res.outfit.name || 'Базовый (из AIR)',
        tag: res.outfit.tag || 'other',
        text: res.outfit.text,
      });
      d.activeId = oid;
    }
    if (Array.isArray(res.gear) && res.gear.length && _charGearDraft.actorId === aid) {
      res.gear.forEach(g => {
        _charGearDraft.items.push({
          id: 'gear_' + Math.random().toString(36).slice(2, 10),
          name: g.name || 'Предмет',
          text: g.text || '',
          tags: Array.isArray(g.tags) ? g.tags : ['combat'],
          hidden: !!g.hidden,
          equipped: g.equipped !== false,
        });
      });
      renderCharGearList();
    }
    renderCharWardrobeList();
    toast('Вытянуто из AIR — проверь и нажми «Сохранить внешность и гардероб»');
  } catch (e) {
    toast('Ошибка импорта из AIR: ' + e.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '📥 Вытянуть из AIR'; }
  }
}

async function compressActorBeliefs(actorId) {
  toast('Готовим черновик сжатия убеждений для ' + charName(actorId) + '…');
  try {
    const res = await apiPost('/panel/api/belief/compress', { actor_id: actorId, target_max: 12 });
    const d = res.draft || {};
    openModal(`
      <div class="card-head"><h3>🗜️ Сжатие убеждений: ${esc(charName(actorId))}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
      <div style="font-size:13px;margin-bottom:10px">Было: <b>${d.before_count ?? '?'}</b> → Станет: <b>${(d.beliefs || []).length}</b></div>
      ${(d.beliefs || []).map(b => `<div class="item-card" style="padding:8px 10px"><span class="badge purple">${esc(b.belief_kind||'fact')}</span> ${esc(b.text)}</div>`).join('')}
      <div class="btn-row" style="margin-top:12px">
        <button class="btn primary" onclick="acceptBeliefCompress('${esc(d.job_id)}')">✓ Принять сжатый список</button>
        <button class="btn" onclick="closeModal()">Отмена</button>
      </div>
    `, true);
  } catch (e) { toast('Ошибка сжатия: ' + e.message, true); }
}
async function acceptBeliefCompress(jobId) {
  try {
    const r = await apiPost('/panel/api/belief/compress-accept', { job_id: jobId });
    closeModal(); toast('Убеждения сжаты (точка #' + r.commit_id + ')'); render();
  } catch (e) { toast(e.message, true); }
}

function openBondModal(existing={}) {
  const a = existing.actor_a || existing.from || '';
  const b = existing.actor_b || existing.to || '';
  openModal(`
    <div class="card-head"><h3>${existing.id ? 'Править связь NPC↔NPC' : 'Новая связь NPC↔NPC'}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div class="two-col">
      <label class="fld"><span>Первый персонаж</span>${charPickerHtml('bdA', { multi: false, selected: a ? [a] : [] })}</label>
      <label class="fld"><span>Второй персонаж</span>${charPickerHtml('bdB', { multi: false, selected: b ? [b] : [] })}</label>
    </div>
    <label class="fld"><span>Тон отношений</span><select id="bdTone"><option value="neutral" ${existing.tone==='neutral'?'selected':''}>Нейтральный</option><option value="warm" ${existing.tone==='warm'?'selected':''}>Тёплый / дружеский</option><option value="tense" ${existing.tone==='tense'?'selected':''}>Напряжённый</option><option value="rival" ${existing.tone==='rival'?'selected':''}>Соперничество / конфликт</option></select></label>
    <label class="fld"><span>Суть отношений</span><textarea id="bdSum">${esc(existing.summary || existing.text || '')}</textarea></label>
    <div class="btn-row"><button class="btn primary" onclick="saveBondForm('${esc(existing.id || '')}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `, true);
  mountCharPicker('bdA');
  mountCharPicker('bdB');
}
async function saveBondForm(id) {
  try {
    await apiPost('/panel/api/bond/save', {
      id: id || undefined,
      actor_a: cpVal('bdA'),
      actor_b: cpVal('bdB'),
      tone: document.getElementById('bdTone').value,
      summary: document.getElementById('bdSum').value,
    });
    closeModal(); toast('Связь NPC сохранена'); render();
  } catch (e) { toast(e.message, true); }
}
async function deleteBond(id) {
  if (!id || !confirm('Удалить эту связь NPC↔NPC?')) return;
  try { await apiPost('/panel/api/bond/delete', { id }); toast('Связь удалена'); render(); }
  catch (e) { toast(e.message, true); }
}

function openLifeModal(existing={}) {
  openModal(`
    <div class="card-head"><h3>Фокус жизни NPC за кадром</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Персонаж</span>${charPickerHtml('lfActor', { multi: false, selected: existing.actor_id ? [existing.actor_id] : [] })}</label>
    <label class="fld"><span>Чем сейчас занят / к чему стремится</span><textarea id="lfFocus">${esc(existing.current_focus || '')}</textarea></label>
    <label class="fld"><span>Заметки (необязательно)</span><input type="text" id="lfNotes" value="${esc(existing.notes || '')}"></label>
    <div class="btn-row"><button class="btn primary" onclick="saveLifeForm()">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
  mountCharPicker('lfActor');
}
async function saveLifeForm() {
  try {
    await apiPost('/panel/api/life/save', {
      actor_id: cpVal('lfActor'),
      current_focus: document.getElementById('lfFocus').value,
      notes: document.getElementById('lfNotes').value,
    });
    closeModal(); toast('Фокус NPC сохранён'); render();
  } catch (e) { toast(e.message, true); }
}
async function deleteLife(actorId) {
  if (!actorId || !confirm('Удалить фокус жизни для ' + charName(actorId) + '?')) return;
  try { await apiPost('/panel/api/life/delete', { actor_id: actorId }); toast('Фокус удалён'); render(); }
  catch (e) { toast(e.message, true); }
}

function characterChanges(c) {
  // The catalog merges several legacy sources. Never write those previews back
  // into the sheet when the user only changed how the NPC addresses the hero.
  const changes = {};
  for (const [key,id] of Object.entries({name:'chName',summary:'chSum',relationship:'chRel',current_goal:'chGoal'})) {
    const field = document.getElementById(id);
    if (field.value !== field.defaultValue) changes[key] = field.value;
  }
  const address = c.protagonist_address;
  if (address) {
    const mode = document.getElementById('chAddressMode').value;
    const names = document.getElementById('chAddressNames').value;
    if (mode !== address.mode || names !== address.names.join(', ')) changes.protagonist_address = {mode,names};
  }
  return changes;
}

async function saveCharSheet(aid, button) {
  if (button.disabled) return;
  const c = cache.chars.find(ch=>ch.id===aid);
  if (!c || selectedCharId!==aid) return;
  const changes = characterChanges(c);
  if (!Object.keys(changes).length) { toast('Нет изменений'); return; }
  button.disabled = true;
  try {
    const r = await apiPost('/panel/api/character/save', {
      id: aid, expected_commit: cache.charCommit, ...changes,
    });
    setTopbarCommit(r.commit_id);
    toast('Досье сохранено (точка #' + r.commit_id + ')');
    if (button.isConnected) await render();
  } catch (e) { toast(e.message, true); }
  finally { button.disabled = false; }
}
async function saveCharBaseline(aid) {
  try {
    const r = await apiPost('/panel/api/character/baseline', {
      actor_id: aid,
      enabled: document.getElementById('blEn').checked,
      character: document.getElementById('blChar').value,
      speech: document.getElementById('blSpeech').value,
      background: document.getElementById('blBg').value,
    });
    toast('Основа персонажа сохранена (точка #' + r.commit_id + ')'); render();
  } catch (e) { toast(e.message, true); }
}
function openBeliefModal(actorId, existingBid='', existing={}) {
  openModal(`
    <div class="card-head"><h3>${existingBid ? 'Править убеждение' : 'Новое убеждение'} (${esc(charName(actorId))})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <label class="fld"><span>Текст убеждения</span><textarea id="belText">${esc(existing.text || '')}</textarea></label>
    <div class="two-col">
      <label class="fld"><span>Тип</span><select id="belKind"><option value="fact" ${(existing.belief_kind||'fact')==='fact'?'selected':''}>Факт</option><option value="relation" ${existing.belief_kind==='relation'?'selected':''}>Отношение</option><option value="conflict" ${existing.belief_kind==='conflict'?'selected':''}>Конфликт</option><option value="suspicion" ${existing.belief_kind==='suspicion'?'selected':''}>Подозрение</option></select></label>
      <label class="fld"><span>Доступно с даты (YYYY-MM-DD)</span><input type="text" id="belDate" value="${esc(existing.available_from || '')}" placeholder="необязательно"></label>
    </div>
    <label class="fld"><span>Основание / цитата</span><input type="text" id="belEv" value="${esc(existing.evidence || '')}"></label>
    <div class="btn-row"><button class="btn primary" onclick="saveBelief('${esc(actorId)}','${esc(existingBid)}')">Сохранить</button><button class="btn" onclick="closeModal()">Отмена</button></div>
  `);
}
async function saveBelief(actorId, existingBid='') {
  try {
    await apiPost('/panel/api/belief/save', {
      actor_id: actorId,
      belief_id: existingBid || undefined,
      text: document.getElementById('belText').value,
      belief_kind: document.getElementById('belKind').value,
      available_from: document.getElementById('belDate').value,
      evidence: document.getElementById('belEv').value,
    });
    closeModal(); toast(existingBid ? 'Убеждение обновлено' : 'Убеждение добавлено'); render();
  } catch (e) { toast(e.message, true); }
}
async function deleteBelief(actorId, bid) {
  try {
    await apiPost('/panel/api/belief/delete', { actor_id: actorId, belief_id: bid });
    toast('Убеждение удалено'); render();
  } catch (e) { toast(e.message, true); }
}
