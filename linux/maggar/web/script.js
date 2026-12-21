'use strict';

// Versión de escritorio (Linux, P2P). La ventana solo habla con el nodo de este mismo equipo,
// que se encarga de buscar partidas, conectar con el anfitrión y tomar el relevo si se va.

// ───────── Elementos ─────────
const $ = id => document.getElementById(id);
const canvas = $('game-canvas');
const ctx = canvas.getContext('2d');
const minimap = $('minimap');
const mctx = minimap.getContext('2d');
const overlay = $('ui-overlay');
const nameInput = $('username');
const playBtn = $('btn-play');
const statusEl = $('status');
const deathPanel = $('death-panel');
const lbList = $('lb-list');
const massEl = $('stat-mass');
const pingEl = $('stat-ping');
const lobbyEl = $('lobby');
const ingameEl = $('ingame');
const gameList = $('game-list');
const joinPassForm = $('join-pass');
const joinPassInput = $('join-password');
const createForm = $('create-form');
const createOpenBtn = $('btn-create-open');
const adminEl = $('admin');
const adminOut = $('admin-out');
const adminLine = $('admin-line');
const adminLoginForm = $('admin-login');
const adminPassInput = $('admin-password');

// ───────── Colores del tablero ─────────
const OUTSIDE = '#030c0e';
const DISH = '#08191d';
const GRID = 'rgba(150, 230, 215, 0.07)';
const BORDER = 'rgba(110, 240, 200, 0.45)';
const VIRUS_FILL = 'rgba(52, 211, 120, 0.88)';
const VIRUS_EDGE = '#15803d';
const FOOD_R = 9;
const EJECT_R = 17;
const TAU = Math.PI * 2;

// ───────── Estado ─────────
let W = 0, H = 0, dpr = 1;
let worldSize = 6000;
let playerId = null;
let myName = 'Jugador';
let running = false;
let joining = false;
let state = null;
let lbKey = '';
let selectedColor = '#3b82f6';
let mouse = { x: 0, y: 0 };
let splitQueue = 0;
let ejectHeld = false;
let userZoom = 1;
let lobby = null;          // última respuesta de la sala
let pendingGid = null;     // partida que pide clave
let busy = false;
let loadedVersion = null;  // versión del programa cuando se cargó esta página
let restarting = false;
let resumeId = null;       // jugador de este equipo que sigue vivo en la partida
let pendingSpectate = false;
let spectating = false;    // modo espectador: se mira la partida sin jugador propio
let specFollow = null;     // a quién sigue la cámara (null = al primero)
let specOverview = false;  // ver el mapa entero
const specId = Math.random().toString(36).slice(2, 10);
const cam = { x: 3000, y: 3000, zoom: 1, ready: false };
const view = new Map();   // id → posición interpolada {x, y, r}

// ───────── Pantalla ─────────
function resize() {
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  W = window.innerWidth;
  H = window.innerHeight;
  canvas.width = Math.round(W * dpr);
  canvas.height = Math.round(H * dpr);
  canvas.style.width = W + 'px';
  canvas.style.height = H + 'px';
  const m = minimap.getBoundingClientRect();
  minimap.width = Math.round((m.width || 160) * dpr);
  minimap.height = Math.round((m.height || 160) * dpr);
}
window.addEventListener('resize', resize);
resize();
mouse = { x: W / 2, y: H / 2 };

// ───────── Preferencias guardadas ─────────
try {
  nameInput.value = localStorage.getItem('maggar-name') || '';
  const saved = localStorage.getItem('maggar-color');
  if (saved) selectedColor = saved;
} catch (_) { /* sin almacenamiento */ }

document.querySelectorAll('.color-dot').forEach(dot => {
  dot.classList.toggle('active', dot.dataset.color === selectedColor);
  dot.addEventListener('click', () => {
    document.querySelectorAll('.color-dot').forEach(d => d.classList.remove('active'));
    dot.classList.add('active');
    selectedColor = dot.dataset.color;
  });
});

function savePrefs() {
  try {
    localStorage.setItem('maggar-name', nameInput.value.trim());
    localStorage.setItem('maggar-color', selectedColor);
  } catch (_) { /* sin almacenamiento */ }
}

// ───────── Red (con el nodo de este equipo) ─────────
// En la app de Android no hay servidor HTTP: el juego está en el propio móvil y se le habla
// por window.MaggarNative (una llamada síncrona que devuelve JSON).
const NATIVE = typeof window.MaggarNative === 'object' && window.MaggarNative !== null;
const TOUCH = NATIVE || 'ontouchstart' in window || navigator.maxTouchPoints > 0;
const SLOW_OPS = new Set(['create', 'adminLogin', 'admin', 'join']);   // comprueban la clave: tardan un poco

async function api(payload) {
  if (NATIVE) {
    if (SLOW_OPS.has(payload.type)) await sleep(60);   // que se vea «Creando…» antes de bloquear
    return JSON.parse(window.MaggarNative.call(JSON.stringify(payload)));
  }
  const res = await fetch('/api', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

let toastTimer = 0;
let lastNotice = '';
function toast(text) {
  if (!text || text === lastNotice) return;
  lastNotice = text;
  const el = $('toast');
  el.textContent = text;
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.classList.add('hidden'); lastNotice = ''; }, 5000);
}

// ───────── Sala: buscar, crear y entrar en partidas ─────────
function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }

function renderUpdate(l) {
  const u = l.update || {};
  const box = $('update-box');
  if (restarting) return;
  if (u.state !== 'ready') { box.classList.add('hidden'); return; }
  $('update-text').textContent = l.game
    ? `Versión ${u.version} lista. Al reiniciar sales un momento de la partida; si eres el anfitrión, otro equipo la sigue.`
    : `Hay una versión nueva (${u.version}) lista para instalar.`;
  box.classList.remove('hidden');
}

function renderLobby(l) {
  lobby = l;
  if (loadedVersion === null) loadedVersion = l.version;
  else if (l.version && l.version !== loadedVersion) { location.reload(); return; }   // programa actualizado
  $('me-addr').textContent = `Maggar.io ${l.version || ''}` + (l.address ? ` · Este equipo: ${l.address}` : '');
  renderUpdate(l);
  renderRanking(l.ranking || []);
  const inGame = !!l.game;
  lobbyEl.classList.toggle('hidden', inGame);
  ingameEl.classList.toggle('hidden', !inGame);
  if (inGame) {
    const g = l.game;
    $('game-line').textContent = l.role === 'connecting'
      ? `«${g.name}»: buscando nuevo anfitrión…`
      : `«${g.name}» · anfitrión: ${g.leader ? 'tú' : g.host} · ${plural(g.machines, 'equipo', 'equipos')}`;
    // ¿Este equipo ya tiene un jugador vivo en la partida? (p. ej. al volver tras actualizarse)
    const alive = (l.mine || []).find(m => m.alive);
    resumeId = alive ? alive.id : null;
    if (alive && !running && !joining && !spectating) {
      playBtn.textContent = `Seguir jugando como ${alive.name}`;
      let auto = null;
      try { auto = sessionStorage.getItem('maggar-pid'); } catch (_) { /* sin almacenamiento */ }
      if (auto === alive.id) play();
    }
    return;
  }
  const saved = l.saved;
  $('saved-box').classList.toggle('hidden', !saved || l.role === 'connecting');
  if (saved) {
    const mins = Math.round(saved.age / 60);
    $('saved-text').textContent = `Tu partida «${saved.name}» se guardó ` +
      (mins < 1 ? 'hace un momento.' : mins < 120 ? `hace ${mins} min.` : `hace ${Math.round(mins / 60)} h.`);
  }
  const items = l.games.map(g => {
    const li = document.createElement('li');
    const info = document.createElement('div');
    info.className = 'g-info';
    const name = document.createElement('strong');
    name.textContent = (g.pw ? '🔒 ' : '') + g.name;
    const meta = document.createElement('small');
    meta.textContent = g.humans == null
      ? `Anfitrión: ${g.host} · cerca`
      : `${g.host} · ${plural(g.humans, 'jugador', 'jugadores')} · ${plural(g.bots, 'bot', 'bots')}`;
    info.append(name, meta);
    const actions = document.createElement('div');
    actions.className = 'g-actions';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn-small';
    btn.textContent = 'Unirse';
    btn.addEventListener('click', () => enter(g));
    const watch = document.createElement('button');
    watch.type = 'button';
    watch.className = 'btn-small btn-ghost';
    watch.textContent = 'Espectar';
    watch.addEventListener('click', () => enter(g, '', true));
    actions.append(btn, watch);
    li.append(info, actions);
    return li;
  });
  if (!items.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    const net = l.net || { ok: true };
    li.textContent = !l.mobile ? 'Buscando partidas… Si no aparece ninguna, crea una.'
      : net.ok ? 'Buscando partidas cerca (Bluetooth)… Si no aparece ninguna, crea una: los demás la verán.'
      : net.reason;
    const label = { permission: 'Dar permiso', location: 'Activar ubicación', bluetooth: 'Activar Bluetooth', retry: 'Reintentar' }[net.fix];
    if (l.mobile && !net.ok && label) {
      const fix = document.createElement('button');
      fix.type = 'button';
      fix.className = 'btn-small';
      fix.textContent = label;
      fix.addEventListener('click', async () => {
        fix.disabled = true;
        fix.textContent = '…';
        try { await api({ type: 'permissions', fix: net.fix }); } catch (_) { /* sin respuesta */ }
        // Si el aviso sigue igual (p. ej. el diálogo de Android aún está abierto), el botón vuelve en un momento
        setTimeout(() => { delete gameList.dataset.key; refreshLobby(); }, 1500);
      });
      li.append(' ', fix);
    }
    items.push(li);
  }
  // Si no hay partidas, lo que se ve es el aviso de la red: también cuenta para repintar
  const key = JSON.stringify([l.games, l.games.length ? null : l.net || null]);
  if (gameList.dataset.key !== key) {
    gameList.dataset.key = key;
    gameList.replaceChildren(...items);
  }
  if (pendingGid && !l.games.some(g => g.gid === pendingGid)) {
    pendingGid = null;
    joinPassForm.classList.add('hidden');
  }
}

async function refreshLobby() {
  try {
    const l = await api({ type: 'lobby' });
    renderLobby(l);
    toast(l.notice);
  } catch (_) {
    statusEl.textContent = restarting
      ? 'Instalando la versión nueva…'
      : 'El programa de Maggar.io se ha cerrado. Vuelve a abrirlo.';
  }
}

$('btn-update').addEventListener('click', async () => {
  const btn = $('btn-update');
  btn.disabled = true;
  try {
    const res = await api({ type: 'restartUpdate' });
    if (res.error) { statusEl.textContent = res.reason; btn.disabled = false; return; }
    restarting = true;
    playerId = null;
    $('update-text').textContent = 'Instalando la versión nueva… La ventana se recargará sola.';
    statusEl.textContent = '';
  } catch (_) {
    btn.disabled = false;
  }
});

setInterval(() => { if (!running && !spectating && !busy) refreshLobby(); }, 1000);
refreshLobby();

function enterError(res) {
  switch (res.error) {
    case 'bad_password': {
      joinPassForm.classList.remove('hidden');
      joinPassInput.focus();
      if (!joinPassInput.value) return 'Esta partida necesita una clave.';
      return `Clave incorrecta. Te ${res.left === 1 ? 'queda 1 intento' : `quedan ${res.left} intentos`} antes de tener que esperar.`;
    }
    case 'too_many_attempts': return `Demasiados intentos fallidos. Espera ${res.wait} segundos.`;
    case 'ip_banned': return res.reason || 'Tu equipo tiene prohibida la entrada a esta partida.';
    case 'version': return res.reason;
    default: return res.reason || 'No se ha podido entrar en la partida.';
  }
}

async function enter(g, password = '', spectate = false) {
  if (busy) return;
  statusEl.textContent = '';
  if (g.pw && !password) {
    pendingGid = g.gid;
    pendingSpectate = spectate;
    $('join-pass-label').textContent = `Clave de «${g.name}»`;
    joinPassInput.value = '';
    joinPassForm.classList.remove('hidden');
    joinPassInput.focus();
    return;
  }
  busy = true;
  statusEl.textContent = 'Conectando…';
  try {
    let res = await api({ type: 'enter', gid: g.gid, password });
    // En el móvil, conectar por Bluetooth tarda unos segundos: se pregunta hasta que acaba
    while (res.pending) {
      await sleep(300);
      res = await api({ type: 'enterStatus' });
    }
    if (res.error) { statusEl.textContent = enterError(res); return; }
    statusEl.textContent = '';
    pendingGid = null;
    joinPassForm.classList.add('hidden');
    await refreshLobby();
    if (spectate) startSpectating(); else playBtn.focus();
  } catch (_) {
    statusEl.textContent = 'No se ha podido conectar.';
  } finally {
    busy = false;
  }
}

joinPassForm.addEventListener('submit', e => {
  e.preventDefault();
  const g = lobby && lobby.games.find(x => x.gid === pendingGid);
  if (g) enter(g, joinPassInput.value, pendingSpectate);
});

createOpenBtn.addEventListener('click', () => {
  createForm.classList.remove('hidden');
  createOpenBtn.classList.add('hidden');
  const n = nameInput.value.trim();
  $('c-name').placeholder = n ? `Partida de ${n}` : 'Partida de…';
  $('c-name').focus();
});
$('btn-create-cancel').addEventListener('click', () => {
  createForm.classList.add('hidden');
  createOpenBtn.classList.remove('hidden');
});

createForm.addEventListener('submit', async e => {
  e.preventDefault();
  if (busy) return;
  const admin = $('c-admin').value;
  if (admin.length < 4) {
    statusEl.textContent = 'La clave de administración necesita al menos 4 caracteres.';
    $('c-admin').focus();
    return;
  }
  busy = true;
  $('btn-create').disabled = true;
  statusEl.textContent = 'Creando la partida…';
  const n = nameInput.value.trim();
  try {
    const res = await api({
      type: 'create',
      name: $('c-name').value.trim() || (n ? `Partida de ${n}` : ''),
      password: $('c-pass').value,
      adminPassword: admin,
      ia: Number($('c-ia').value) || 0,
      classic: Number($('c-classic').value) || 0,
    });
    if (res.error) { statusEl.textContent = res.reason || 'No se ha podido crear la partida.'; return; }
    statusEl.textContent = '';
    $('c-admin').value = '';
    $('c-pass').value = '';
    createForm.classList.add('hidden');
    createOpenBtn.classList.remove('hidden');
    await refreshLobby();
    playBtn.focus();
  } catch (_) {
    statusEl.textContent = 'No se ha podido crear la partida.';
  } finally {
    busy = false;
    $('btn-create').disabled = false;
  }
});

$('probe-form').addEventListener('submit', async e => {
  e.preventDefault();
  const addr = $('probe-addr').value.trim();
  if (!addr) return;
  const res = await api({ type: 'probe', addr });
  statusEl.textContent = res.error ? res.reason : `Buscando en ${addr}… Si hay una partida, aparecerá en la lista.`;
});

$('btn-exit').addEventListener('click', async () => {
  playerId = null;
  resumeId = null;
  forgetPlaying();
  deathPanel.classList.add('hidden');
  playBtn.textContent = 'Jugar';
  await api({ type: 'exitgame' });
  setTimeout(refreshLobby, 400);
});

// ───────── Jugar ─────────
function startPlaying(id, name) {
  playerId = id;
  myName = name;
  view.clear();
  state = null;
  resetSamples();
  cam.ready = false;
  overlay.classList.add('hidden');
  document.body.classList.add('playing');
  try { sessionStorage.setItem('maggar-pid', id); } catch (_) { /* sin almacenamiento */ }
  running = true;
  netLoop();
}

function forgetPlaying() {
  try { sessionStorage.removeItem('maggar-pid'); } catch (_) { /* sin almacenamiento */ }
}

async function play() {
  if (joining || !lobby || !lobby.game) return;
  if (resumeId) {                                 // seguir con el jugador que ya tenemos
    const me = (lobby.mine || []).find(m => m.id === resumeId);
    resumeId = null;
    startPlaying(me.id, me.name);
    return;
  }
  joining = true;
  playBtn.disabled = true;
  statusEl.textContent = '';
  const name = nameInput.value.trim() || 'Jugador';
  savePrefs();

  try {
    const res = await api({ type: 'join', id: playerId, name, color: selectedColor });
    if (res.error === 'banned' || res.error === 'ip_banned') {
      statusEl.textContent = res.reason || 'No puedes entrar en esta partida.';
      return;
    }
    if (res.error) {
      statusEl.textContent = 'La partida está cambiando de anfitrión. Prueba otra vez en un momento.';
      return;
    }
    worldSize = res.world || worldSize;
    startPlaying(res.id, res.name || name);
  } catch (_) {
    statusEl.textContent = 'El programa de Maggar.io no responde.';
  } finally {
    joining = false;
    playBtn.disabled = false;
  }
}

async function netLoop() {
  let failures = 0;
  while (running) {
    const t0 = performance.now();
    const payload = {
      type: 'update',
      id: playerId,
      split: splitQueue,
      eject: ejectHeld,
      vw: W / 2 / cam.zoom + 150,
      vh: H / 2 / cam.zoom + 150,
    };
    if (cam.ready) {
      payload.tx = cam.x + (mouse.x - W / 2) / cam.zoom;
      payload.ty = cam.y + (mouse.y - H / 2) / cam.zoom;
    }
    splitQueue = 0;

    try {
      const res = await api(payload);
      failures = 0;
      if (res.id && res.id !== playerId) playerId = res.id;   // volvió a entrar con otro anfitrión
      if (res.error === 'kicked') { showMenu(null, res.reason || 'Te han expulsado de la partida.'); return; }
      if (res.error === 'no_game') { showMenu(null, 'Ya no estás en la partida.'); return; }
      if (res.error) { showMenu(null, 'Has salido de la partida. Vuelve a entrar.'); return; }
      toast(res.notice);
      $('net-banner').classList.toggle('hidden', !res.reconnecting);
      if (res.dead) { showMenu(res.dead); return; }
      if (res.players) applyState(res);
    } catch (_) {
      if (++failures > 30) { showMenu(null, 'El programa de Maggar.io no responde.'); return; }
      await sleep(200);
    }

    const wait = 1000 / 30 - (performance.now() - t0);
    if (wait > 0) await sleep(wait);
  }
}

function applyState(s) {
  noteSample(s);
  state = s;
  if (s.world) worldSize = s.world;   // el administrador puede cambiar el tamaño del mapa
  updatePause(s.paused);
  massEl.textContent = s.mass;
  pingEl.textContent = s.net == null ? `anfitrión: tú` : `${s.net} ms · anfitrión: ${s.host}`;
  updateLeaderboard(s.lb, s.rank, s.mass);
}

function updatePause(p) {
  const banner = $('pause-banner');
  banner.classList.toggle('hidden', !p);
  document.body.classList.toggle('paused', !!p);
  if (!p) return;
  $('pause-reason').textContent = p.reason;
  const left = $('pause-left');
  if (p.left === null) {
    left.textContent = 'Se reanudará cuando el administrador lo decida.';
  } else {
    const m = Math.floor(p.left / 60), sec = p.left % 60;
    left.textContent = `Se reanuda en ${m}:${String(sec).padStart(2, '0')}`;
  }
}

function showMenu(death, message) {
  running = false;
  forgetPlaying();
  ejectHeld = false;
  updatePause(null);
  $('net-banner').classList.add('hidden');
  document.body.classList.remove('playing');
  overlay.classList.remove('hidden');
  statusEl.textContent = message || '';
  if (death) {
    $('d-mass').textContent = death.maxMass;
    const m = Math.floor(death.time / 60), s = death.time % 60;
    $('d-time').textContent = `${m}:${String(s).padStart(2, '0')}`;
    $('d-eaten').textContent = death.eaten;
    deathPanel.classList.remove('hidden');
    playBtn.textContent = 'Jugar otra vez';
  } else {
    deathPanel.classList.add('hidden');
    playBtn.textContent = 'Jugar';
  }
  refreshLobby();
  playBtn.focus();
}

window.addEventListener('beforeunload', () => {
  if (NATIVE || !navigator.sendBeacon) return;
  const send = obj => navigator.sendBeacon('/api', new Blob([JSON.stringify(obj)], { type: 'application/json' }));
  // No se manda «leave»: al cerrar o recargar, el jugador se queda dormido unos minutos por si
  // vuelve (p. ej. tras actualizarse). Para irse del todo está «Salir de la partida».
  send({ type: 'closing' });
});

// ───────── Modo espectador ─────────
function startSpectating() {
  if (!lobby || !lobby.game || spectating) return;
  spectating = true;
  specFollow = null;
  specOverview = false;
  view.clear();
  state = null;
  resetSamples();
  cam.ready = false;
  overlay.classList.add('hidden');
  document.body.classList.add('playing', 'spectating');
  specLoop();
}

function stopSpectating(message) {
  spectating = false;
  document.body.classList.remove('spectating');
  showMenu(null, message);
}

async function specLoop() {
  let failures = 0;
  while (spectating) {
    const t0 = performance.now();
    try {
      const res = await api({ type: 'specview', sid: specId, follow: specFollow, overview: specOverview,
                              vw: W / 2 / cam.zoom + 150, vh: H / 2 / cam.zoom + 150 });
      failures = 0;
      if (!spectating) return;
      if (res.error) { stopSpectating('Ya no estás en la partida.'); return; }
      toast(res.notice);
      $('net-banner').classList.toggle('hidden', !res.reconnecting);
      if (res.players) {
        noteSample(res);
        state = res;
        if (res.world) worldSize = res.world;
        updatePause(res.paused);
        updateLeaderboard(res.lb, 0, 0);
        const f = res.focus;
        if (f && f.id !== specFollow && specFollow !== null && !res.lb.some(x => x.id === specFollow)) specFollow = null;
        $('spec-text').textContent = specOverview ? 'Mapa entero'
          : f ? `Siguiendo a ${f.n} · ${f.pos}º · masa ${f.m}` : 'No hay nadie jugando';
      }
    } catch (_) {
      if (++failures > 30) { stopSpectating('El programa de Maggar.io no responde.'); return; }
      await sleep(200);
    }
    const wait = 1000 / 30 - (performance.now() - t0);
    if (wait > 0) await sleep(wait);
  }
}

function specCycle(step) {
  const ids = (state && state.lb || []).filter(x => !x.a).map(x => x.id);
  if (!ids.length) return;
  const cur = state.focus ? ids.indexOf(state.focus.id) : -1;
  specFollow = ids[(cur + step + ids.length) % ids.length];
  specOverview = false;
}

lbList.addEventListener('click', e => {
  const li = e.target.closest('li[data-id]');
  if (spectating && li) { specFollow = li.dataset.id; specOverview = false; }
});

$('btn-spectate').addEventListener('click', () => {
  forgetPlaying();
  resumeId = null;
  startSpectating();
});

// ───────── Partida guardada y ranking histórico ─────────
$('btn-resume').addEventListener('click', async () => {
  $('btn-resume').disabled = true;
  statusEl.textContent = 'Volviendo a la partida…';
  try { await api({ type: 'resume' }); } catch (_) { /* se verá en la sala */ }
  setTimeout(() => { $('btn-resume').disabled = false; statusEl.textContent = ''; refreshLobby(); }, 1500);
});

let rankKey = '';
function renderRanking(rows) {
  const key = JSON.stringify(rows);
  if (key === rankKey) return;
  rankKey = key;
  $('ranking').classList.toggle('hidden', !rows.length);
  const list = $('rank-list');
  list.replaceChildren(...rows.map(r => {
    const li = document.createElement('li');
    const name = document.createElement('span'); name.className = 'name'; name.textContent = r.name;
    const best = document.createElement('span'); best.className = 'score'; best.textContent = r.best;
    const extra = document.createElement('small');
    const played = r.minutes >= 60 ? `${Math.floor(r.minutes / 60)} h ${r.minutes % 60} min` : `${r.minutes} min`;
    extra.textContent = `${r.eaten} comidos · ${played} · ${r.lives} ${r.lives === 1 ? 'vida' : 'vidas'}`;
    li.append(name, best, extra);
    return li;
  }));
}

// ───────── Clasificación (sin innerHTML: los nombres no pueden inyectar HTML) ─────────
function lbRow(pos, name, score, isMe, id) {
  const li = document.createElement('li');
  if (isMe) li.className = 'me';
  if (id) li.dataset.id = id;
  const a = document.createElement('span'); a.className = 'pos'; a.textContent = pos + '.';
  const b = document.createElement('span'); b.className = 'name'; b.textContent = name;
  const c = document.createElement('span'); c.className = 'score'; c.textContent = score;
  li.append(a, b, c);
  return li;
}

function updateLeaderboard(lb, rank, myMass) {
  const key = JSON.stringify(lb) + rank + (spectating && state && state.focus ? state.focus.id : '');
  if (key === lbKey) return;
  lbKey = key;
  lbList.replaceChildren();
  lb.forEach((p, i) => lbList.append(lbRow(i + 1, p.a ? p.n + ' 💤' : p.n, p.m,
                                           spectating ? state && state.focus && p.id === state.focus.id : p.id === playerId,
                                           p.id)));
  if (!spectating && rank > lb.length) {
    const sep = document.createElement('li');
    sep.className = 'sep';
    sep.textContent = '···';
    lbList.append(sep, lbRow(rank, myName, myMass, true));
  }
}

// ───────── Administración ─────────
const cmdHistory = [];
let historyPos = 0;

function adminPrint(text, cls) {
  const span = document.createElement('span');
  if (cls) span.className = cls;
  span.textContent = text + '\n';
  adminOut.append(span);
  adminOut.scrollTop = adminOut.scrollHeight;
}

async function refreshAdminLock() {
  try { lobby = await api({ type: 'lobby' }); } catch (_) { /* sin respuesta */ }
  const unlocked = !!(lobby && lobby.admin);
  adminLoginForm.classList.toggle('hidden', unlocked);
  $('admin-lock').classList.toggle('hidden', !unlocked);
  adminLine.disabled = !unlocked;
  (unlocked ? adminLine : adminPassInput).focus();
}

function openAdmin() {
  if (!lobby || !lobby.game) { statusEl.textContent = 'Entra en una partida para administrarla.'; return; }
  ejectHeld = false;
  adminEl.classList.remove('hidden');
  if (!adminOut.childElementCount) {
    adminPrint('Los comandos son los de la consola de server.py. Escribe "help" para verlos.', 'muted');
  }
  refreshAdminLock();
}

function closeAdmin() {
  adminEl.classList.add('hidden');
  if (running) canvas.focus();
}

adminLoginForm.addEventListener('submit', async e => {
  e.preventDefault();
  const res = await api({ type: 'adminLogin', password: adminPassInput.value });
  adminPassInput.value = '';
  if (res.error) { adminPrint(res.reason, 'err'); adminPassInput.focus(); return; }
  adminPrint('Comandos de administración desbloqueados.', 'muted');
  refreshAdminLock();
});

$('admin-lock').addEventListener('click', async () => {
  await api({ type: 'adminLogout' });
  adminPrint('Comandos de administración bloqueados.', 'muted');
  refreshAdminLock();
});

$('admin-form').addEventListener('submit', async e => {
  e.preventDefault();
  const line = adminLine.value.trim();
  if (!line) return;
  cmdHistory.push(line);
  historyPos = cmdHistory.length;
  adminLine.value = '';
  adminPrint('> ' + line, 'cmd');
  adminLine.disabled = true;
  try {
    const res = await api({ type: 'admin', line });
    adminPrint(res.out || '(sin respuesta)', /^Error|^Locked/.test(res.out || '') ? 'err' : '');
  } catch (_) {
    adminPrint('Error: el programa no responde.', 'err');
  }
  adminLine.disabled = false;
  adminLine.focus();
  if (/^adminpass\b/i.test(line)) refreshAdminLock();
});

adminLine.addEventListener('keydown', e => {
  if (e.key === 'ArrowUp' && historyPos > 0) {
    adminLine.value = cmdHistory[--historyPos];
    e.preventDefault();
  } else if (e.key === 'ArrowDown') {
    historyPos = Math.min(cmdHistory.length, historyPos + 1);
    adminLine.value = cmdHistory[historyPos] || '';
    e.preventDefault();
  }
});

$('admin-close').addEventListener('click', closeAdmin);
$('btn-admin').addEventListener('click', openAdmin);

// ───────── Controles ─────────
window.addEventListener('mousemove', e => { mouse.x = e.clientX; mouse.y = e.clientY; });

// Pantalla táctil: joystick flotante para la dirección (aparece donde pones el dedo);
// con dos dedos, zoom. Los botones ÷ y W van aparte, así que se pueden usar a la vez.
const JOY_R = 56;                     // radio por el que se mueve el mando
const JOY_DEAD = 6;                   // zona muerta: con el dedo quieto en el centro, la célula se para
const joyEl = $('joystick');
const knobEl = $('joy-knob');
let joy = null;                       // { id, x, y } del dedo que lleva el joystick
let pinch = null;

function joyPlace(x, y) { joyEl.style.left = x + 'px'; joyEl.style.top = y + 'px'; }
function joyRest() {
  joy = null;
  joyEl.classList.remove('active');
  knobEl.style.transform = '';
  joyPlace(28 + JOY_R, H - 120 - JOY_R);   // en reposo, encima del marcador de masa
  mouse = { x: W / 2, y: H / 2 };          // soltar el joystick = pararse
}
function joyMove(px, py) {
  let dx = px - joy.x, dy = py - joy.y;
  const d = Math.hypot(dx, dy);
  if (d > JOY_R) { dx *= JOY_R / d; dy *= JOY_R / d; }
  knobEl.style.transform = `translate(${dx}px, ${dy}px)`;
  if (d < JOY_DEAD) { mouse = { x: W / 2, y: H / 2 }; return; }
  // El objetivo va en esa dirección; cuanto más lejos el mando, más lejos el objetivo
  const dc = Math.min(d, JOY_R);
  const reach = Math.min(W, H) * 0.45 * dc / JOY_R;
  mouse = { x: W / 2 + dx / dc * reach, y: H / 2 + dy / dc * reach };
}
function touchDist(a, b) { return Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY); }
function findTouch(list, id) { for (const t of list) if (t.identifier === id) return t; return null; }

canvas.addEventListener('touchstart', e => {
  e.preventDefault();
  if (e.touches.length >= 2) {                // segundo dedo: zoom (el joystick se suelta)
    pinch = { d: touchDist(e.touches[0], e.touches[1]), zoom: userZoom };
    if (joy) joyRest();
    return;
  }
  const t = e.changedTouches[0];
  if (!t || spectating || !running) return;
  const x = Math.min(Math.max(t.clientX, JOY_R + 8), W - JOY_R - 8);
  const y = Math.min(Math.max(t.clientY, JOY_R + 8), H - JOY_R - 8);
  joy = { id: t.identifier, x, y };
  joyPlace(x, y);
  joyEl.classList.add('active');
  joyMove(t.clientX, t.clientY);
}, { passive: false });
canvas.addEventListener('touchmove', e => {
  e.preventDefault();
  if (pinch && e.touches.length >= 2) {
    const d = touchDist(e.touches[0], e.touches[1]);
    userZoom = Math.min(1.8, Math.max(0.45, pinch.zoom * d / Math.max(1, pinch.d)));
    return;
  }
  const t = joy && findTouch(e.touches, joy.id);
  if (t) joyMove(t.clientX, t.clientY);
}, { passive: false });
for (const ev of ['touchend', 'touchcancel']) {
  canvas.addEventListener(ev, e => {
    if (e.touches.length < 2) pinch = null;
    if (joy && findTouch(e.changedTouches, joy.id)) joyRest();
  });
}
window.addEventListener('resize', () => { if (!joy) joyRest(); });
joyRest();

if (TOUCH) document.body.classList.add('touch');
if (NATIVE) document.body.classList.add('native');
const splitBtn = $('btn-split');
const ejectBtn = $('btn-eject');
splitBtn.addEventListener('touchstart', e => {
  e.preventDefault();
  splitQueue = Math.min(4, splitQueue + 1);
  splitBtn.classList.add('pressed');
}, { passive: false });
splitBtn.addEventListener('touchend', () => splitBtn.classList.remove('pressed'));
splitBtn.addEventListener('click', () => { splitQueue = Math.min(4, splitQueue + 1); });
ejectBtn.addEventListener('touchstart', e => { e.preventDefault(); ejectHeld = true; ejectBtn.classList.add('pressed'); }, { passive: false });
for (const ev of ['touchend', 'touchcancel']) {
  ejectBtn.addEventListener(ev, () => { ejectHeld = false; ejectBtn.classList.remove('pressed'); });
}
$('spec-prev').addEventListener('click', () => specCycle(-1));
$('spec-next').addEventListener('click', () => specCycle(1));
$('spec-map').addEventListener('click', () => { specOverview = !specOverview; });
$('spec-exit').addEventListener('click', () => stopSpectating());

// Botón «atrás» del móvil: cerrar lo que esté abierto. Devuelve true si ha hecho algo.
window.maggarBack = () => {
  if (!adminEl.classList.contains('hidden')) { closeAdmin(); return true; }
  if (spectating) { stopSpectating(); return true; }
  if (running) { showMenu(null); return true; }
  if (!createForm.classList.contains('hidden')) { $('btn-create-cancel').click(); return true; }
  return false;
};

window.addEventListener('keydown', e => {
  if (e.key === 'F2') {
    e.preventDefault();
    if (adminEl.classList.contains('hidden')) openAdmin(); else closeAdmin();
    return;
  }
  if (!adminEl.classList.contains('hidden')) {
    if (e.key === 'Escape') closeAdmin();
    return;                      // escribiendo en la consola: no mover la célula
  }
  if (spectating) {
    if (e.key === 'Escape') stopSpectating();
    else if (e.key === 'ArrowRight') specCycle(1);
    else if (e.key === 'ArrowLeft') specCycle(-1);
    else if (e.code === 'Space') { e.preventDefault(); specOverview = !specOverview; }
    return;
  }
  if (!running) {
    if (e.key === 'Enter' && e.target === nameInput && lobby && lobby.game) play();
    return;
  }
  if (e.code === 'Space') {
    e.preventDefault();
    if (!e.repeat) splitQueue = Math.min(4, splitQueue + 1);
  } else if (e.code === 'KeyW') {
    ejectHeld = true;
  }
});
window.addEventListener('keyup', e => { if (e.code === 'KeyW') ejectHeld = false; });
window.addEventListener('blur', () => { ejectHeld = false; });
window.addEventListener('wheel', e => {
  if (!(running || spectating) || !adminEl.classList.contains('hidden')) return;
  userZoom = Math.min(1.8, Math.max(0.45, userZoom * Math.exp(-e.deltaY * 0.0012)));
}, { passive: true });

playBtn.addEventListener('click', play);

// ───────── Utilidades de dibujo ─────────
const hueCache = [];
const hue = h => hueCache[h] || (hueCache[h] = `hsl(${h}, 85%, 62%)`);

const shadeCache = new Map();
function shade(hex) {
  let out = shadeCache.get(hex);
  if (!out) {
    const n = parseInt(hex.slice(1), 16);
    const f = 0.72;
    const r = Math.round(((n >> 16) & 255) * f);
    const g = Math.round(((n >> 8) & 255) * f);
    const b = Math.round((n & 255) * f);
    out = `rgb(${r}, ${g}, ${b})`;
    shadeCache.set(hex, out);
  }
  return out;
}

// ───────── Movimiento suave aunque lleguen pocas imágenes ─────────
// En un móvil invitado (por Bluetooth) llegan 15 imágenes por segundo o menos, y a ráfagas. Si cada
// célula solo se deslizara hasta su última posición, avanzaría y se pararía: tirones. Así que cada
// una sigue moviéndose a su velocidad entre una imagen y la siguiente (como mucho MAX_AHEAD s) y se
// corrige poco a poco al llegar la real. La velocidad se mide con el reloj del juego que trae cada
// imagen («t»); si no lo trae (el servidor de Linux, que en la red de casa ya manda 30 por segundo
// y sin esperas), se hace como siempre: deslizarse hasta la última posición.
const MAX_AHEAD = 0.4;
const MAX_SPEED = 4000;      // más rápido que esto no es moverse, es un salto (p. ej. reaparecer)
const sample = { t: null, offset: 0, fresh: false, clock: false };

function resetSamples() { sample.t = null; sample.offset = 0; sample.fresh = false; sample.clock = false; }

/** Llega una imagen: ¿es nueva? (un invitado puede devolver la misma varias veces) */
function noteSample(s) {
  const now = performance.now() / 1000;
  sample.clock = typeof s.t === 'number';
  const t = sample.clock ? s.t : now;
  if (t === sample.t) return;
  const d = now - t;   // retraso de llegada (más una constante: los relojes no son el mismo)
  // Se toma el menor retraso visto (la imagen que llegó más rápido) y se adapta despacio; si el reloj
  // salta (otra partida, otro anfitrión), se empieza de cero
  if (sample.t === null || t < sample.t || Math.abs(d - sample.offset) > 2) sample.offset = d;
  else if (d < sample.offset) sample.offset = d;
  else sample.offset += (d - sample.offset) * 0.02;
  sample.t = t;
  sample.fresh = true;
}

function ent(id, x, y, r, k, seen, now) {
  let v = view.get(id);
  if (!v) {
    v = { x, y, r, tx: x, ty: y, tt: sample.t, vx: 0, vy: 0 };
    view.set(id, v);
  } else if (sample.fresh && v.tt !== sample.t) {
    // Posición nueva: velocidad = lo que ha avanzado / el tiempo de juego que ha pasado
    const dt = sample.t - v.tt;
    let vx = 0, vy = 0;
    if (sample.clock && dt > 0 && dt < 0.6) {
      vx = (x - v.tx) / dt; vy = (y - v.ty) / dt;
      if (Math.hypot(vx, vy) > MAX_SPEED) { vx = 0; vy = 0; }
    }
    v.vx = v.vx * 0.3 + vx * 0.7;
    v.vy = v.vy * 0.3 + vy * 0.7;
    v.tx = x; v.ty = y; v.tt = sample.t;
  }
  const ahead = Math.max(0, Math.min(MAX_AHEAD, now - sample.offset - v.tt));
  v.x += (v.tx + v.vx * ahead - v.x) * k;
  v.y += (v.ty + v.vy * ahead - v.y) * k;
  v.r += (r - v.r) * k;
  seen.add(id);
  return v;
}

function drawGrid(x0, x1, y0, y1) {
  const step = 50;
  ctx.strokeStyle = GRID;
  ctx.lineWidth = 1 / cam.zoom;
  ctx.beginPath();
  const sx = Math.max(0, Math.floor(x0 / step) * step), ex = Math.min(worldSize, x1);
  const sy = Math.max(0, Math.floor(y0 / step) * step), ey = Math.min(worldSize, y1);
  const top = Math.max(0, y0), bottom = Math.min(worldSize, y1);
  const left = Math.max(0, x0), right = Math.min(worldSize, x1);
  for (let x = sx; x <= ex; x += step) { ctx.moveTo(x, top); ctx.lineTo(x, bottom); }
  for (let y = sy; y <= ey; y += step) { ctx.moveTo(left, y); ctx.lineTo(right, y); }
  ctx.stroke();
}

function drawVirus(v) {
  const { x, y, r } = v;
  const spikes = Math.max(20, Math.min(60, Math.round(r / 4)));
  ctx.beginPath();
  for (let i = 0; i <= spikes * 2; i++) {
    const a = (i / (spikes * 2)) * TAU;
    const d = i % 2 === 0 ? r : r * 0.92;
    const px = x + Math.cos(a) * d, py = y + Math.sin(a) * d;
    if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fillStyle = VIRUS_FILL;
  ctx.fill();
  ctx.lineWidth = 4;
  ctx.strokeStyle = VIRUS_EDGE;
  ctx.stroke();
}

function drawCell(c) {
  const { x, y, r } = c.v;
  if (c.away) ctx.globalAlpha = 0.35;       // jugador ausente (su equipo se está reiniciando)
  drawCellBody(c, x, y, r);
  ctx.globalAlpha = 1;
  if (c.shield) {                           // recién aparecido: no se le puede comer
    ctx.beginPath();
    ctx.arc(x, y, r + Math.max(4, r * 0.12), 0, TAU);
    ctx.setLineDash([10, 8]);
    ctx.lineWidth = Math.max(2, r * 0.05);
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.75)';
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

function drawCellBody(c, x, y, r) {
  ctx.beginPath();
  ctx.arc(x, y, r, 0, TAU);
  ctx.fillStyle = c.fill;
  ctx.fill();

  const lw = Math.max(2, r * 0.07);
  ctx.beginPath();
  ctx.arc(x, y, Math.max(1, r - lw / 2), 0, TAU);
  ctx.lineWidth = lw;
  ctx.strokeStyle = c.stroke;
  ctx.stroke();

  if (r * cam.zoom < 14) return;
  const fs = Math.max(r * 0.32, 11 / cam.zoom);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.font = `800 ${fs}px "Trebuchet MS", "Segoe UI", sans-serif`;
  ctx.lineWidth = fs * 0.14;
  ctx.strokeStyle = 'rgba(0, 0, 0, 0.75)';
  ctx.fillStyle = '#ffffff';
  ctx.strokeText(c.name, x, y);
  ctx.fillText(c.name, x, y);

  if (c.mine || r > 45) {
    const ms = fs * 0.55;
    ctx.font = `700 ${ms}px "Trebuchet MS", "Segoe UI", sans-serif`;
    ctx.lineWidth = ms * 0.14;
    const mass = String(Math.round((r * r) / 100));
    ctx.strokeText(mass, x, y + fs * 0.85);
    ctx.fillText(mass, x, y + fs * 0.85);
  }
}

function drawMinimap(mine, x0, y0, x1, y1) {
  const w = minimap.width, h = minimap.height;
  const s = w / worldSize;
  mctx.setTransform(1, 0, 0, 1, 0, 0);
  mctx.clearRect(0, 0, w, h);
  mctx.fillStyle = 'rgba(8, 30, 36, 0.85)';
  mctx.fillRect(0, 0, w, h);

  mctx.strokeStyle = 'rgba(150, 230, 215, 0.12)';
  mctx.lineWidth = 1;
  mctx.beginPath();
  for (let i = 1; i < 5; i++) {
    const p = Math.round((w * i) / 5) + 0.5;
    mctx.moveTo(p, 0); mctx.lineTo(p, h);
    mctx.moveTo(0, p); mctx.lineTo(w, p);
  }
  mctx.stroke();

  mctx.strokeStyle = 'rgba(255, 255, 255, 0.35)';
  mctx.strokeRect(x0 * s, y0 * s, (x1 - x0) * s, (y1 - y0) * s);

  mctx.fillStyle = '#ffd166';
  for (const c of mine) {
    mctx.beginPath();
    mctx.arc(c.v.x * s, c.v.y * s, Math.max(2.5 * dpr, c.v.r * s), 0, TAU);
    mctx.fill();
  }
}

// ───────── Bucle de renderizado ─────────
let lastT = performance.now();

function frame(t) {
  const dt = Math.min(0.1, (t - lastT) / 1000);
  lastT = t;
  draw(dt);
  requestAnimationFrame(frame);
}

function draw(dt) {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = OUTSIDE;
  ctx.fillRect(0, 0, W, H);
  if (!state) {
    ctx.fillStyle = DISH;
    ctx.fillRect(0, 0, W, H);
    return;
  }

  const k = 1 - Math.exp(-dt * 16);
  const seen = new Set();
  const now = performance.now() / 1000;

  const cells = [];
  for (const p of state.players) {
    const fill = p.c, stroke = shade(p.c), mine = p.id === playerId;
    for (const [id, x, y, r] of p.cells) {
      cells.push({ v: ent(id, x, y, r, k, seen, now), fill, stroke, mine: mine && !spectating,
                   name: p.a ? p.n + ' 💤' : p.n, away: !!p.a, shield: !!p.s });
    }
  }
  const viruses = state.viruses.map(([id, x, y, r]) => ({ virus: true, v: ent(id, x, y, r, k, seen, now) }));
  const ejected = state.ejected.map(([id, x, y, color]) => ({ v: ent(id, x, y, EJECT_R, k, seen, now), color }));
  sample.fresh = false;
  for (const id of view.keys()) if (!seen.has(id)) view.delete(id);

  // Cámara: centro de mis células y zoom según su tamaño (o lo que mira el espectador)
  const mine = spectating ? [] : cells.filter(c => c.mine);
  let camTarget = null;
  if (spectating && state.cam) {
    const base = Math.max(W / 1920, H / 1080);
    camTarget = state.focus
      ? [state.cam[0], state.cam[1], Math.pow(Math.min(64 / Math.max(1, state.focus.r), 1), 0.4) * base * userZoom]
      : [state.cam[0], state.cam[1], Math.min(W, H) / (worldSize * 1.08) * userZoom];
  } else if (mine.length) {
    let sx = 0, sy = 0, sr = 0;
    for (const c of mine) { sx += c.v.x; sy += c.v.y; sr += c.v.r; }
    sx /= mine.length; sy /= mine.length;
    const base = Math.max(W / 1920, H / 1080);
    camTarget = [sx, sy, Math.pow(Math.min(64 / sr, 1), 0.4) * base * userZoom];
  }
  if (camTarget) {
    const [sx, sy, targetZoom] = camTarget;
    if (!cam.ready) {
      cam.x = sx; cam.y = sy; cam.zoom = targetZoom; cam.ready = true;
    } else {
      const kc = 1 - Math.exp(-dt * 10);
      cam.x += (sx - cam.x) * kc;
      cam.y += (sy - cam.y) * kc;
      cam.zoom += (targetZoom - cam.zoom) * (1 - Math.exp(-dt * 4));
    }
  }

  const x0 = cam.x - W / 2 / cam.zoom, x1 = cam.x + W / 2 / cam.zoom;
  const y0 = cam.y - H / 2 / cam.zoom, y1 = cam.y + H / 2 / cam.zoom;

  ctx.save();
  ctx.translate(W / 2, H / 2);
  ctx.scale(cam.zoom, cam.zoom);
  ctx.translate(-cam.x, -cam.y);

  ctx.fillStyle = DISH;
  ctx.fillRect(0, 0, worldSize, worldSize);
  drawGrid(x0, x1, y0, y1);
  ctx.strokeStyle = BORDER;
  ctx.lineWidth = 6 / cam.zoom + 2;
  ctx.strokeRect(0, 0, worldSize, worldSize);

  // Comida
  for (const [x, y, h] of state.food) {
    if (x < x0 - FOOD_R || x > x1 + FOOD_R || y < y0 - FOOD_R || y > y1 + FOOD_R) continue;
    ctx.beginPath();
    ctx.arc(x, y, FOOD_R, 0, TAU);
    ctx.fillStyle = hue(h);
    ctx.fill();
  }

  // Masa expulsada
  for (const e of ejected) {
    ctx.beginPath();
    ctx.arc(e.v.x, e.v.y, EJECT_R, 0, TAU);
    ctx.fillStyle = e.color;
    ctx.fill();
    ctx.lineWidth = 3;
    ctx.strokeStyle = shade(e.color);
    ctx.stroke();
  }

  // Células y virus, de menor a mayor para que lo grande tape a lo pequeño
  const drawables = cells.concat(viruses).sort((a, b) => a.v.r - b.v.r);
  for (const d of drawables) {
    if (d.virus) drawVirus(d.v); else drawCell(d);
  }

  ctx.restore();
  drawMinimap(mine, x0, y0, x1, y1);
}

requestAnimationFrame(frame);
