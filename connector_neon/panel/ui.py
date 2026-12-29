"""Human-friendly dark/light SPA UI for Connector Neon (/panel) — zero raw JSON walls."""
import html
import json
from pathlib import Path

_MODULES = (
    'call_detail', 'overview', 'live_scene', 'air_snapshot', 'review', 'chronicle', 'keepsakes',
    'protagonist', 'fact_studio', 'characters', 'hooks', 'lore', 'rumors', 'quests', 'day_tick', 'story_bridge',
    'arc_studio', 'world', 'models', 'dispatcher', 'trace_xray', 'graph',
)


def _bundle(template: str) -> str:
    for name in _MODULES:
        script = Path(__file__).with_name(name + '.js').read_text(encoding='utf-8')
        template = template.replace(f'__{name.upper()}_JS__', script)
    return template


def render_panel_html(*, campaign_title: str, protagonist_name: str, protagonist_id: str = 'player') -> str:
    safe_title = html.escape(campaign_title)
    safe_prot = html.escape(protagonist_name)
    return (
        _PANEL_TEMPLATE
        .replace('__CAMPAIGN_TITLE__', safe_title)
        .replace('__PROTAGONIST_NAME__', safe_prot)
        .replace('__PROTAGONIST_NAME_JSON__', json.dumps(protagonist_name, ensure_ascii=False))
        .replace('__PROTAGONIST_ID_JSON__', json.dumps(protagonist_id, ensure_ascii=False))
    )


_PANEL_TEMPLATE = r"""<!doctype html>
<html lang="ru" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connector Neon — __CAMPAIGN_TITLE__</title>
<style>
  :root {
    --bg:#0d1117; --bg-elev:#151b23; --bg-soft:#1c232d; --border:#2b3441;
    --text:#e6edf3; --muted:#8b949e; --accent:#58a6ff; --accent-soft:rgba(88,166,255,.14);
    --ok:#3fb950; --ok-soft:rgba(63,185,80,.15);
    --warn:#d29922; --warn-soft:rgba(210,153,34,.16);
    --bad:#f85149; --bad-soft:rgba(248,81,73,.16);
    --purple:#bc8cff; --purple-soft:rgba(188,140,255,.15);
    --radius:10px; --shadow:0 8px 28px rgba(0,0,0,.35);
  }
  [data-theme="light"] {
    --bg:#f4f6f9; --bg-elev:#ffffff; --bg-soft:#eef2f7; --border:#d5dde7;
    --text:#1c232d; --muted:#5c6878; --accent:#1f6feb; --accent-soft:rgba(31,111,235,.10);
    --ok:#1a7f37; --ok-soft:rgba(26,127,55,.12);
    --warn:#9a6700; --warn-soft:rgba(154,103,0,.13);
    --bad:#cf222e; --bad-soft:rgba(207,34,46,.12);
    --purple:#8250df; --purple-soft:rgba(130,80,223,.12);
    --shadow:0 8px 24px rgba(15,23,42,.10);
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); display:flex; height:100vh; overflow:hidden; font-size:14px; }
  aside { width:240px; flex-shrink:0; background:var(--bg-elev); border-right:1px solid var(--border); display:flex; flex-direction:column; transition:width .18s; }
  aside.collapsed { width:64px; }
  .brand { padding:16px 16px 12px; border-bottom:1px solid var(--border); display:flex; align-items:center; gap:10px; }
  .brand-dot { width:12px; height:12px; border-radius:50%; background:linear-gradient(135deg,#58a6ff,#bc8cff); box-shadow:0 0 12px rgba(88,166,255,.65); flex-shrink:0; }
  .brand-title { font-weight:700; font-size:15px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  aside.collapsed .brand-title, aside.collapsed .nav-lbl, aside.collapsed .nav-group-title { display:none; }
  .nav-scroll { flex:1; overflow-y:auto; padding:10px 8px; }
  .nav-group-title { font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); padding:10px 10px 4px; font-weight:600; }
  .nav-btn { width:100%; display:flex; align-items:center; gap:10px; background:transparent; color:var(--text); border:none; padding:9px 10px; border-radius:8px; cursor:pointer; text-align:left; font-size:13.5px; margin-bottom:2px; }
  .nav-btn:hover { background:var(--bg-soft); }
  .nav-btn.active { background:var(--accent-soft); color:var(--accent); font-weight:600; }
  .nav-ico { width:20px; text-align:center; font-size:15px; flex-shrink:0; }
  .nav-badge { margin-left:auto; font-size:11px; padding:1px 7px; border-radius:999px; background:var(--warn-soft); color:var(--warn); font-weight:600; }
  .aside-foot { padding:10px 8px; border-top:1px solid var(--border); }
  .shell { flex:1; display:flex; flex-direction:column; min-width:0; }
  .topbar { height:54px; flex-shrink:0; background:var(--bg-elev); border-bottom:1px solid var(--border); display:flex; align-items:center; gap:10px; padding:0 20px; }
  .topbar-title { font-weight:600; font-size:15px; margin-right:auto; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:5px 11px; border-radius:999px; font-size:12.5px; background:var(--bg-soft); border:1px solid var(--border); color:var(--text); cursor:pointer; text-decoration:none; }
  .pill:hover { border-color:var(--accent); }
  .pill.warn { background:var(--warn-soft); border-color:transparent; color:var(--warn); font-weight:600; }
  main { flex:1; overflow-y:auto; padding:22px 26px; }
  .container { max-width:1260px; margin:0 auto; }
  .stats-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(168px,1fr)); gap:12px; margin-bottom:20px; }
  .stat-card { background:var(--bg-elev); border:1px solid var(--border); border-radius:var(--radius); padding:14px 16px; cursor:pointer; transition:border-color .15s,transform .12s; }
  .stat-card:hover { border-color:var(--accent); transform:translateY(-1px); }
  .stat-num { font-size:24px; font-weight:700; color:var(--accent); line-height:1.15; }
  .stat-lbl { font-size:12.5px; color:var(--muted); margin-top:4px; }
  .card { background:var(--bg-elev); border:1px solid var(--border); border-radius:var(--radius); padding:18px 20px; margin-bottom:16px; }
  .card-head { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; flex-wrap:wrap; }
  .card-head h2, .card-head h3 { margin:0; font-size:16px; min-width:0; }
  .two-col { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:960px) { .two-col { grid-template-columns:1fr; } }
  .master-detail { display:grid; grid-template-columns:300px 1fr; gap:16px; align-items:start; }
  @media (max-width:900px) { .master-detail { grid-template-columns:1fr; } }
  .list-pane { background:var(--bg-elev); border:1px solid var(--border); border-radius:var(--radius); overflow:hidden; max-height:calc(100vh - 180px); display:flex; flex-direction:column; }
  .list-search { padding:10px; border-bottom:1px solid var(--border); }
  .list-scroll { overflow-y:auto; flex:1; padding:6px; }
  .group-hdr { font-size:11.5px; font-weight:700; color:var(--muted); padding:8px 8px 4px; display:flex; justify-content:space-between; user-select:none; }
  .char-row { display:flex; align-items:center; gap:8px; padding:8px 10px; border-radius:7px; cursor:pointer; font-size:13.5px; }
  .char-row:hover { background:var(--bg-soft); }
  .char-row.active { background:var(--accent-soft); color:var(--accent); font-weight:600; }
  .char-meta { margin-left:auto; font-size:11px; color:var(--muted); }
  input[type=text], input[type=password], input[type=number], textarea, select {
    width:100%; background:var(--bg); color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:8px 11px; font-family:inherit; font-size:13.5px; outline:none;
  }
  input:focus, textarea:focus, select:focus { border-color:var(--accent); }
  textarea { min-height:80px; resize:vertical; line-height:1.45; }
  label.fld { display:block; margin-bottom:12px; }
  label.fld > span { display:block; font-size:12px; color:var(--muted); margin-bottom:5px; font-weight:600; }
  .btn { display:inline-flex; align-items:center; gap:6px; border:1px solid var(--border); background:var(--bg-soft); color:var(--text); padding:7px 13px; border-radius:8px; cursor:pointer; font-size:13px; font-weight:500; }
  .btn:hover { border-color:var(--accent); }
  .btn:disabled { opacity:.5; cursor:not-allowed; }
  .btn.primary { background:var(--accent); color:#fff; border-color:transparent; font-weight:600; }
  .btn.primary:hover { filter:brightness(1.08); }
  .btn.ok { background:var(--ok-soft); color:var(--ok); border-color:transparent; font-weight:600; }
  .btn.warn { background:var(--warn-soft); color:var(--warn); border-color:transparent; font-weight:600; }
  .btn.bad { background:var(--bad-soft); color:var(--bad); border-color:transparent; font-weight:600; }
  .btn.purple { background:var(--purple-soft); color:var(--purple); border-color:transparent; font-weight:600; }
  .btn.sm { padding:4px 9px; font-size:12px; }
  .btn-row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11.5px; font-weight:600; background:var(--bg-soft); color:var(--muted); }
  .badge.ok { background:var(--ok-soft); color:var(--ok); }
  .badge.warn { background:var(--warn-soft); color:var(--warn); }
  .badge.bad { background:var(--bad-soft); color:var(--bad); }
  .badge.accent { background:var(--accent-soft); color:var(--accent); }
  .badge.purple { background:var(--purple-soft); color:var(--purple); }
  .chip { display:inline-flex; align-items:center; gap:5px; padding:4px 10px; border-radius:999px; background:var(--bg-soft); border:1px solid var(--border); font-size:12.5px; margin:2px; }
  .chip.ok { border-color:var(--ok); background:var(--ok-soft); color:var(--ok); }
  .chip.bad { border-color:var(--bad); background:var(--bad-soft); color:var(--bad); text-decoration:line-through; }
  .chip .x { cursor:pointer; font-weight:700; opacity:.75; margin-left:3px; }
  .chip .x:hover { opacity:1; color:var(--bad); }
  .subtabs { display:flex; gap:6px; margin-bottom:16px; flex-wrap:wrap; }
  .subtab { padding:7px 14px; border-radius:8px; border:1px solid var(--border); background:var(--bg-elev); color:var(--muted); cursor:pointer; font-size:13px; font-weight:500; }
  .subtab.active { background:var(--accent-soft); border-color:var(--accent); color:var(--accent); font-weight:600; }
  .item-card { background:var(--bg); border:1px solid var(--border); border-radius:8px; padding:12px 14px; margin-bottom:10px; }
  .item-top { display:flex; align-items:flex-start; justify-content:space-between; gap:10px; margin-bottom:6px; flex-wrap:wrap; }
  .item-top > :first-child { min-width:0; flex:1; }
  .item-top .btn-row { flex-shrink:0; }
  .item-title { font-weight:600; font-size:14px; }
  .item-body { font-size:13.5px; line-height:1.5; color:var(--text); white-space:pre-wrap; }
  .item-meta { font-size:12px; color:var(--muted); margin-top:6px; display:flex; gap:10px; flex-wrap:wrap; }
  .clamp3 { display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; cursor:pointer; }
  .clamp3.open { display:block; -webkit-line-clamp:unset; }
  .bar { height:8px; border-radius:999px; background:var(--bg-soft); overflow:hidden; margin:6px 0; }
  .bar > div { height:100%; background:var(--accent); transition:width .2s; }
  .switch-row { display:flex; align-items:center; justify-content:space-between; padding:10px 0; border-bottom:1px solid var(--border); gap:12px; }
  .switch-row:last-child { border-bottom:none; }
  .modal-bg { position:fixed; inset:0; background:rgba(0,0,0,.58); display:none; align-items:center; justify-content:center; z-index:100; padding:16px; }
  .modal-bg.open { display:flex; }
  .modal { background:var(--bg-elev); border:1px solid var(--border); border-radius:12px; width:100%; max-width:640px; max-height:88vh; overflow-y:auto; padding:20px 22px; box-shadow:var(--shadow); }
  .modal.wide { max-width:860px; }
  .toast-wrap { position:fixed; right:18px; bottom:18px; display:flex; flex-direction:column; gap:8px; z-index:200; }
  .toast { background:var(--bg-elev); border:1px solid var(--border); border-left:4px solid var(--ok); padding:10px 14px; border-radius:8px; box-shadow:var(--shadow); font-size:13px; max-width:360px; }
  .toast.err { border-left-color:var(--bad); }
  .empty { text-align:center; padding:28px 16px; color:var(--muted); font-size:13.5px; }
  /* Story graph */
  .graph-wrap { position:relative; width:100%; height:560px; overflow:auto; background:var(--bg); border:1px solid var(--border); border-radius:var(--radius); }
  .graph-stage { position:relative; min-width:1200px; min-height:760px; }
  .graph-svg { position:absolute; inset:0; width:100%; height:100%; pointer-events:none; }
  .gnode { position:absolute; width:215px; background:var(--bg-elev); border:2px solid var(--border); border-radius:10px; padding:10px 12px; cursor:grab; user-select:none; box-shadow:var(--shadow); }
  .gnode:active { cursor:grabbing; }
  .gnode.st-active { border-color:var(--accent); box-shadow:0 0 0 3px var(--accent-soft); }
  .gnode.st-ready { border-color:var(--ok); }
  .gnode.st-waiting { border-color:var(--warn); }
  .gnode.st-completed { opacity:.72; }
  .gnode-title { font-weight:600; font-size:13px; margin:4px 0; line-height:1.3; }
  .gnode .btn-row { gap:4px; }
  .gnode .btn.sm { padding:4px 6px; }
  #storyMatches .item-top > :first-child { flex-basis:215px; }
  #storyMatches .item-body { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  #storyMatches .item-meta { margin:3px 0; }
  .beat-row { display:flex; align-items:flex-start; gap:8px; padding:9px 11px; border:1px solid var(--border); border-radius:8px; margin-bottom:7px; background:var(--bg); }
  .beat-row.now { border-color:var(--accent); background:var(--accent-soft); }
  .beat-row.done { opacity:.7; }
  .beat-row.done .beat-txt { text-decoration:line-through; }
  /* CharPicker */
  .cp-wrap { border:1px solid var(--border); border-radius:8px; background:var(--bg); padding:8px; }
  .cp-chips { display:flex; flex-wrap:wrap; gap:4px; margin-bottom:6px; min-height:24px; }
  .cp-list { max-height:175px; overflow-y:auto; margin-top:6px; border-top:1px solid var(--border); padding-top:4px; }
  .cp-grp { font-size:11px; font-weight:700; color:var(--muted); padding:5px 4px 2px; text-transform:uppercase; }
  .cp-grid { display:flex; flex-wrap:wrap; gap:4px; margin-bottom:4px; }
  .cp-opt { padding:3px 9px; border-radius:999px; border:1px solid var(--border); background:var(--bg-elev); color:var(--text); font-size:12px; cursor:pointer; user-select:none; }
  .cp-opt:hover { border-color:var(--accent); }
  .cp-opt.sel { background:var(--accent-soft); border-color:var(--accent); color:var(--accent); font-weight:600; }
  /* Tables & Diff */
  .tbl { width:100%; border-collapse:collapse; font-size:13px; }
  .tbl th, .tbl td { padding:9px 10px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
  .tbl th { font-size:11.5px; text-transform:uppercase; color:var(--muted); font-weight:600; }
  .tbl tr:hover td { background:var(--bg-soft); }
  .tbl tr.muted-row td { opacity:.6; }
  .diff-add { background:var(--ok-soft); color:var(--ok); padding:0 3px; border-radius:3px; }
  .diff-del { background:var(--bad-soft); color:var(--bad); text-decoration:line-through; padding:0 3px; border-radius:3px; }
  .clue-row { display:flex; align-items:flex-start; gap:8px; padding:5px 0; border-top:1px dashed var(--border); font-size:12.5px; }
  .pre-box { background:var(--bg); border:1px solid var(--border); border-radius:8px; padding:10px; max-height:280px; overflow:auto; font-family:ui-monospace,Consolas,monospace; font-size:12px; white-space:pre-wrap; word-break:break-word; }
</style>
</head>
<body>
<aside id="sidebar">
  <div class="brand">
    <div class="brand-dot"></div>
    <div class="brand-title">Connector Neon</div>
  </div>
  <div class="nav-scroll">
    <div class="nav-group-title">Игра</div>
    <button class="nav-btn active" data-nav="overview" onclick="go('overview')"><span class="nav-ico">🏠</span><span class="nav-lbl">Обзор и Сцена</span></button>
    <button class="nav-btn" data-nav="live_scene" onclick="go('live_scene')"><span class="nav-ico">🎬</span><span class="nav-lbl">Живая сцена</span></button>
    <button class="nav-btn" data-nav="review" onclick="go('review')"><span class="nav-ico">📝</span><span class="nav-lbl">Разбор сцены</span><span id="navUnrev" class="nav-badge" style="display:none">0</span></button>
    <div class="nav-group-title">Персонажи и Сюжет</div>
    <button class="nav-btn" data-nav="protagonist" onclick="go('protagonist')"><span class="nav-ico">🛡️</span><span class="nav-lbl">Протагонист (PC)</span></button>
    <button class="nav-btn" data-nav="story_graph" onclick="go('story_graph')"><span class="nav-ico">🗺️</span><span class="nav-lbl">Сюжет и Граф</span></button>
    <button class="nav-btn" data-nav="quests" onclick="go('quests')"><span class="nav-ico">📜</span><span class="nav-lbl">Квесты</span></button>
    <button class="nav-btn" data-nav="characters" onclick="go('characters')"><span class="nav-ico">👤</span><span class="nav-lbl">Персонажи</span></button>
    <button class="nav-btn" data-nav="hooks" onclick="go('hooks')"><span class="nav-ico">🎯</span><span class="nav-lbl">Поводы и Дела</span></button>
    <button class="nav-btn" data-nav="world" onclick="go('world')"><span class="nav-ico">📚</span><span class="nav-lbl">Память мира</span></button>
    <div class="nav-group-title">Система</div>
    <button class="nav-btn" data-nav="models" onclick="go('models')"><span class="nav-ico">⚙️</span><span class="nav-lbl">Модели и ключи</span></button>
    <button class="nav-btn" data-nav="dispatcher" onclick="go('dispatcher')"><span class="nav-ico">📊</span><span class="nav-lbl">Диспетчер</span></button>
    <button class="nav-btn" data-nav="trace" onclick="go('trace')"><span class="nav-ico">🔍</span><span class="nav-lbl">Что ушло ведущему</span></button>
  </div>
  <div class="aside-foot">
    <button class="nav-btn" onclick="toggleSidebar()"><span class="nav-ico">⇄</span><span class="nav-lbl">Свернуть меню</span></button>
  </div>
</aside>

<div class="shell">
  <div class="topbar">
    <div class="topbar-title">__CAMPAIGN_TITLE__ · <span style="color:var(--muted);font-weight:400;">__PROTAGONIST_NAME__</span></div>
    <button class="pill" onclick="openQuickJump()" title="Быстрый переход (Ctrl+K)">⌘ Поиск (Ctrl+K)</button>
    <button id="topCommit" class="pill" onclick="refreshCurrent()">Точка #—</button>
    <button id="topUnrev" class="pill warn" style="display:none" onclick="go('review')">Ждут разбора: 0</button>
    <button class="pill" onclick="doBackup()">💾 Копия базы</button>
    <button class="pill" onclick="toggleTheme()" title="Сменить тему">🌓</button>
  </div>
  <main><div id="app" class="container">Загрузка…</div></main>
</div>

<div id="modalBg" class="modal-bg" onclick="if(event.target===this)closeModal()">
  <div id="modalBox" class="modal"></div>
</div>
<div id="toasts" class="toast-wrap"></div>

<script>
const PROTAGONIST_NAME = __PROTAGONIST_NAME_JSON__;
const PROTAGONIST_ID = __PROTAGONIST_ID_JSON__;

let currentView = 'overview';
let selectedCharId = null;
let charSubtab = 'roster';
let reviewSubtab = 'turns';
let hooksSubtab = 'hooks';
let hooksFilter = 'active';
let hooksActorFilter = '';
let cmFilter = 'open';
let cmActorFilter = '';
let cmSort = 'due';
let cflFilter = 'active';
let cflActorFilter = '';
let worldSubtab = 'episodes';
let storyMode = 'graph';
let storyLineFilter = 'all';
let storyKindFilter = 'all';
let _lastRenderedView = null;
const uiFilters = {
  epSearch: '', epWho: '', epOnly: 'all',
  hkSearch: '', cmSearch: '', secSearch: '', rmSearch: '', locSearch: '',
  pcFactSearch: '', pcFactWho: '', charSearch: '', dispSearch: '',
};
let cache = { overview: null, chars: null, story: null, liveScene: null, living: null, reviewTurns: [], reviewDraft: null };

// Review batch selection state
let reviewSelectedCalls = new Set();
let reviewSelectionInitialized = false;
let reviewLastCheckedIdx = -1;
let draftSelState = null;

// CharPicker registry
const _pickers = {};

const REASON_RU = {
  'same_day_cooldown': 'Уже всплывал сегодня',
  'turn_cooldown': 'Недавний откат по ходам',
  'max_touches_reached': 'Лимит касаний исчерпан',
  'actor_in_conflict': 'Активный конфликт с NPC',
  'actor_absent': 'Нет в сцене',
  'target_absent': 'Адресата нет в сцене',
  'blocked_context:lecture': 'Неуместно на лекции/уроке',
  'blocked_context:combat': 'Неуместно в бою',
  'blocked_context:formal': 'Официальная обстановка',
  'blocked_context:crisis': 'Кризисная ситуация',
  'status:resolved': 'Повод закрыт',
  'status:suppressed': 'Повод приглушён',
  'status:expired': 'Повод устарел',
};
const STATUS_RU = {
  'active': ['Активный', 'ok'],
  'touched': ['На паузе', 'warn'],
  'resolved': ['Закрыт', ''],
  'suppressed': ['Приглушён', 'bad'],
  'expired': ['Устарел', ''],
};
const TURN_STATUS_RU = {
  'applied': ['применён', 'ok'],
  'applied_reviewed': ['уже в памяти', ''],
  'regenerated': ['перегенерирован', 'warn'],
  'undone': ['отменён (Undo)', 'bad'],
  'pending': ['ждёт ответа', 'accent'],
  'unknown': ['неизвестно', ''],
};

function esc(s) {
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function jsAttr(obj) {
  return JSON.stringify(obj).replace(/&/g,'&amp;').replace(/'/g,'&#39;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function toast(msg, isErr=false) {
  const d = document.createElement('div');
  d.className = 'toast' + (isErr ? ' err' : '');
  d.textContent = msg;
  document.getElementById('toasts').appendChild(d);
  setTimeout(() => d.remove(), 3600);
}

async function apiGet(url) {
  const r = await fetch(url);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
async function apiPost(url, body) {
  const r = await fetch(url, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body || {}) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}

function openModal(html, wide=false) {
  const box = document.getElementById('modalBox');
  box.className = 'modal' + (wide ? ' wide' : '');
  box.innerHTML = html;
  document.getElementById('modalBg').classList.add('open');
}
function closeModal() { document.getElementById('modalBg').classList.remove('open'); }

function toggleSidebar() { document.getElementById('sidebar').classList.toggle('collapsed'); }
function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme');
  const next = cur === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  localStorage.setItem('neon_theme', next);
}
(function() {
  const saved = localStorage.getItem('neon_theme');
  if (saved) document.documentElement.setAttribute('data-theme', saved);
})();

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeModal();
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    openQuickJump();
  }
});

/* ===================== CHARACTER CATALOG & UNIFIED CHARPICKER ===================== */
async function ensureChars(force=false) {
  if (!cache.chars || force) {
    try {
      const data = await apiGet('/panel/api/characters/catalog');
      cache.chars = data.characters || [];
    } catch (e) { cache.chars = cache.chars || []; }
  }
  return cache.chars;
}

function charName(id) {
  if (!id) return '—';
  if (id === PROTAGONIST_ID) return PROTAGONIST_NAME;
  const found = (cache.chars || []).find(c => c.id === id);
  return found ? found.name : id;
}

function charNamesList(arr) {
  if (!arr || !arr.length) return '—';
  return arr.map(charName).join(', ');
}

function charPickerHtml(pickerId, opts={}) {
  const multi = opts.multi !== false;
  const includeProtagonist = !!opts.includeProtagonist;
  const initial = Array.isArray(opts.selected) ? opts.selected.filter(Boolean) : (opts.selected ? [opts.selected] : []);
  _pickers[pickerId] = {
    multi,
    includeProtagonist,
    npcOnly: !!opts.npcOnly,
    selected: [...new Set(initial)],
    query: '',
  };
  return `<div class="cp-wrap" id="cp_${esc(pickerId)}"></div>`;
}

function mountCharPicker(pickerId) {
  const el = document.getElementById('cp_' + pickerId);
  const st = _pickers[pickerId];
  if (!el || !st) return;
  const sceneIds = new Set(((cache.overview && cache.overview.roster_info && cache.overview.roster_info.effective) || []));
  const all = (cache.chars || []).filter(c => !st.npcOnly || c.id !== PROTAGONIST_ID);
  if (st.includeProtagonist && !all.some(c => c.id === PROTAGONIST_ID)) {
    all.unshift({ id: PROTAGONIST_ID, name: PROTAGONIST_NAME, group_label: 'Протагонист' });
  }
  const q = (st.query || '').trim().toLowerCase();
  const filtered = all.filter(c => !q || c.name.toLowerCase().includes(q) || c.id.toLowerCase().includes(q) || (c.group_label || '').toLowerCase().includes(q));

  const groups = {};
  filtered.forEach(c => {
    const g = sceneIds.has(c.id) ? '★ В текущей сцене' : (c.group_label || 'Прочие');
    (groups[g] = groups[g] || []).push(c);
  });
  const orderedGroups = Object.keys(groups).sort((a, b) => {
    if (a.startsWith('★')) return -1;
    if (b.startsWith('★')) return 1;
    if (a === 'Протагонист') return -1;
    if (b === 'Протагонист') return 1;
    return a.localeCompare(b, 'ru');
  });

  const chipsHtml = st.selected.length
    ? st.selected.map(id => `<span class="chip">${esc(charName(id))} <span class="x" onclick="cpToggle('${esc(pickerId)}','${esc(id)}')">×</span></span>`).join('')
    : '<span style="font-size:12px;color:var(--muted);padding:3px 2px">Никто не выбран</span>';

  let listHtml = '';
  orderedGroups.forEach(g => {
    listHtml += `<div class="cp-grp">${esc(g)}</div><div class="cp-grid">` +
      groups[g].map(c => {
        const isSel = st.selected.includes(c.id);
        return `<span class="cp-opt ${isSel ? 'sel' : ''}" onclick="cpToggle('${esc(pickerId)}','${esc(c.id)}')">${isSel ? '✓ ' : ''}${esc(c.name)}</span>`;
      }).join('') + '</div>';
  });

  el.innerHTML = `
    <div class="cp-chips">${chipsHtml}</div>
    <input type="text" placeholder="Поиск персонажа по имени или фракции…" value="${esc(st.query)}" oninput="cpSearch('${esc(pickerId)}', this.value)" style="padding:6px 9px;font-size:12.5px">
    <div class="cp-list">${listHtml || '<div class="empty" style="padding:10px">Не найдено</div>'}</div>
  `;
}

function cpSearch(pickerId, val) {
  if (!_pickers[pickerId]) return;
  _pickers[pickerId].query = val;
  mountCharPicker(pickerId);
  const inp = document.querySelector('#cp_' + pickerId + ' input');
  if (inp) { inp.focus(); inp.setSelectionRange(val.length, val.length); }
}

function cpToggle(pickerId, id) {
  const st = _pickers[pickerId];
  if (!st) return;
  if (st.multi) {
    const idx = st.selected.indexOf(id);
    if (idx >= 0) st.selected.splice(idx, 1);
    else st.selected.push(id);
  } else {
    st.selected = st.selected[0] === id ? [] : [id];
  }
  if (pickerId === 'offActors') window._offGenActors = st.selected.slice();
  mountCharPicker(pickerId);
}

function cpVal(pickerId) {
  const st = _pickers[pickerId];
  if (!st) return [];
  return st.multi ? st.selected.slice() : (st.selected[0] || '');
}

/* Word-level diff for dossier updates (before -> after) */
function wordDiffHtml(beforeStr, afterStr) {
  const a = String(beforeStr || '').trim().split(/\s+/).filter(Boolean);
  const b = String(afterStr || '').trim().split(/\s+/).filter(Boolean);
  if (!a.length) return `<span class="diff-add">${esc(afterStr || '')}</span>`;
  const m = a.length, n = b.length;
  if (m * n > 30000) {
    return `<div style="margin-bottom:4px"><span class="diff-del">${esc(beforeStr)}</span></div><div><span class="diff-add">${esc(afterStr)}</span></div>`;
  }
  const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const out = [];
  let i = 0, j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) { out.push(esc(a[i])); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { out.push(`<span class="diff-del">${esc(a[i])}</span>`); i++; }
    else { out.push(`<span class="diff-add">${esc(b[j])}</span>`); j++; }
  }
  while (i < m) { out.push(`<span class="diff-del">${esc(a[i++])}</span>`); }
  while (j < n) { out.push(`<span class="diff-add">${esc(b[j++])}</span>`); }
  return out.join(' ');
}

/* ===================== TOPBAR & NAVIGATION ===================== */
let topbarRevision = 0;
function setTopbarCommit(id) {
  ++topbarRevision;
  cache.overview ??= {};
  cache.overview.active_commit = id;
  document.getElementById('topCommit').textContent = 'Точка #' + (id ?? '—');
}

async function updateTopbar() {
  const revision = ++topbarRevision;
  try {
    const s = await apiGet('/panel/api/state');
    if (revision !== topbarRevision) return s;
    cache.overview = s;
    setTopbarCommit(s.active_commit);
    const suggestions = document.getElementById('storySuggestionSlot');
    if (suggestions && !storyBusy && !suggestions.contains(document.activeElement)) {
      suggestions.innerHTML = storyBanner(s);
    }
    const unrev = s.unreviewed_turns || 0;
    const b1 = document.getElementById('navUnrev');
    const b2 = document.getElementById('topUnrev');
    if (unrev > 0) {
      b1.textContent = unrev; b1.style.display = '';
      b2.textContent = 'Ждут разбора: ' + unrev; b2.style.display = '';
    } else {
      b1.style.display = 'none'; b2.style.display = 'none';
    }
    return s;
  } catch (e) {}
}

function go(view, opts={}) {
  currentView = view;
  if (opts.charId) { selectedCharId = opts.charId; charSubtab = 'roster'; }
  if (opts.subtab && view === 'hooks') hooksSubtab = opts.subtab;
  if (opts.subtab && view === 'world') worldSubtab = opts.subtab;
  if (opts.subtab && view === 'characters') charSubtab = opts.subtab;
  if (opts.subtab && view === 'review') reviewSubtab = opts.subtab;
  if (opts.subtab && view === 'protagonist') pcTab = opts.subtab;
  if (opts.questId && view === 'quests') _selectedQuestId = opts.questId;
  document.querySelectorAll('.nav-btn[data-nav]').forEach(b => b.classList.toggle('active', b.dataset.nav === view));
  render();
}
function refreshCurrent() { render(); }

async function doBackup() {
  try {
    const r = await apiPost('/panel/api/backup', {});
    toast('Копия базы сохранена: ' + (r.path || 'OK'));
  } catch (e) { toast(e.message, true); }
}

async function openQuickJump() {
  await ensureChars();
  openModal(`
    <div class="card-head"><h3>Быстрый переход</h3><button class="btn sm" onclick="closeModal()">Esc</button></div>
    <input type="text" id="qjInput" placeholder="Имя персонажа или раздел…" oninput="filterQuickJump()" autofocus>
    <div id="qjList" style="margin-top:10px;max-height:340px;overflow-y:auto;"></div>
  `);
  filterQuickJump();
  setTimeout(() => document.getElementById('qjInput')?.focus(), 30);
}
function filterQuickJump() {
  const q = (document.getElementById('qjInput')?.value || '').trim().toLowerCase();
  const sections = [
    ['Обзор и Сцена', () => go('overview')],
    ['Живая сцена (Режиссёр, Корректор, Биты, npc_state)', () => go('live_scene')],
    ['Разбор сцены (Ходы, Undo-аудит, Сжатие)', () => go('review')],
    ['Протагонист (Статус, Репутация, Факты PC)', () => go('protagonist')],
    ['Студия и аудитор фактов протагониста', () => go('protagonist', {subtab:'fact_studio'})],
    ['Вещи и метки · полка и передача', () => go('protagonist', {subtab:'keepsakes'})],
    ['Тик дня · Часы мира', () => go('world', {subtab:'clocks'})],
    ['Сюжет и Граф (Сценарии, Support, Сценарист)', () => go('story_graph')],
    ['Квесты (Доска дела, канон фактов, скрытые улики)', () => go('quests')],
    ['Персонажи (Досье, Связи NPC, Жизни, Аудит убеждений)', () => go('characters')],
    ['Поводы NPC и Обязательства', () => go('hooks')],
    ['Память мира (Эпизоды, За кадром, Календарь, Секреты, Слухи)', () => go('world')],
    ['Лор мира · статьи и проверка подбора', () => go('world', {subtab:'lore'})],
    ['Слухи мира · круги, версии и песочница', () => go('world', {subtab:'rumors'})],
    ['Модели и ключи (10 ролей и пресеты)', () => go('models')],
    ['Диспетчер (вызовы, токены, USD)', () => go('dispatcher')],
    ['Что ушло ведущему (Трейс)', () => go('trace')],
  ];
  let html = '';
  sections.forEach(([title, fn], i) => {
    if (!q || title.toLowerCase().includes(q)) {
      html += `<div class="char-row" onclick="closeModal();window._qjSec[${i}]()"><span>📌</span><span>${esc(title)}</span></div>`;
    }
  });
  window._qjSec = sections.map(s => s[1]);
  (cache.chars || []).filter(c => !q || c.name.toLowerCase().includes(q) || c.id.toLowerCase().includes(q)).slice(0, 20).forEach(c => {
    html += `<div class="char-row" onclick="closeModal();go('characters',{charId:'${esc(c.id)}'})"><span>👤</span><span>${esc(c.name)}</span><span class="char-meta">${esc(c.group_label)}</span></div>`;
  });
  document.getElementById('qjList').innerHTML = html || '<div class="empty">Ничего не найдено</div>';
}

let renderRevision = 0;
async function render() {
  const revision = ++renderRevision;
  const app = document.getElementById('app');
  const mainEl = document.querySelector('main');
  const prevGraphWrap = document.getElementById('graphWrap');
  const sameView = _lastRenderedView === currentView;
  const keepScroll = (sameView && mainEl) ? mainEl.scrollTop : 0;
  const keepGraphTop = (sameView && prevGraphWrap) ? prevGraphWrap.scrollTop : 0;
  const keepGraphLeft = (sameView && prevGraphWrap) ? prevGraphWrap.scrollLeft : 0;
  _lastRenderedView = currentView;
  await Promise.all([updateTopbar(), ensureChars()]);
  if (revision !== renderRevision) return;
  try {
    if (currentView === 'overview') await renderOverview(app);
    else if (currentView === 'live_scene') await renderLiveSceneView(app);
    else if (currentView === 'protagonist') await renderProtagonistView(app);
    else if (currentView === 'story_graph') await renderStoryGraphView(app);
    else if (currentView === 'quests') await renderQuestsView(app);
    else if (currentView === 'review') await renderReview(app);
    else if (currentView === 'characters') await renderCharacters(app);
    else if (currentView === 'hooks') await renderHooksView(app);
    else if (currentView === 'world') await renderWorldView(app);
    else if (currentView === 'models') await renderModelsView(app);
    else if (currentView === 'dispatcher') await renderDispatcherView(app);
    else if (currentView === 'trace') await renderTraceView(app);
    const restoreScroll = () => {
      if (mainEl && keepScroll > 0) mainEl.scrollTop = keepScroll;
      const gw = document.getElementById('graphWrap');
      if (gw && (keepGraphTop > 0 || keepGraphLeft > 0)) {
        gw.scrollTop = keepGraphTop;
        gw.scrollLeft = keepGraphLeft;
      }
    };
    restoreScroll();
    requestAnimationFrame(restoreScroll);
  } catch (e) {
    app.innerHTML = `<div class="card"><b>Ошибка загрузки:</b> ${esc(e.message)}</div>`;
  }
}

/* ===================== SHARED ROSTER WIDGET & CORRECTIONS MODAL ===================== */
function renderRosterStrip(ri, placeKey) {
  const inGame = (ri && ri.in_game) || [];
  const eff = (ri && ri.effective) || [];
  const added = new Set((ri && ri.manual_added) || []);
  const removed = (ri && ri.manual_removed) || [];
  const hasOverrides = !!(ri && (ri.corrections_active || ri.has_overrides));

  return `
    <div style="margin-bottom:8px;font-size:12px;color:var(--muted)">Последний состав, известный Неону</div>
    <div style="margin-bottom:10px">${inGame.length ? inGame.map(id => `<span class="chip" style="cursor:pointer" onclick="go('characters',{charId:'${esc(id)}'})">👤 ${esc(charName(id))}</span>`).join('') : '<span style="color:var(--muted);font-size:12.5px">Никого не обнаружено</span>'}</div>
    <div style="margin-bottom:8px;font-size:12px;color:var(--muted)">Состав для Ведущего с учётом ручных правок</div>
    <div style="margin-bottom:10px">
      ${eff.length ? eff.map(id => `<span class="chip ${added.has(id)?'ok':''}" style="cursor:pointer" onclick="go('characters',{charId:'${esc(id)}'})">👤 ${esc(charName(id))}${added.has(id)?' <b>+ вручную</b>':''}</span>`).join('') : '<span style="color:var(--muted);font-size:12.5px">Пусто</span>'}
      ${removed.map(id => `<span class="chip bad">− ${esc(charName(id))} (убран)</span>`).join('')}
    </div>
    ${airSnapshotTools(`
      <button class="btn sm" onclick='openRosterCorrectionsModal(${jsAttr(placeKey || '')}, ${jsAttr(ri || {})})'>👥 Поправить состав сцены</button>
      ${hasOverrides ? `<button class="btn sm warn" onclick="resetSceneCorrections()">Сбросить ручные правки</button>` : ''}
    `)}
  `;
}

function openRosterCorrectionsModal(placeKey, ri) {
  const added = (ri && ri.manual_added) || [];
  const removed = (ri && ri.manual_removed) || [];
  openModal(`
    <div class="card-head"><h3>Правка состава сцены (${esc(placeKey || 'текущая локация')})</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:12px">Правки действуют только в этой локации и автоматически сбросятся, когда ты уйдёшь в другое место.</div>
    <label class="fld"><span>Добавить в сцену вручную (+ вручную)</span>${charPickerHtml('scAdd', { multi: true, selected: added })}</label>
    <label class="fld"><span>Скрыть из контекста (− убран)</span>${charPickerHtml('scRem', { multi: true, selected: removed })}</label>
    ${airSnapshotTools(`
      <button class="btn primary" onclick='saveRosterCorrections(${jsAttr(placeKey || '')})'>💾 Применить</button>
      ${added.length || removed.length ? '<button class="btn warn" onclick="closeModal();resetSceneCorrections()">Сбросить ручные правки</button>' : ''}
      <button class="btn" onclick="closeModal()">Отмена</button>
    `)}
  `);
  mountCharPicker('scAdd');
  mountCharPicker('scRem');
}
async function saveRosterCorrections(placeKey) {
  try {
    await apiPost('/panel/api/scene/corrections', {
      place_key: placeKey,
      added: cpVal('scAdd'),
      removed: cpVal('scRem'),
    });
    closeModal(); toast('Состав сцены обновлён'); render();
  } catch (e) { toast(e.message, true); }
}
async function resetSceneCorrections() {
  try {
    await apiPost('/panel/api/scene/reset', {});
    toast('Ручные правки состава сброшены'); render();
  } catch (e) { toast(e.message, true); }
}

/* ===================== SHARED CALL DETAIL & SUGGESTER MODALS ===================== */
__CALL_DETAIL_JS__
const SUG_KIND_RU = {
  rumors: 'Слухи мира', hooks: 'Поводы NPC', secrets: 'Секреты и улики',
  letters: 'Письма', calendar: 'События календаря', world_clocks: 'Часы мира',
  lives: 'Чем живут NPC', reputation: 'Репутация по кругам', bonds: 'Связи NPC↔NPC',
  offscreen: 'За кадром (нити и находки)', conflicts: 'Конфликты и трения (A↔B)',
};

function openSuggestModal(kind, defaultActor='') {
  const lbl = SUG_KIND_RU[kind] || kind;
  const isOff = kind === 'offscreen';
  const isRum = kind === 'rumors';
  const isMultiNpc = isOff || kind === 'conflicts' || isRum;
  const multiLabel = isOff ? 'Участники за кадром (можно несколько)'
    : isRum ? 'О ком или вокруг кого слухи (необязательно — если пусто, подберём «живых» NPC за кадром)'
    : 'Персонажи для поиска трений/конфликтов (можно несколько)';
  const defaultCircles = [
    {id:'black_eagles',label:'Чёрные Орлы',closed:false},
    {id:'blue_lions',label:'Синие Львы',closed:false},
    {id:'golden_deer',label:'Золотые Олени',closed:false},
    {id:'church',label:'Церковь и рыцари Сейрос',closed:false},
    {id:'other',label:'Монастырь (слуги, гости, прочие)',closed:false},
    {id:'ashen_wolves',label:'Пепельные Волки (Бездна)',closed:true},
    {id:'wolves_first',label:'Золотые Волки Айдена',closed:true},
    {id:'antagonists',label:'Антагонисты',closed:true},
    {id:'regional',label:'Регионы Фодлана',closed:false},
    {id:'campaign',label:'Спутники и внешний лагерь',closed:false},
  ];
  const circleList = (typeof rmData !== 'undefined' && rmData?.circles?.length) ? rmData.circles : defaultCircles;
  openModal(`
    <div class="card-head"><h3>✨ Предложить: ${esc(lbl)}</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
    ${isRum ? `
      <label class="fld"><span>Источник и режим слухов</span>
        <select id="sugRumorMode">
          <option value="mix">🌍 Живой мир (смешанно: 1 отголосок + 2–3 за кадром без ${esc(PROTAGONIST_NAME)})</option>
          <option value="offscreen_life">🌙 Вне поля зрения ${esc(PROTAGONIST_NAME)} (дела NPC, конфликты, часы, нити)</option>
          <option value="deep_echo">🕰️ Отголоски старых сцен (подборщик давних эпизодов и арок)</option>
          <option value="recent">⚡ По свежему (отклик на последние сыгранные ходы)</option>
        </select>
      </label>
      <div class="fld" style="margin-top:6px">
        <span>Целевые круги (необязательно — оставь пустым, чтобы модель выбрала сама)</span>
        <div class="btn-row" style="flex-wrap:wrap;gap:6px;margin-top:4px">
          ${circleList.map(c => `<label style="display:inline-flex;align-items:center;gap:4px;padding:3px 7px;border:1px solid var(--border);border-radius:6px;font-size:12px;cursor:pointer">
            <input type="checkbox" class="sugRumCircle" value="${esc(c.id)}" style="width:auto">
            <span>${c.closed ? '🔒 ' : ''}${esc(c.label)}</span>
          </label>`).join('')}
        </div>
      </div>
    ` : ''}
    <label class="fld" style="margin-top:6px"><span>Пожелание / вектор для модели (необязательно)</span><textarea id="sugHint" style="min-height:66px" placeholder="${isRum?'Например: интрига в Бездне, старая история про Бригиду или пересуды рыцарей':'Например: обостри старое напряжение между домами или придумай конфликт на почве гордости'}"></textarea></label>
    ${isMultiNpc ? `
      <label class="fld"><span>${multiLabel}</span>${charPickerHtml('sugActors', { multi: true, includeProtagonist: kind === 'conflicts' || isRum, selected: defaultActor ? [defaultActor] : [] })}</label>
      ${isOff ? `<label class="fld"><span>Формат генерации</span>
        <select id="sugFocusMode">
          <option value="mix">Смешанно (события + нити + находки)</option>
          <option value="happenings">Только события за кадром</option>
          <option value="threads">Только сюжетные нити</option>
          <option value="finds">Только находки на локациях</option>
        </select>
      </label>` : ''}
    ` : ''}
    ${['hooks','lives','bonds','letters'].includes(kind) ? `<label class="fld"><span>Фокус на персонаже (необязательно)</span>${charPickerHtml('sugActor', { multi: false, selected: defaultActor ? [defaultActor] : [] })}</label>` : ''}
    <div class="btn-row">
      <button class="btn primary" id="btnSugRun" onclick="runSuggester('${esc(kind)}')">✨ Сгенерировать идеи</button>
      <button class="btn sm" onclick="openSuggestJobsModal()">📋 Предыдущие черновики</button>
      <button class="btn" onclick="closeModal()">Отмена</button>
    </div>
    <div id="sugResult" style="margin-top:14px"></div>
  `, true);
  if (isMultiNpc) mountCharPicker('sugActors');
  if (['hooks','lives','bonds','letters'].includes(kind)) mountCharPicker('sugActor');
}

async function runSuggester(kind) {
  const btn = document.getElementById('btnSugRun');
  if (btn) { btn.disabled = true; btn.textContent = 'Модель придумывает…'; }
  try {
    const payload = {
      kind,
      hint: document.getElementById('sugHint')?.value || '',
      actor_id: _pickers.sugActor ? cpVal('sugActor') : '',
    };
    if (kind === 'offscreen' || kind === 'conflicts' || kind === 'rumors') {
      payload.actor_ids = _pickers.sugActors ? cpVal('sugActors') : [];
    }
    if (kind === 'offscreen') {
      payload.focus_mode = document.getElementById('sugFocusMode')?.value || 'mix';
    }
    if (kind === 'rumors') {
      payload.focus_mode = document.getElementById('sugRumorMode')?.value || 'mix';
      payload.circles = [...document.querySelectorAll('#modalBox .sugRumCircle:checked')].map(el => el.value);
    }
    const res = await apiPost('/panel/api/suggest/run', payload);
    const d = res.draft || {};
    drawSuggesterDraft(d, document.getElementById('sugResult'));
    toast('Идеи готовы — отметь нужные и прими');
  } catch (e) { toast('Ошибка генерации: ' + e.message, true); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '✨ Сгенерировать идеи'; } }
}

const OFF_SUBTYPE_META = {
  happening: ['🌙 Событие', 'purple'],
  thread: ['🧵 Нить', 'accent'],
  find: ['🔍 Находка', 'warn'],
};

function drawSuggesterDraft(draft, container, opts={}) {
  if (!container) return;
  const items = draft.items || [];
  const cbClass = opts.cbClass || ('sugPick_' + String(draft.job_id || 'cur').replace(/[^a-zA-Z0-9_-]/g, '_'));
  const acceptFn = opts.acceptFn || `acceptSuggestion('${esc(draft.job_id)}','${esc(cbClass)}')`;
  const isRumors = draft.kind === 'rumors';
  container.innerHTML = `
    <div class="item-card" style="border-color:var(--purple)">
      ${draft.summary ? `<div style="font-size:13px;margin-bottom:8px"><b>Итог модели:</b> ${esc(draft.summary)}</div>` : ''}
      ${items.length ? items.map((it, idx) => {
        const subMeta = it.subtype ? (OFF_SUBTYPE_META[it.subtype] || OFF_SUBTYPE_META.happening) : null;
        const actors = Array.isArray(it.actors) ? it.actors.filter(Boolean) : [];
        const about = Array.isArray(it.about) ? it.about.filter(Boolean) : [];
        const circles = Array.isArray(it.circles) ? it.circles.filter(Boolean) : [];
        const reactions = Array.isArray(it.reactions) ? it.reactions.filter(Boolean) : [];
        const circleName = cid => (typeof rmCircleLabel === 'function' ? rmCircleLabel(cid) : cid);
        return `
        <label style="display:flex;gap:10px;align-items:flex-start;padding:8px;border:1px solid var(--border);border-radius:7px;margin-bottom:6px;cursor:pointer">
          <input type="checkbox" class="${esc(cbClass)}" value="${idx}" checked style="width:auto;margin-top:3px">
          <div style="flex:1;min-width:0">
            <div class="item-title">
              ${subMeta ? `<span class="badge ${subMeta[1]}" style="margin-right:4px">${subMeta[0]}</span>` : ''}
              ${esc(it.title || it.text?.slice(0, 60) || ('Вариант #' + (idx+1)))}
              ${actors.map(a => `<span class="badge accent">${esc(charName(a))}</span>`).join(' ')}
              ${about.map(a => `<span class="badge accent">${esc(charName(a))}</span>`).join(' ')}
              ${(!actors.length && !about.length && (it.actor_a || it.actor_id)) ? `<span class="badge accent">${esc(charName(it.actor_a || it.actor_id))}</span>` : ''}
              ${it.actor_b ? `<span class="badge purple">↔ ${esc(charName(it.actor_b))}</span>` : ''}
              ${it.tone ? `<span class="badge">${esc(it.tone)}</span>` : ''}
              ${circles.map(c => `<span class="badge">${esc(circleName(c))}</span>`).join(' ')}
            </div>
            <div class="item-body" style="font-size:13px;margin-top:3px">${esc(it.text || '')}</div>
            ${it.initial_version ? `<div class="item-meta" style="margin-top:3px"><span>🗣️ Испорченный телефон: ${esc(it.initial_version)}</span></div>` : ''}
            ${isRumors ? `<div class="item-meta" style="margin-top:3px">
              ${it.truth ? `<span>🔒 Правда: ${esc((typeof rmTruths !== 'undefined' && rmTruths[it.truth]) || it.truth)}</span>` : ''}
              ${it.spread ? `<span>Скорость: ${esc((typeof rmSpreads !== 'undefined' && rmSpreads[it.spread]) || it.spread)}</span>` : ''}
              ${it.fade_days ? `<span>Срок: ${Number(it.fade_days)} дн.</span>` : ''}
            </div>` : ''}
            ${it.note ? `<div class="item-meta" style="margin-top:3px;color:var(--purple)"><span>🔒 Заметка ГМ: ${esc(it.note)}</span></div>` : ''}
            ${reactions.length ? `<div class="item-meta" style="margin-top:3px"><span>🎯 Реакции: ${reactions.map(rc => `${esc(charName(rc.who))}: ${esc(rc.what)}`).join(' · ')}</span></div>` : ''}
            ${it.trigger ? `<div class="item-meta" style="margin-top:3px"><span>🔥 Триггер: ${esc(it.trigger)}</span></div>` : ''}
            ${it.notes ? `<div class="item-meta" style="margin-top:3px"><span>Дальше: ${esc(it.notes)}</span></div>` : ''}
            ${(it.visible_trace || it.location || it.date) ? `<div class="item-meta" style="margin-top:4px">
              ${it.location ? `<span>📍 ${esc(it.location)}</span>` : ''}
              ${it.date ? `<span>📅 ${esc(it.date)}</span>` : ''}
              ${it.visible_trace ? `<span>👁 След: ${esc(it.visible_trace)}</span>` : ''}
            </div>` : ''}
          </div>
        </label>`;
      }).join('') : '<div class="empty">Модель вернула пустой список</div>'}
      ${items.length ? `<div class="btn-row" style="margin-top:10px">
        <button class="btn primary" onclick="${acceptFn}">✓ Принять отмеченные в память</button>
        ${draft.job_id ? `<button class="btn bad sm" onclick="${opts.discardFn || `discardSuggestion('${esc(draft.job_id)}',${opts.inJobsModal ? 'true' : 'false'})`}">✕ Отказаться от черновика</button>` : ''}
        ${opts.onDismiss ? `<button class="btn sm" onclick="${opts.onDismiss}">Скрыть</button>` : ''}
      </div>` : (draft.job_id ? `<div class="btn-row" style="margin-top:10px"><button class="btn bad sm" onclick="${opts.discardFn || `discardSuggestion('${esc(draft.job_id)}',${opts.inJobsModal ? 'true' : 'false'})`}">✕ Отказаться от черновика</button></div>` : '')}
    </div>
  `;
}

async function acceptSuggestion(jobId, cbClass='sugPick') {
  const picks = [...document.querySelectorAll('.' + cbClass + ':checked')].map(el => Number(el.value));
  if (!picks.length) { toast('Отметь хотя бы один вариант', true); return; }
  try {
    const r = await apiPost('/panel/api/suggest/accept', { job_id: jobId, indices: picks });
    closeModal(); toast('Принято в память (точка #' + r.commit_id + ')'); render();
  } catch (e) { toast(e.message, true); }
}

async function discardSuggestion(jobId, reloadJobsModal=false) {
  try {
    await apiPost('/panel/api/suggest/discard', { job_id: jobId });
    toast('Черновик отклонён');
    if (reloadJobsModal) {
      await openSuggestJobsModal();
    } else {
      const box = document.getElementById('sugResult');
      if (box) box.innerHTML = '';
    }
  } catch (e) { toast(e.message, true); }
}

async function openSuggestJobsModal() {
  try {
    const data = await apiGet('/panel/api/suggest/jobs');
    const jobs = data.jobs || [];
    openModal(`
      <div class="card-head"><h3>📋 Черновики предложений и сжатий</h3><button class="btn sm" onclick="closeModal()">✕</button></div>
      ${jobs.length ? jobs.map(j => `
        <div class="item-card">
          <div class="item-top">
            <div><span class="badge purple">${esc(j.kind)}</span> <span class="item-title">${esc(j.id)}</span></div>
            <span class="badge ${j.status==='accepted'?'ok':(j.status==='draft'?'warn':'')}">${esc(j.status)}</span>
          </div>
          ${j.status==='draft' && j.output && j.kind.startsWith('suggest:') ? `<div id="sj_${esc(j.id)}"></div>` : ''}
          ${j.status==='draft' && j.kind==='belief_compress' ? `<div class="btn-row" style="margin-top:6px"><button class="btn sm primary" onclick="acceptBeliefCompress('${esc(j.id)}')">✓ Принять сжатие убеждений</button></div>` : ''}
        </div>
      `).join('') : '<div class="empty">Черновиков ещё не было</div>'}
    `, true);
    jobs.forEach(j => {
      if (j.status === 'draft' && j.output && j.kind.startsWith('suggest:')) {
        drawSuggesterDraft({ ...j.output, job_id: j.id }, document.getElementById('sj_' + j.id), { inJobsModal: true });
      }
    });
  } catch (e) { toast(e.message, true); }
}

function storyLengthSelectHtml(curMode) {
  const m = curMode || 'standard';
  return `<select style="width:185px" title="Объём ответа писателя (перебивает куцый лимит AIR)" onchange="setStoryLengthMode(this.value)">
    <option value="compact" ${m==='compact'?'selected':''}>📝 Компактный (1–2 абз.)</option>
    <option value="standard" ${m==='standard'?'selected':''}>📝 Обычный (2–4 абз.)</option>
    <option value="rich" ${m==='rich'?'selected':''}>📝 Развёрнутый (4–6 абз.)</option>
    <option value="air" ${m==='air'?'selected':''}>📝 Как в AIR</option>
  </select>`;
}
async function setStoryLengthMode(mode) {
  try {
    await apiPost('/panel/api/settings/story-length', { mode });
    if (cache.overview) cache.overview.story_length_mode = mode;
    if (cache.liveScene) cache.liveScene.story_length_mode = mode;
    const labels = {
      compact: 'Компактный (1–2 абзаца — бой / быстрые реплики)',
      standard: 'Обычный (2–4 развёрнутых абзаца)',
      rich: 'Развёрнутый (4–6 абзацев — большой ансамбль)',
      air: 'Как в настройках AIR',
    };
    toast('Объём хода: ' + (labels[mode] || mode));
  } catch (e) { toast(e.message, true); }
}

__OVERVIEW_JS__
__LIVE_SCENE_JS__
__AIR_SNAPSHOT_JS__
__REVIEW_JS__
__CHRONICLE_JS__
__KEEPSAKES_JS__
__PROTAGONIST_JS__
__FACT_STUDIO_JS__
__CHARACTERS_JS__
__HOOKS_JS__
/* ===================== 7. WORLD MEMORY (EPISODES, OFFSCREEN, CALENDAR, LOCATIONS, CLOCKS, SECRETS+CLUES, RUMORS, LETTERS) ===================== */
__LORE_JS__
__RUMORS_JS__
__QUESTS_JS__
__DAY_TICK_JS__
__STORY_BRIDGE_JS__
__ARC_STUDIO_JS__

__WORLD_JS__
__MODELS_JS__
__DISPATCHER_JS__
__TRACE_XRAY_JS__
__GRAPH_JS__
if (location.hash === '#lore') go('world', {subtab:'lore'});
else render();
setInterval(updateTopbar, 30000);
</script>
</body>
</html>"""

_PANEL_TEMPLATE = _bundle(_PANEL_TEMPLATE)
