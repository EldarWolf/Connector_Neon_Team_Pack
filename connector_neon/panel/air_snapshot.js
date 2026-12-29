/* Comparing is read-only. Only the button under a specific preview can apply it. */
function airSnapshotTools(otherButtons) {
  return `<div class="air-compare">
    <div class="btn-row">
      <button type="button" class="btn sm air-check" onclick="checkAirSnapshot(this)" title="Сверить сохранение и последующие перемещения по журналу AIR">↻ Сверить с AIR</button>
      ${otherButtons}
    </div>
    <div class="air-result" role="status" aria-live="polite"></div>
  </div>`;
}

function airSnapshotHtml(data) {
  const people = data.people || [];
  const moves = data.moves;
  const onlyNeon = data.only_neon || [];
  const sameRoster = !onlyNeon.length && people.every(p => p.in_neon === true);
  const last = data.seq ? `Ход №${Number(data.seq)}` : 'Последний ход';
  const check = {
    match: `${last} совпадает с сохранением.${data.arrived_after_story ? ' После него AIR записал переход.' : ''}`,
    older: 'Сохранение старше последнего запроса Неона. Сохрани игру и повтори сверку.',
    different: 'Последний ход отличается. Возможны откат, правка истории или другой ход в AIR.',
    unknown: 'Не удалось сверить последний ход с сохранением.',
  }[data.turn_check];
  const title = !data.same_place ? 'Локации различаются' : sameRoster ? 'Состав совпадает' : 'Есть различия в составе';
  const kind = {follower:'спутник', enemy:'противник', npc:'NPC'};
  const blocked = data.apply_blocked || (!data.snapshot_id ? 'Повтори сверку.' : '');
  const note = blocked || [
    !people.length ? 'Список NPC станет пустым.' : '',
    data.manual ? 'Ручные правки состава сбросятся.' : '',
    'Время, теги и биты сохранятся.'
  ].filter(Boolean).join(' ');
  return `<div class="item-card" style="margin-top:10px;overflow-wrap:anywhere">
    <div class="item-top"><b>${moves ? 'Сохранение и журнал AIR' : 'Только сохранение AIR'}</b>
      <span class="badge ${data.same_place && sameRoster && data.turn_check==='match' ? 'ok' : 'warn'}">${title}</span>
    </div>
    <div class="item-meta">Сохранено ${esc(new Date(data.saved_at).toLocaleString('ru-RU'))} · ${esc(data.player)}</div>
    <div class="item-body">${esc(data.place)}</div>
    <div class="item-body">${people.length ? people.map(p =>
      `<span class="chip">${esc(p.name)} · ${kind[p.kind]}${p.in_neon == null ? ' · без точного совпадения' : !p.in_neon ? ' · только в AIR' : ''}</span>`
    ).join('') : (moves ? 'После учтённых перемещений NPC не осталось.' : 'В сохранении NPC не указаны.')}</div>
    ${moves?.entered?.length ? `<div class="item-meta">После сохранения добавлены · ${esc(moves.entered.join(', '))}</div>` : ''}
    ${moves?.left?.length ? `<div class="item-meta">После сохранения выбыли · ${esc(moves.left.join(', '))}</div>` : ''}
    <div class="item-meta">Неон${data.manual ? ' с ручными правками' : ''} · ${esc(data.neon_place || 'место неизвестно')}</div>
    <div class="item-body">${esc(data.neon_names.join(', ') || 'Нет NPC')}</div>
    ${onlyNeon.length ? `<div class="item-body">Без совпадения в AIR · ${esc(onlyNeon.join(', '))}</div>` : ''}
    <div class="item-meta" style="color:var(--${data.turn_check==='match'?'muted':'warn'})">${esc(check)}</div>
    <div class="item-meta">${moves ? 'Учтены ручные перемещения, подтверждённые журналом AIR.' : 'Изменения после записи не подтверждены. Для точной сверки сохрани игру.'}</div>
    <div class="btn-row" style="margin-top:10px">
      <button type="button" class="btn primary" onclick="applyAirSnapshot(this)" ${blocked ? 'disabled' : ''}
        data-snapshot="${esc(data.snapshot_id)}" data-commit="${Number(data.commit_id)}">Применить состав и локацию из AIR</button>
      <span class="item-meta">${esc(note)}</span>
    </div>
  </div>`;
}

async function applyAirSnapshot(button) {
  if (button.disabled) return;
  const box = button.closest('.air-compare');
  const check = box.querySelector('.air-check');
  check.disabled = button.disabled = true;
  button.textContent = 'Проверяю и применяю…';
  try {
    const saved = await apiPost('/panel/api/live-scene/air-snapshot/apply', {
      expected_commit: Number(button.dataset.commit), snapshot_id: button.dataset.snapshot,
    });
    setTopbarCommit(saved.commit_id);
    if (button.closest('#modalBox')) closeModal();
    toast(`Локация и состав обновлены · NPC ${saved.count} · точка #${saved.commit_id}`);
    if (box.isConnected) await refreshAfterAirApply();
  } catch (error) {
    box.querySelector('.air-result').textContent = error.message;
    toast(error.message, true);
  } finally {
    check.disabled = false;
  }
}

async function refreshAfterAirApply() {
  // Only restore edits still in the form. Never save them as part of the import.
  const fields = ['lsTheme', 'lsBeats', 'lsReq', 'lsNote'].map(id => document.getElementById(id));
  const draft = fields.filter(el => el && el.value !== el.defaultValue).map(el => [el.id, el.value]);
  const expanded = fields[0]?.closest('details')?.open;
  await render();
  for (const [id, value] of draft) {
    const el = document.getElementById(id);
    if (el) el.value = value;
  }
  const details = document.getElementById('lsTheme')?.closest('details');
  if (details && expanded != null) details.open = expanded;
}

async function checkAirSnapshot(button) {
  const result = button.closest('.air-compare').querySelector('.air-result');
  button.disabled = true;
  result.textContent = 'Сверяю сохранение и журнал AIR…';
  try {
    result.innerHTML = airSnapshotHtml(await apiGet('/panel/api/live-scene/air-snapshot'));
  } catch (error) {
    result.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}
