'use strict';

// ───────── Elementos ─────────
const canvas = document.getElementById('game-canvas');
const ctx = canvas.getContext('2d');
const minimap = document.getElementById('minimap');
const mctx = minimap.getContext('2d');
const overlay = document.getElementById('ui-overlay');
const nameInput = document.getElementById('username');
const playBtn = document.getElementById('btn-play');
const statusEl = document.getElementById('status');
const passGroup = document.getElementById('password-group');
const passInput = document.getElementById('password');
const deathPanel = document.getElementById('death-panel');
const lbList = document.getElementById('lb-list');
const massEl = document.getElementById('stat-mass');
const pingEl = document.getElementById('stat-ping');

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
let ping = 0;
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

// ───────── Red ─────────
async function api(payload) {
  const res = await fetch('/api', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

// ¿Pide clave el servidor? Entonces se muestra el campo
async function checkPasswordNeeded() {
  try {
    const res = await api({ type: 'info' });
    passGroup.classList.toggle('hidden', !res.password);
    if (res.password) {
      try { passInput.value = sessionStorage.getItem('maggar-pass') || ''; } catch (_) { /* sin almacenamiento */ }
    }
  } catch (_) { /* si falla, se mostrará al intentar entrar */ }
}
checkPasswordNeeded();

async function play() {
  if (joining) return;
  joining = true;
  playBtn.disabled = true;
  statusEl.textContent = '';
  const name = nameInput.value.trim() || 'Jugador';
  try {
    localStorage.setItem('maggar-name', name);
    localStorage.setItem('maggar-color', selectedColor);
  } catch (_) { /* sin almacenamiento */ }

  try {
    const res = await api({ type: 'join', id: playerId, name, color: selectedColor, password: passInput.value });
    if (res.error === 'bad_password') {
      passGroup.classList.remove('hidden');
      statusEl.textContent = passInput.value
        ? `Clave incorrecta. Te ${res.left === 1 ? 'queda 1 intento' : `quedan ${res.left} intentos`} antes de tener que esperar.`
        : 'Esta partida necesita una clave de acceso.';
      passInput.focus();
      return;
    }
    if (res.error === 'too_many_attempts') {
      passGroup.classList.remove('hidden');
      statusEl.textContent = `Demasiados intentos fallidos. Espera ${res.wait} segundos y vuelve a probar.`;
      return;
    }
    if (res.error === 'ip_banned') {
      statusEl.textContent = res.reason || 'Tu conexión tiene prohibida la entrada a esta partida.';
      return;
    }
    if (res.error === 'banned') {
      statusEl.textContent = res.reason || 'Este nombre tiene prohibida la entrada.';
      return;
    }
    if (!res.id) throw new Error('respuesta sin id');
    try { sessionStorage.setItem('maggar-pass', passInput.value); } catch (_) { /* sin almacenamiento */ }
    playerId = res.id;
    myName = res.name || name;
    worldSize = res.world || worldSize;
    view.clear();
    state = null;
    cam.ready = false;
    overlay.classList.add('hidden');
    document.body.classList.add('playing');
    running = true;
    netLoop();
  } catch (_) {
    statusEl.textContent = 'No hay conexión con el servidor. Comprueba que server.py está en marcha.';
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
      const rtt = performance.now() - t0;
      ping = ping ? ping * 0.8 + rtt * 0.2 : rtt;
      if (res.error === 'ip_banned') { showMenu(null, res.reason || 'Tu conexión tiene prohibida la entrada.'); return; }
      if (res.error === 'kicked') { showMenu(null, res.reason || 'Te han expulsado de la partida.'); return; }
      if (res.error) { showMenu(null, 'La sesión ha caducado. Vuelve a entrar.'); return; }
      if (res.dead) { showMenu(res.dead); return; }
      applyState(res);
    } catch (_) {
      if (++failures > 30) { showMenu(null, 'Se ha perdido la conexión con el servidor.'); return; }
      await sleep(200);
    }

    const wait = 1000 / 30 - (performance.now() - t0);
    if (wait > 0) await sleep(wait);
  }
}

function applyState(s) {
  state = s;
  if (s.world) worldSize = s.world;   // el administrador puede cambiar el tamaño del mapa
  updatePause(s.paused);
  massEl.textContent = s.mass;
  pingEl.textContent = Math.round(ping) + ' ms';
  updateLeaderboard(s.lb, s.rank, s.mass);
}

function updatePause(p) {
  const banner = document.getElementById('pause-banner');
  banner.classList.toggle('hidden', !p);
  document.body.classList.toggle('paused', !!p);
  if (!p) return;
  document.getElementById('pause-reason').textContent = p.reason;
  const left = document.getElementById('pause-left');
  if (p.left === null) {
    left.textContent = 'Se reanudará cuando el administrador lo decida.';
  } else {
    const m = Math.floor(p.left / 60), sec = p.left % 60;
    left.textContent = `Se reanuda en ${m}:${String(sec).padStart(2, '0')}`;
  }
}

function showMenu(death, message) {
  running = false;
  ejectHeld = false;
  updatePause(null);
  document.body.classList.remove('playing');
  overlay.classList.remove('hidden');
  statusEl.textContent = message || '';
  if (death) {
    document.getElementById('d-mass').textContent = death.maxMass;
    const m = Math.floor(death.time / 60), s = death.time % 60;
    document.getElementById('d-time').textContent = `${m}:${String(s).padStart(2, '0')}`;
    document.getElementById('d-eaten').textContent = death.eaten;
    deathPanel.classList.remove('hidden');
    playBtn.textContent = 'Jugar otra vez';
  }
  playBtn.focus();
}

window.addEventListener('beforeunload', () => {
  if (playerId && navigator.sendBeacon) {
    navigator.sendBeacon('/api', new Blob(
      [JSON.stringify({ type: 'leave', id: playerId })],
      { type: 'application/json' }
    ));
  }
});

// ───────── Clasificación (sin innerHTML: los nombres no pueden inyectar HTML) ─────────
function lbRow(pos, name, score, isMe) {
  const li = document.createElement('li');
  if (isMe) li.className = 'me';
  const a = document.createElement('span'); a.className = 'pos'; a.textContent = pos + '.';
  const b = document.createElement('span'); b.className = 'name'; b.textContent = name;
  const c = document.createElement('span'); c.className = 'score'; c.textContent = score;
  li.append(a, b, c);
  return li;
}

function updateLeaderboard(lb, rank, myMass) {
  const key = JSON.stringify(lb) + rank;
  if (key === lbKey) return;
  lbKey = key;
  lbList.replaceChildren();
  lb.forEach((p, i) => lbList.append(lbRow(i + 1, p.a ? p.n + ' 💤' : p.n, p.m, p.id === playerId)));
  if (rank > lb.length) {
    const sep = document.createElement('li');
    sep.className = 'sep';
    sep.textContent = '···';
    lbList.append(sep, lbRow(rank, myName, myMass, true));
  }
}

// ───────── Controles ─────────
window.addEventListener('mousemove', e => { mouse.x = e.clientX; mouse.y = e.clientY; });
canvas.addEventListener('touchmove', e => {
  const t = e.touches[0];
  if (t) { mouse.x = t.clientX; mouse.y = t.clientY; }
  e.preventDefault();
}, { passive: false });

window.addEventListener('keydown', e => {
  if (!running) {
    if (e.key === 'Enter' && !overlay.classList.contains('hidden')) play();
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
  if (!running) return;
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

function ent(id, x, y, r, k, seen) {
  let v = view.get(id);
  if (!v) {
    v = { x, y, r };
    view.set(id, v);
  } else {
    v.x += (x - v.x) * k;
    v.y += (y - v.y) * k;
    v.r += (r - v.r) * k;
  }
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

  const cells = [];
  for (const p of state.players) {
    const fill = p.c, stroke = shade(p.c), mine = p.id === playerId;
    for (const [id, x, y, r] of p.cells) {
      cells.push({ v: ent(id, x, y, r, k, seen), fill, stroke, mine,
                   name: p.a ? p.n + ' 💤' : p.n, away: !!p.a, shield: !!p.s });
    }
  }
  const viruses = state.viruses.map(([id, x, y, r]) => ({ virus: true, v: ent(id, x, y, r, k, seen) }));
  const ejected = state.ejected.map(([id, x, y, color]) => ({ v: ent(id, x, y, EJECT_R, k, seen), color }));
  for (const id of view.keys()) if (!seen.has(id)) view.delete(id);

  // Cámara: centro de mis células y zoom según su tamaño
  const mine = cells.filter(c => c.mine);
  if (mine.length) {
    let sx = 0, sy = 0, sr = 0;
    for (const c of mine) { sx += c.v.x; sy += c.v.y; sr += c.v.r; }
    sx /= mine.length; sy /= mine.length;
    const base = Math.max(W / 1920, H / 1080);
    const targetZoom = Math.pow(Math.min(64 / sr, 1), 0.4) * base * userZoom;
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
