"""Local Museum Gallery & Anti-Spyware Control Panel for Samsung The Frame TV."""

from __future__ import annotations

import asyncio
import ssl
from pathlib import Path
from typing import Any

from aiohttp import web

from frame_art.acoustics import (
    analyze_and_apply_browser_pcm,
    analyze_live_movie_sample,
    apply_theater_master_tune,
    build_and_apply_greatroom_cinema_tune,
    get_autotuner,
    get_cached_sweep_assets,
    get_cached_tv_probe,
    get_dynamic_rsi,
    list_all_sonos_targets,
    load_spatial_map,
    trigger_single_speaker_sweep,
)
from frame_art.catalog import GALLERY_DIR, load_manifest
from frame_art.config import DATA_DIR, FrameConfig, get_local_lan_ip, save_config
from frame_art.privacy import SAMSUNG_SPYWARE_SUFFIXES, load_dns_shield_stats, privacy_lockdown_guide
from frame_art.scheduler import current_mood_for_hour, run_rotation_loop, run_tv_wake_watcher_loop, show_artwork_by_slug, show_next_artwork
from frame_art.sonos import (
    load_sonos_toggle_state,
    optimize_sonos_atmos_sound,
    route_tv_audio,
    set_sonos_volume,
    sonos_topology_as_dicts,
    toggle_full_home_tv,
    ungroup_sonos_rooms,
    watch_tv_audio_sync,
    wireless_zero_lag_guide,
)
from frame_art.tv import FrameTVController

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>The Frame — 4K World Museum Art Mode & Privacy Shield</title>
<style>
  :root {
    --bg: #0f1012; --card: #181a1f; --border: #282b33;
    --text: #eceae4; --muted: #98968f; --accent: #d4a853; --ok: #4ade80; --warn: #fbbf24; --danger: #f87171;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Inter", sans-serif; background: var(--bg); color: var(--text); }
  header { padding: 20px 28px; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 16px; align-items: center; justify-content: space-between; background: #131519; }
  h1 { margin: 0; font-size: 1.25rem; font-weight: 600; letter-spacing: 0.02em; }
  .subtitle { color: var(--muted); font-size: 0.85rem; margin-top: 2px; }
  .controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  button, select { background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px 14px; font-size: 0.85rem; cursor: pointer; transition: border-color .15s, background .15s; }
  button:hover { border-color: var(--accent); }
  button.primary { background: var(--accent); color: #111; border-color: var(--accent); font-weight: 600; }
  button.primary:hover { filter: brightness(1.08); }
  .bar { padding: 14px 28px; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 14px; align-items: center; justify-content: space-between; background: #121418; }
  .pill { font-size: 0.8rem; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); }
  .pill.ok { color: var(--ok); border-color: rgba(74,222,128,.35); }
  .pill.warn { color: var(--warn); border-color: rgba(251,191,36,.35); }
  .tabs { display: flex; gap: 8px; }
  .tabs button.active { background: var(--accent); color: #111; border-color: var(--accent); font-weight: 600; }
  main { padding: 24px 28px; max-width: 1520px; margin: 0 auto; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 20px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; display: flex; flex-direction: column; transition: transform .15s, border-color .15s; }
  .card:hover { transform: translateY(-2px); border-color: rgba(212,168,83,.6); }
  .card.active { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .thumb { width: 100%; aspect-ratio: 16/9; object-fit: cover; background: #0a0b0d; display: block; }
  .meta { padding: 14px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
  .title { font-weight: 600; font-size: 0.96rem; line-height: 1.3; }
  .artist { color: var(--accent); font-size: 0.84rem; }
  .details { color: var(--muted); font-size: 0.76rem; }
  .card-actions { display: flex; justify-content: space-between; align-items: center; margin-top: auto; padding-top: 8px; gap: 8px; }
  .toast { position: fixed; bottom: 20px; right: 20px; background: #1e2128; border: 1px solid var(--accent); padding: 12px 16px; border-radius: 10px; font-size: 0.86rem; display: none; z-index: 99; max-width: 420px; }
  .shield-panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 20px; margin-bottom: 24px; display: none; }
  .shield-panel.open { display: block; }
  pre { background: #101216; border: 1px solid var(--border); border-radius: 8px; padding: 14px; overflow-x: auto; font-size: 0.8rem; color: #d5d3cc; line-height: 1.45; }
  .stats-row { display: flex; flex-wrap: wrap; gap: 14px; margin-bottom: 14px; }
  .stat { background: #121418; border: 1px solid var(--border); border-radius: 10px; padding: 12px 16px; min-width: 150px; }
  .stat .num { font-size: 1.4rem; font-weight: 700; color: var(--accent); }
  .stat .lbl { font-size: 0.76rem; color: var(--muted); }
</style>
</head>
<body>
<header>
  <div>
    <h1>The Frame — UHD 4K World Museum Art Mode</h1>
    <div class="subtitle" id="tvLine">Loading TV info...</div>
  </div>
  <div class="controls">
    <button class="primary" onclick="apiPost('/api/next')">Next Painting</button>
    <button onclick="apiPost('/api/artmode', {enabled: true})">Art Mode ON</button>
    <button onclick="apiPost('/api/artmode', {enabled: false})">Art Mode OFF</button>
    <label style="font-size:.82rem;color:var(--muted);display:flex;align-items:center;gap:6px;">
      Brightness
      <input type="range" min="0" max="10" value="1" id="brightSlider" onchange="apiPost('/api/brightness', {level: Number(this.value)})" />
    </label>
    <button id="fullHomeTvBtn" class="primary" onclick="apiPost('/api/sonos/toggle')">Full Home TV: OFF</button>
    <button onclick="apiPost('/api/acoustics/apply-cinema')">Great Room Cinema</button>
    <button onclick="window.open('https://' + location.hostname + ':8791/autotune', '_blank')">Continuous Auto-Tune (iPhone)</button>
    <button onclick="window.open('https://' + location.hostname + ':8791/listen', '_blank')">Listen to Movie (iPhone)</button>
    <button onclick="window.open('https://' + location.hostname + ':8791/calibrate', '_blank')">Couch Spatial Mapper (iPhone)</button>
    <button onclick="togglePanel('sonosPanel')">Sonos Atmos & Rooms</button>
    <button onclick="togglePanel('shieldPanel')">Spyware Shield</button>
  </div>
</header>
<div class="bar">
  <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
    <div class="tabs" id="moodTabs">
      <button class="active" onclick="setMood('all', this)">All</button>
      <button onclick="setMood('morning', this)">Morning</button>
      <button onclick="setMood('afternoon', this)">Afternoon</button>
      <button onclick="setMood('dusk', this)">Dusk</button>
    </div>
    <select id="movementSel" onchange="renderGrid()">
      <option value="all">All Movements</option>
    </select>
    <input id="searchBox" type="search" placeholder="Search artist or painting..." oninput="renderGrid()" style="background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px 12px;font-size:0.85rem;min-width:220px;" />
    <span class="pill" id="countPill">0 shown</span>
  </div>
  <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
    <span class="pill" id="pairPill">Checking pairing...</span>
    <span class="pill" id="sonosPill">Sonos: loading...</span>
    <span class="pill" id="shieldPill">DNS Shield: --</span>
  </div>
</div>
<main>
  <section class="shield-panel" id="sonosPanel">
    <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;margin-bottom:14px;">
      <strong>Sonos Dolby Atmos & Full-Home TV Toggle</strong>
      <div class="controls">
        <button class="primary" onclick="apiPost('/api/sonos/toggle', {enable:true})">Full Home TV: ON</button>
        <button onclick="apiPost('/api/sonos/toggle', {enable:false})">Full Home TV: OFF</button>
        <button onclick="apiPost('/api/sonos/optimize')">Optimize Atmos EQ</button>
        <button onclick="apiPost('/api/sonos/route', {preset:'arc_only', mode:'earc'})">Arc Ultra Solo (0ms Atmos)</button>
        <button onclick="apiPost('/api/sonos/route', {preset:'family_room', mode:'earc'})">Family Room Only</button>
        <button onclick="apiPost('/api/sonos/route', {preset:'whole_home', mode:'bluetooth'})">Bluetooth → Whole Home</button>
      </div>
    </div>
    <div class="grid" id="sonosGrid" style="grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px;margin-bottom:16px;"></div>
    <pre id="sonosGuide"></pre>
  </section>
  <section class="shield-panel" id="shieldPanel">
    <div class="stats-row" id="shieldStats"></div>
    <pre id="privacyGuide"></pre>
  </section>
  <div class="grid" id="grid"></div>
</main>
<div class="toast" id="toast"></div>
<script>
let allItems = [];
let currentSlug = null;
let activeMood = 'all';

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(el._t);
  el._t = setTimeout(() => el.style.display = 'none', 4000);
}

async function apiPost(url, body = {}) {
  toast('Sending command to The Frame...');
  try {
    const r = await fetch(url, { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || r.statusText);
    toast(data.message || 'Done');
    await refresh();
  } catch (e) {
    toast('Error: ' + e.message);
  }
}

function setMood(m, btn) {
  activeMood = m;
  document.querySelectorAll('#moodTabs button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  renderGrid();
}

function togglePanel(id) {
  document.getElementById(id).classList.toggle('open');
  if (id === 'sonosPanel') refreshSonos();
}

async function refreshSonos() {
  try {
    const r = await fetch('/api/sonos/status');
    const d = await r.json();
    const list = d.speakers || [];
    const active = Boolean(d.toggle_state?.full_home_tv_active);
    const btn = document.getElementById('fullHomeTvBtn');
    btn.textContent = active ? 'Full Home TV: ON (Tap to Stop)' : 'Full Home TV: OFF (Tap to Stream)';
    btn.style.background = active ? '#4ade80' : 'var(--accent)';
    document.getElementById('sonosPill').textContent = `Sonos: ${list.length} rooms · Full Home TV ${active ? 'ON' : 'OFF'}`;
    document.getElementById('sonosGuide').textContent = d.guide || '';
    document.getElementById('sonosGrid').innerHTML = list.map(s => {
      const badges = [
        s.has_hdmi_earc ? 'Dolby Atmos eARC' : '',
        s.has_bluetooth ? 'BT' : '',
        s.has_airplay2 ? 'AirPlay 2' : '',
        s.sub_bonded ? 'SUB BONDED' : '',
        s.is_playing_tv ? 'TV ACTIVE' : ''
      ].filter(Boolean).join(' · ');
      return `
        <div class="stat" style="display:flex;flex-direction:column;gap:6px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <strong>${s.room}</strong>
            <span class="lbl">${s.volume}%</span>
          </div>
          <div class="lbl">${s.model} (${s.ip})</div>
          <div class="lbl" style="color:var(--accent)">${badges}</div>
          <div class="lbl">EQ: Bass ${s.bass ?? 0 >= 0 ? '+' + (s.bass ?? 0) : s.bass} / Treble ${s.treble ?? 0 >= 0 ? '+' + (s.treble ?? 0) : s.treble} · Group: ${s.coordinator_room} (${s.group_members.length})</div>
          <input type="range" min="0" max="100" value="${s.volume}" onchange="apiPost('/api/sonos/volume', {room:'${s.room.replace(/'/g, "\\'")}', level:Number(this.value)})" />
        </div>`;
    }).join('');
  } catch (e) {
    document.getElementById('sonosPill').textContent = 'Sonos: offline';
  }
}

function renderGrid() {
  const grid = document.getElementById('grid');
  const mvSel = document.getElementById('movementSel')?.value || 'all';
  const q = (document.getElementById('searchBox')?.value || '').trim().toLowerCase();
  const filtered = allItems.filter(it => {
    if (activeMood !== 'all' && it.mood !== activeMood && it.mood !== 'any') return false;
    if (mvSel !== 'all' && (it.movement || 'Impressionism') !== mvSel) return false;
    if (q && !(`${it.title} ${it.artist} ${it.movement || ''} ${it.museum}`.toLowerCase().includes(q))) return false;
    return true;
  });
  const countEl = document.getElementById('countPill');
  if (countEl) countEl.textContent = `${filtered.length} of ${allItems.length} works`;
  grid.innerHTML = filtered.map(it => {
    const isCur = it.slug === currentSlug;
    return `
      <div class="card ${isCur ? 'active' : ''}">
        <img class="thumb" loading="lazy" src="/thumbs/${encodeURIComponent(it.slug)}.thumb.jpg" alt="${it.title}" />
        <div class="meta">
          <div class="title">${it.title}</div>
          <div class="artist">${it.artist}${it.year ? ' · ' + it.year : ''}</div>
          <div class="details">${it.movement ? it.movement + ' · ' : ''}${it.museum} · ${it.native_width.toLocaleString()}×${it.native_height.toLocaleString()} → 3840×2160</div>
          <div class="card-actions">
            <span class="pill">${it.mood}</span>
            <button class="primary" onclick="apiPost('/api/show', {slug: '${it.slug}'})">${isCur ? 'Showing Now' : 'Display on Frame'}</button>
          </div>
        </div>
      </div>`;
  }).join('');
}

async function refresh() {
  const r = await fetch('/api/overview');
  const d = await r.json();
  allItems = d.items || [];
  currentSlug = d.state?.current_slug || null;
  const sel = document.getElementById('movementSel');
  if (sel && sel.options.length <= 1 && allItems.length) {
    const mvs = [...new Set(allItems.map(it => it.movement || 'Impressionism'))].sort();
    for (const mv of mvs) {
      const opt = document.createElement('option');
      opt.value = mv;
      opt.textContent = mv;
      sel.appendChild(opt);
    }
  }
  document.getElementById('tvLine').textContent = `${d.config.tv_name} (${d.config.tv_model}) @ ${d.config.tv_ip} · ${allItems.length} UHD 4K scans · Current mood: ${d.current_mood}`;
  const pairPill = document.getElementById('pairPill');
  if (d.paired) {
    pairPill.textContent = 'TV Paired (Port 8002)';
    pairPill.className = 'pill ok';
  } else {
    pairPill.textContent = 'Not Paired — run `uv run frame-art pair`';
    pairPill.className = 'pill warn';
  }
  const s = d.dns_stats || {};
  document.getElementById('shieldPill').textContent = `Spyware Shield: ${s.blocked_queries || 0} blocked / ${d.blocked_domain_count} rules`;
  document.getElementById('shieldStats').innerHTML = `
    <div class="stat"><div class="num">${d.blocked_domain_count}</div><div class="lbl">Samsung Spyware Rules</div></div>
    <div class="stat"><div class="num">${s.blocked_queries || 0}</div><div class="lbl">Blocked Telemetry Queries</div></div>
    <div class="stat"><div class="num">${s.total_queries || 0}</div><div class="lbl">Total DNS Queries</div></div>
  `;
  document.getElementById('privacyGuide').textContent = d.privacy_guide || '';
  renderGrid();
}

refresh();
refreshSonos();
setInterval(refresh, 20000);
</script>
</body>
</html>
"""


CALIBRATE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
<title>Great Room Couch Spatial Mapper & Cinema Tuner</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0 auto; font-family:-apple-system,BlinkMacSystemFont,sans-serif; background:#0f1012; color:#eceae4; padding:18px; max-width:620px; }
  h1 { font-size:1.25rem; margin:0 0 6px; color:#d4a853; }
  p { color:#a09e96; font-size:0.88rem; line-height:1.45; margin:0 0 12px; }
  button { padding:13px 12px; font-size:0.92rem; font-weight:600; border-radius:10px; border:1px solid #303440; background:#1c1f27; color:#eceae4; cursor:pointer; }
  button.primary { width:100%; padding:15px; font-size:1.02rem; background:#d4a853; color:#111; border:none; margin:8px 0; }
  button.danger { background:#2a191b; border-color:#5c282d; color:#fca5a5; width:100%; margin-top:8px; }
  button:disabled { opacity:0.45; }
  .meter { height:10px; background:#1c1f26; border-radius:99px; overflow:hidden; margin:8px 0 14px; }
  .fill { height:100%; width:0%; background:linear-gradient(90deg,#4ade80,#d4a853,#f87171); transition:width 60ms linear; }
  .status { font-weight:600; font-size:0.96rem; margin:8px 0; min-height:24px; color:#fff; }
  .compass { display:none; background:#16181e; border:1px solid #2b2f3a; border-radius:14px; padding:14px; margin:12px 0; }
  .compass.open { display:block; }
  .tv-bar { text-align:center; font-size:0.78rem; letter-spacing:0.08em; color:#d4a853; border-bottom:3px solid #d4a853; padding-bottom:6px; margin-bottom:12px; }
  .row3 { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; margin-bottom:8px; }
  .row2 { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-bottom:8px; }
  .couch { text-align:center; font-size:0.8rem; color:#98968f; background:#111318; border:1px dashed #353945; border-radius:8px; padding:8px; margin:8px 0; }
  .card { background:#181a1f; border:1px solid #282b33; border-radius:12px; padding:12px 14px; margin-bottom:10px; font-size:0.84rem; }
  .card strong { color:#d4a853; }
  .ok { color:#4ade80; }
  .muted { color:#98968f; }
</style>
</head>
<body>
  <h1>Great Room Spatial Mapper &amp; Cinema Tuner</h1>
  <p>Sit on your Great Room couch holding your iPhone. We'll play a short <strong>TV dialogue + cinema sound</strong> clip through <strong>all 11 Sonos speakers</strong> one by one, listen to the room &amp; behind-TV acoustics, let you tap where you hear each speaker, and build your tailored Dolby Atmos / Spatial Cinema tune.</p>
  <button id="startBtn" class="primary" onclick="startSession()">Start Couch Spatial Mapping (All 11 Speakers)</button>
  <div class="status" id="status">Sit on the couch and tap Start.</div>
  <div class="meter"><div class="fill" id="vu"></div></div>

  <div class="compass" id="compass">
    <div id="curSpeaker" style="font-size:1.05rem;font-weight:700;margin-bottom:8px;"></div>
    <div class="tv-bar">65" FRAME TV (FRONT WALL)</div>
    <div class="row3">
      <button onclick="pickLoc('front_left')">Front Left</button>
      <button onclick="pickLoc('front_center')">Front Center (TV)</button>
      <button onclick="pickLoc('front_right')">Front Right</button>
    </div>
    <div class="row2">
      <button onclick="pickLoc('side_left')">Side Left</button>
      <button onclick="pickLoc('side_right')">Side Right</button>
    </div>
    <div class="couch">YOU ARE HERE (COUCH)</div>
    <div class="row3">
      <button onclick="pickLoc('rear_left')">Rear Left</button>
      <button onclick="pickLoc('rear_center_behind_couch')" style="border-color:#d4a853;">Behind Couch</button>
      <button onclick="pickLoc('rear_right')">Rear Right</button>
    </div>
    <div class="row2">
      <button onclick="pickLoc('open_adjacent')">Far / Open Room</button>
      <button onclick="replayCurrent()">Replay Sound</button>
    </div>
    <button class="danger" onclick="pickLoc('other_room')">Can't Hear / Another Room (Exclude)</button>
  </div>

  <div id="summary"></div>
  <div id="results"></div>
<script>
const sleep = ms => new Promise(r => setTimeout(r, ms));
let targets = [];
let idx = 0;
let audioCtx = null;
let micStream = null;
let recording = false;
let chunks = [];
let lastBuffer = null;
let lastPrevVol = null;
let busy = false;

async function startSession() {
  const btn = document.getElementById('startBtn');
  const status = document.getElementById('status');
  const vu = document.getElementById('vu');
  btn.disabled = true;
  document.getElementById('results').innerHTML = '';
  document.getElementById('summary').innerHTML = '';

  try {
    status.textContent = 'Requesting raw iPhone microphone...';
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 }
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    audioCtx = new AudioCtx({ sampleRate: 48000 });
    await audioCtx.resume();
    const src = audioCtx.createMediaStreamSource(micStream);
    const proc = audioCtx.createScriptProcessor(4096, 1, 1);
    proc.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < ch.length; i++) sum += ch[i] * ch[i];
      vu.style.width = Math.min(100, Math.round(Math.sqrt(sum / ch.length) * 600)) + '%';
      if (recording) chunks.push(new Float32Array(ch));
    };
    src.connect(proc);
    proc.connect(audioCtx.destination);

    const r = await fetch('/api/acoustics/targets');
    targets = (await r.json()).targets || [];
    if (!targets.length) throw new Error('No Sonos speakers discovered');
    idx = 0;
    document.getElementById('compass').classList.add('open');
    await playCurrent();
  } catch (e) {
    status.textContent = 'Error: ' + e.message;
    btn.disabled = false;
  }
}

async function playCurrent() {
  if (idx >= targets.length) return finishSession();
  busy = true;
  const sp = targets[idx];
  document.getElementById('curSpeaker').textContent = `[${idx+1}/${targets.length}] Current Sonos label: "${sp.room}" (${sp.model})`;
  document.getElementById('status').textContent = `Listening... playing TV dialogue clip on "${sp.room}"`;
  chunks = [];
  recording = true;
  await sleep(250);
  const p = await fetch('/api/acoustics/play', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ room: sp.room, volume: 38, mode: 'tv' })
  });
  const pd = await p.json();
  if (!p.ok) {
    document.getElementById('status').textContent = 'Playback error: ' + (pd.error || p.statusText);
    busy = false;
    return;
  }
  lastPrevVol = pd.prev_volume;
  await sleep(5900);
  recording = false;

  const totalLen = chunks.reduce((a, b) => a + b.length, 0);
  const merged = new Float32Array(totalLen);
  let off = 0;
  for (const c of chunks) { merged.set(c, off); off += c.length; }
  lastBuffer = merged.buffer;
  document.getElementById('status').textContent = `Tap where you heard "${sp.room}" from the couch:`;
  busy = false;
}

async function replayCurrent() {
  if (busy) return;
  await playCurrent();
}

async function pickLoc(loc) {
  if (busy || !lastBuffer) return;
  busy = true;
  const sp = targets[idx];
  document.getElementById('status').textContent = `Analyzing acoustics & saving "${sp.room}" as ${loc}...`;
  const sr = audioCtx ? audioCtx.sampleRate : 48000;
  const an = await fetch(`/api/acoustics/analyze?room=${encodeURIComponent(sp.room)}&sr=${sr}&prev_volume=${lastPrevVol}&location=${encodeURIComponent(loc)}&mode=tv`, {
    method: 'POST',
    headers: {'Content-Type': 'application/octet-stream'},
    body: lastBuffer
  });
  const d = await an.json();
  const tag = d.in_great_room ? '<span class="ok">IN GREAT ROOM</span>' : '<span class="muted">EXCLUDED</span>';
  document.getElementById('results').innerHTML += `
    <div class="card">
      <div><strong>${d.room}</strong> (${d.model}) → <strong>${d.location}</strong> · ${tag}</div>
      <div>SNR: ${d.snr_db} dB · SPL: ${d.spl_rel_db} dBFS · RT60: ${d.rt60_sec}s · Clarity C50: ${d.clarity_c50_db} dB</div>
      <div>EQ: Bass ${d.recommended_bass >= 0 ? '+' + d.recommended_bass : d.recommended_bass} / Treble ${d.recommended_treble >= 0 ? '+' + d.recommended_treble : d.recommended_treble}</div>
      <div class="muted">${(d.notes || []).join(' · ')}</div>
    </div>`;
  idx++;
  busy = false;
  await playCurrent();
}

async function finishSession() {
  document.getElementById('compass').classList.remove('open');
  document.getElementById('status').textContent = 'Building & applying your Great Room Spatial Cinema tune...';
  if (micStream) micStream.getTracks().forEach(t => t.stop());
  if (audioCtx) await audioCtx.close();
  document.getElementById('vu').style.width = '0%';

  const r = await fetch('/api/acoustics/apply-cinema', { method: 'POST' });
  const d = await r.json();
  if (r.ok && d.tune) {
    const t = d.tune;
    document.getElementById('status').textContent = 'Great Room Spatial Cinema Tune Applied!';
    document.getElementById('summary').innerHTML = `
      <div class="card" style="border-color:#4ade80;">
        <div><strong>Great Room Cinema Active (${t.great_room_speakers.length} speakers)</strong></div>
        <div style="margin:6px 0;">${t.great_room_speakers.map(s => `${s.room} [${s.location}] vol=${s.volume}% EQ=${s.bass}/${s.treble}`).join('<br/>')}</div>
        <div class="muted">Excluded out-of-room: ${(t.excluded_rooms || []).join(', ') || 'none'}</div>
        <div style="margin-top:8px;color:#d4a853;">${(t.bonding_advice || []).map(a => '• ' + a).join('<br/>')}</div>
      </div>`;
  } else {
    document.getElementById('status').textContent = 'Done mapping! ' + (d.error || '');
  }
  document.getElementById('startBtn').disabled = false;
}
</script>
</body>
</html>
"""


LISTEN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
<title>Live Movie Room Listener — Dolby Atmos Cinema Tuner</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0 auto; font-family:-apple-system,BlinkMacSystemFont,sans-serif; background:#0f1012; color:#eceae4; padding:20px; max-width:600px; }
  h1 { font-size:1.25rem; margin:0 0 8px; color:#d4a853; }
  p { color:#a09e96; font-size:0.9rem; line-height:1.45; }
  button { width:100%; padding:16px; font-size:1.05rem; font-weight:700; border-radius:12px; border:none; background:#d4a853; color:#111; cursor:pointer; margin:12px 0; }
  button:disabled { opacity:0.5; }
  .meter { height:12px; background:#1c1f26; border-radius:99px; overflow:hidden; margin:10px 0 16px; }
  .fill { height:100%; width:0%; background:linear-gradient(90deg,#4ade80,#d4a853,#f87171); transition:width 60ms linear; }
  .status { font-weight:600; min-height:24px; margin-bottom:10px; }
  .card { background:#181a1f; border:1px solid #282b33; border-radius:12px; padding:14px; font-size:0.86rem; line-height:1.5; }
  .card strong { color:#d4a853; }
</style>
</head>
<body>
  <h1>Live Movie Listener (Multi-Clip Theater Tuner)</h1>
  <p>Record a few different movie moments (dialogue, deep bass/action, orchestral score/spatial) from the couch. Each clip is archived separately so I can listen to all of them together and precision-master your Great Room.</p>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px;">
    <button style="margin:0;padding:11px;font-size:0.9rem;background:#1c1f27;color:#eceae4;border:1px solid #d4a853;" onclick="setLabel('dialogue', this)" id="tag_dialogue">Dialogue</button>
    <button style="margin:0;padding:11px;font-size:0.9rem;background:#1c1f27;color:#eceae4;border:1px solid #303440;" onclick="setLabel('action_bass', this)" id="tag_action_bass">Action / Bass</button>
    <button style="margin:0;padding:11px;font-size:0.9rem;background:#1c1f27;color:#eceae4;border:1px solid #303440;" onclick="setLabel('score_spatial', this)" id="tag_score_spatial">Score / Spatial</button>
    <button style="margin:0;padding:11px;font-size:0.9rem;background:#1c1f27;color:#eceae4;border:1px solid #303440;" onclick="setLabel('general', this)" id="tag_general">General Scene</button>
  </div>
  <button id="recBtn" onclick="captureMovie()">Record 12s Clip</button>
  <div class="status" id="status">Ready. Start your movie, then tap Record.</div>
  <div class="meter"><div class="fill" id="vu"></div></div>
  <div id="out"></div>
<script>
const sleep = ms => new Promise(r => setTimeout(r, ms));
let activeLabel = 'dialogue';
function setLabel(lbl, btn) {
  activeLabel = lbl;
  ['dialogue','action_bass','score_spatial','general'].forEach(k => {
    const el = document.getElementById('tag_' + k);
    if (el) el.style.borderColor = (k === lbl) ? '#d4a853' : '#303440';
  });
}
async function captureMovie() {
  const btn = document.getElementById('recBtn');
  const status = document.getElementById('status');
  const vu = document.getElementById('vu');
  const out = document.getElementById('out');
  btn.disabled = true;
  try {
    status.textContent = 'Opening raw iPhone microphone...';
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 }
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx({ sampleRate: 48000 });
    await ctx.resume();
    const sr = ctx.sampleRate;
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const chunks = [];
    proc.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      let s = 0;
      for (let i = 0; i < ch.length; i++) s += ch[i] * ch[i];
      vu.style.width = Math.min(100, Math.round(Math.sqrt(s / ch.length) * 600)) + '%';
      chunks.push(new Float32Array(ch));
    };
    src.connect(proc);
    proc.connect(ctx.destination);

    for (let sec = 12; sec > 0; sec--) {
      status.textContent = `Listening to your movie from the couch... ${sec}s remaining`;
      await sleep(1000);
    }

    stream.getTracks().forEach(t => t.stop());
    await ctx.close();
    vu.style.width = '0%';

    const total = chunks.reduce((a, b) => a + b.length, 0);
    const merged = new Float32Array(total);
    let off = 0;
    for (const c of chunks) { merged.set(c, off); off += c.length; }

    status.textContent = 'Uploading & analyzing real movie acoustics...';
    const r = await fetch(`/api/acoustics/movie-sample?sr=${sr}&label=${encodeURIComponent(activeLabel)}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/octet-stream'},
      body: merged.buffer
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Analysis failed');
    const b = d.cinema_bands_rel_1k_db;
    status.textContent = `Saved [${d.label}]! Record another clip or tell Antigravity "listen".`;
    out.innerHTML = `<div class="card" style="margin-bottom:10px;">
      <div><strong>Clip [${d.label}] — ${d.duration_sec}s</strong> (${d.rms_dbfs} dBFS RMS · ${d.crest_factor_db} dB dynamic range)</div>
      <div style="margin-top:6px;">
        Sub LFE (30–80Hz): <strong>${b.sub_lfe_30_80} dB</strong> · Punch (80–160Hz): <strong>${b.punch_80_160} dB</strong> · Mud (160–350Hz): <strong>${b.mud_160_350} dB</strong><br/>
        Voice Clarity (1.2–4kHz): <strong>${b.dialogue_clarity_1200_4000} dB</strong> · Sibilance (4–8kHz): <strong>${b.sibilance_4000_8000} dB</strong>
      </div>
    </div>` + out.innerHTML;
  } catch (e) {
    status.textContent = 'Error: ' + e.message;
  } finally {
    btn.disabled = false;
  }
}
</script>
</body>
</html>
"""


PWA_MANIFEST_JSON = """{
  "name": "Great Room Cinema RSI",
  "short_name": "Cinema RSI",
  "start_url": "/autotune",
  "display": "standalone",
  "background_color": "#0f1012",
  "theme_color": "#0f1012",
  "icons": [
    {
      "src": "/icon.svg",
      "sizes": "any",
      "type": "image/svg+xml",
      "purpose": "any maskable"
    }
  ]
}
"""

PWA_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="112" fill="#0f1012"/>
  <circle cx="256" cy="256" r="180" fill="none" stroke="#d4a853" stroke-width="20" opacity="0.28"/>
  <circle cx="256" cy="256" r="125" fill="none" stroke="#d4a853" stroke-width="22" opacity="0.62"/>
  <circle cx="256" cy="256" r="68" fill="#d4a853"/>
  <circle cx="256" cy="256" r="24" fill="#0f1012"/>
</svg>
"""


AUTOTUNE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<meta name="apple-mobile-web-app-title" content="Cinema RSI" />
<meta name="theme-color" content="#0f1012" />
<link rel="manifest" href="/manifest.webmanifest" />
<link rel="apple-touch-icon" href="/icon.svg" />
<title>Cinema RSI — Great Room Live Tuner</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0 auto; font-family:-apple-system,BlinkMacSystemFont,sans-serif; background:#0f1012; color:#eceae4; padding:max(18px, env(safe-area-inset-top)) 18px 24px; max-width:600px; }
  h1 { font-size:1.22rem; margin:0 0 6px; color:#d4a853; }
  p { color:#a09e96; font-size:0.86rem; line-height:1.45; margin:0 0 12px; }
  button { width:100%; padding:14px; font-size:1rem; font-weight:700; border-radius:12px; border:none; background:#d4a853; color:#111; cursor:pointer; margin:6px 0; }
  button.stop { background:#2a191b; color:#fca5a5; border:1px solid #5c282d; }
  button.secondary { background:#181a1f; color:#d5d3cc; border:1px solid #2e323d; font-size:0.86rem; padding:10px; font-weight:600; }
  .pills { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px; font-size:0.75rem; }
  .pill { padding:4px 9px; border-radius:99px; background:#181a1f; border:1px solid #2c303a; color:#a09e96; }
  .pill.ok { border-color:#265239; color:#4ade80; }
  .row3 { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; margin-bottom:8px; }
  .mode-btn { padding:10px; font-size:0.84rem; background:#1c1f27; color:#eceae4; border:1px solid #303440; border-radius:10px; }
  .mode-btn.active { border-color:#d4a853; color:#d4a853; }
  .badge { text-align:center; font-size:1.45rem; font-weight:800; letter-spacing:0.06em; padding:10px; border-radius:12px; background:#181a1f; border:1px solid #2c303a; margin:10px 0; color:#4ade80; }
  .meter { height:10px; background:#1c1f26; border-radius:99px; overflow:hidden; margin:8px 0 12px; }
  .fill { height:100%; width:0%; background:linear-gradient(90deg,#4ade80,#d4a853,#f87171); transition:width 60ms linear; }
  .zones { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-bottom:12px; }
  .zcard { background:#181a1f; border:1px solid #282b33; border-radius:10px; padding:10px; font-size:0.8rem; }
  .zval { font-size:1.2rem; font-weight:800; color:#d4a853; }
  .status { font-weight:600; text-align:center; margin-bottom:8px; font-size:0.88rem; color:#d5d3cc; }
  .card { background:#181a1f; border:1px solid #282b33; border-radius:10px; padding:9px 11px; margin-bottom:7px; font-size:0.8rem; line-height:1.4; }
  .opt-row { display:flex; align-items:center; justify-content:space-between; font-size:0.82rem; color:#a09e96; margin:4px 0 8px; }
</style>
</head>
<body>
  <h1>Great Room Cinema RSI</h1>
  <div class="pills">
    <span class="pill ok">24/7 TV Auto-Default Armed</span>
    <span class="pill" id="wakePill">Screen Wake Lock: Idle</span>
  </div>
  <p>Set iPhone face-up on the couch armrest or coffee table. Add to your iPhone Home Screen (Share → Add to Home Screen) for 1-tap Movie Mode.</p>
  <div class="row3">
    <button class="mode-btn" id="m_subtle" onclick="setIntensity('subtle')">Subtle</button>
    <button class="mode-btn active" id="m_cinema" onclick="setIntensity('cinema')">Cinema</button>
    <button class="mode-btn" id="m_imax" onclick="setIntensity('imax')">IMAX Wide</button>
  </div>
  <button id="toggleBtn" onclick="toggleLoop()">Start Live Cinema RSI</button>
  <div class="opt-row">
    <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
      <input type="checkbox" id="autoStartChk" onchange="saveAutoStart()" /> Auto-start when opened
    </label>
    <button class="secondary" style="width:auto;margin:0;padding:6px 10px;font-size:0.78rem;" onclick="restoreDefault()">Reset 7-Spk Default</button>
  </div>
  <div class="badge" id="sceneBadge">STANDBY</div>
  <div class="status" id="status">Tap Start to begin live acoustic tuning.</div>
  <div class="meter"><div class="fill" id="vu"></div></div>
  <div class="zones" id="zonesGrid"></div>
  <div id="log"></div>
<script>
const sleep = ms => new Promise(r => setTimeout(r, ms));
let running = false, intensity = 'cinema';
let stream = null, ctx = null, wakeLock = null;

async function acquireWakeLock() {
  const pill = document.getElementById('wakePill');
  if (!('wakeLock' in navigator)) { pill.textContent = 'Screen Wake Lock: N/A'; return; }
  try {
    wakeLock = await navigator.wakeLock.request('screen');
    pill.textContent = 'Screen Awake: ON';
    pill.classList.add('ok');
    wakeLock.addEventListener('release', () => {
      pill.textContent = 'Screen Wake Lock: Idle';
      pill.classList.remove('ok');
    });
  } catch {
    pill.textContent = 'Screen Wake Lock: Idle';
  }
}

document.addEventListener('visibilitychange', () => {
  if (running && document.visibilityState === 'visible') acquireWakeLock();
});

function setIntensity(m) {
  intensity = m;
  ['subtle','cinema','imax'].forEach(k => document.getElementById('m_' + k).classList.toggle('active', k === m));
}

function saveAutoStart() {
  try { localStorage.setItem('cinema_rsi_autostart', document.getElementById('autoStartChk').checked ? '1' : '0'); } catch {}
}

async function restoreDefault() {
  const status = document.getElementById('status');
  status.textContent = 'Restoring Front-Heavy 7-Speaker Theater Default...';
  try {
    const r = await fetch('/api/acoustics/apply-cinema', { method: 'POST' });
    const d = await r.json();
    status.textContent = r.ok ? 'Front-Heavy 7-Speaker Default Restored!' : ('Error: ' + (d.error || 'failed'));
  } catch (e) {
    status.textContent = 'Error: ' + e.message;
  }
}

async function toggleLoop() {
  if (running) { running = false; return; }
  const btn = document.getElementById('toggleBtn');
  const status = document.getElementById('status');
  const badge = document.getElementById('sceneBadge');
  const vu = document.getElementById('vu');
  const zgrid = document.getElementById('zonesGrid');
  const logEl = document.getElementById('log');

  running = true;
  btn.textContent = 'Stop Live Cinema RSI';
  btn.classList.add('stop');
  logEl.innerHTML = '';

  try {
    await acquireWakeLock();
    await fetch('/api/acoustics/dynamic-reset', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ intensity, dynamic_vol: true })
    });
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 }
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    ctx = new AudioCtx({ sampleRate: 48000 });
    await ctx.resume();
    const sr = ctx.sampleRate;
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    let chunks = [];
    proc.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      let s = 0;
      for (let i = 0; i < ch.length; i++) s += ch[i] * ch[i];
      vu.style.width = Math.min(100, Math.round(Math.sqrt(s / ch.length) * 600)) + '%';
      if (running) chunks.push(new Float32Array(ch));
    };
    src.connect(proc);
    proc.connect(ctx.destination);

    const labels = {
      'Family Room': 'Front 2x Five + Sub 4 (TV)',
      'Family Room 6': 'Mid-Front Era 300 Pair',
      'Family Room 3': 'Side Five',
      'Family Room 2': 'Rear Arc Ultra'
    };

    while (running) {
      chunks = [];
      for (let t = 0; t < 3 && running; t++) await sleep(1000);
      if (!running) break;

      const snap = chunks;
      chunks = [];
      const total = snap.reduce((a, b) => a + b.length, 0);
      const merged = new Float32Array(total);
      let off = 0;
      for (const c of snap) { merged.set(c, off); off += c.length; }

      let d;
      try {
        const r = await fetch(`/api/acoustics/dynamic-tick?sr=${sr}`, {
          method: 'POST',
          headers: {'Content-Type': 'application/octet-stream'},
          body: merged.buffer
        });
        d = await r.json();
        if (!r.ok) throw new Error(d.error || 'Tick failed');
      } catch (netErr) {
        status.textContent = 'Reconnecting (' + netErr.message + ')...';
        await sleep(1500);
        continue;
      }

      const sceneColors = { DIALOGUE: '#60a5fa', ACTION_LFE: '#f87171', SCORE_SPATIAL: '#d4a853', QUIET: '#98968f' };
      badge.textContent = d.scene.replace('_', ' ');
      badge.style.color = sceneColors[d.scene] || '#4ade80';

      if (d.skipped) {
        status.textContent = `Quiet/Paused (${d.rms_dbfs} dBFS) — holding steady`;
        continue;
      }

      const match = d.spectral?.convergence_pct ?? '--';
      const dynTxt = d.dyn_trim > 0 ? `+${d.dyn_trim} lift` : (d.dyn_trim < 0 ? `${d.dyn_trim} tame` : '0 level');
      status.textContent = `Tick #${d.ticks} · Dynamic Vol: ${dynTxt} · Spectral Match: ${match}% · ${d.rms_dbfs} dBFS`;

      const zones = d.zones || {};
      zgrid.innerHTML = Object.entries(labels).map(([k, lbl]) => {
        const z = zones[k];
        if (!z) return '';
        return `<div class="zcard">
          <div>${lbl}</div>
          <div class="zval">Vol ${z.vol}%</div>
          <div style="color:#98968f;">Bass ${z.bass>=0?'+'+z.bass:z.bass} · Treb ${z.treble>=0?'+'+z.treble:z.treble}${z.sub_gain!=null?' · Sub '+(z.sub_gain>=0?'+'+z.sub_gain:z.sub_gain):''}</div>
        </div>`;
      }).join('');

      const eqDeltas = d.spectral?.deltas || {};
      const eqTxt = Object.keys(eqDeltas).length ? ' · EQ RSI: ' + Object.entries(eqDeltas).map(([k,v])=>`${k}${v>0?'+':''}${v}`).join(', ') : '';
      logEl.innerHTML = (`<div class="card"><strong>[${d.ts}] ${d.scene}</strong> · DynVol ${dynTxt} · LFE ${d.bands.sub_lfe_30_80}dB · Clarity ${d.bands.dialogue_clarity_1200_4000}dB${eqTxt}</div>` + logEl.innerHTML).slice(0, 2600);
    }
  } catch (e) {
    status.textContent = 'Tap Start to grant mic access (' + e.message + ')';
  } finally {
    running = false;
    if (stream) stream.getTracks().forEach(t => t.stop());
    if (ctx) await ctx.close();
    if (wakeLock) { try { await wakeLock.release(); } catch {} }
    vu.style.width = '0%';
    badge.textContent = 'LOCKED';
    btn.textContent = 'Start Live Cinema RSI';
    btn.classList.remove('stop');
  }
}

window.addEventListener('load', () => {
  let auto = true;
  try {
    const saved = localStorage.getItem('cinema_rsi_autostart');
    if (saved !== null) auto = saved === '1';
  } catch {}
  document.getElementById('autoStartChk').checked = auto;
  if (auto) toggleLoop();
});
</script>
</body>
</html>
"""


def build_web_app(
    cfg: FrameConfig,
    enable_rotation: bool = False,
    enable_sonos_sync: bool = False,
) -> web.Application:
    app = web.Application()
    ctrl = FrameTVController(cfg)

    async def index(_req: web.Request) -> web.Response:
        return web.Response(text=HTML_PAGE, content_type="text/html")

    async def overview(_req: web.Request) -> web.Response:
        manifest = load_manifest()
        return web.json_response(
            {
                "config": {
                    "tv_ip": cfg.tv_ip,
                    "tv_name": cfg.tv_name,
                    "tv_model": cfg.tv_model,
                    "rotation_minutes": cfg.rotation_minutes,
                    "matte": cfg.matte,
                },
                "paired": ctrl.has_token(),
                "state": ctrl.load_state(),
                "current_mood": current_mood_for_hour(),
                "items": manifest.get("items", []),
                "dns_stats": load_dns_shield_stats(),
                "blocked_domain_count": len(SAMSUNG_SPYWARE_SUFFIXES),
                "privacy_guide": privacy_lockdown_guide(cfg),
            }
        )

    async def api_show(req: web.Request) -> web.Response:
        body = await req.json()
        slug = body.get("slug")
        matte = body.get("matte")
        if not slug:
            return web.json_response({"error": "Missing slug"}, status=400)
        try:
            res = await show_artwork_by_slug(cfg, slug, matte=matte)
            return web.json_response({"message": f"Displayed '{res['title']}' on The Frame!", "artwork": res})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_next(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        mood = body.get("mood")
        try:
            res = await show_next_artwork(cfg, mood=mood)
            return web.json_response({"message": f"Now showing '{res['title']}' ({res['artist']})", "artwork": res})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_artmode(req: web.Request) -> web.Response:
        body = await req.json()
        enabled = bool(body.get("enabled", True))
        try:
            ok = await ctrl.set_art_mode(enabled)
            return web.json_response({"message": f"Art Mode {'ON' if enabled else 'OFF'} (ack={ok})"})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_brightness(req: web.Request) -> web.Response:
        body = await req.json()
        level = int(body.get("level", 5))
        try:
            await ctrl.set_brightness(level)
            return web.json_response({"message": f"Art Mode brightness set to {level}/10"})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def serve_thumb(req: web.Request) -> web.StreamResponse:
        name = Path(req.match_info["name"]).name
        p = GALLERY_DIR / name
        if not p.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(p)

    async def calibrate_page(_req: web.Request) -> web.Response:
        return web.Response(text=CALIBRATE_HTML, content_type="text/html")

    def _serve_wav_bytes(req: web.Request, wav_bytes: bytes) -> web.Response:
        total = len(wav_bytes)
        if req.method == "HEAD":
            return web.Response(
                status=200,
                headers={"Content-Type": "audio/wav", "Accept-Ranges": "bytes", "Content-Length": str(total)},
            )
        rng = req.headers.get("Range")
        start, end, status = 0, total - 1, 200
        if rng and rng.startswith("bytes="):
            parts = rng.replace("bytes=", "").split(",")[0].strip().split("-")
            if parts[0]:
                start = int(parts[0])
            if len(parts) > 1 and parts[1]:
                end = min(int(parts[1]), total - 1)
            status = 206
        chunk = wav_bytes[start : end + 1]
        hdrs = {"Content-Type": "audio/wav", "Accept-Ranges": "bytes"}
        if status == 206:
            hdrs["Content-Range"] = f"bytes {start}-{end}/{total}"
        return web.Response(status=status, body=chunk, headers=hdrs)

    async def api_acoustics_sweep(req: web.Request) -> web.Response:
        _, _, wav_bytes = get_cached_sweep_assets()
        return _serve_wav_bytes(req, wav_bytes)

    async def api_acoustics_tv_probe(req: web.Request) -> web.Response:
        _, wav_bytes = await asyncio.to_thread(get_cached_tv_probe)
        return _serve_wav_bytes(req, wav_bytes)

    async def api_acoustics_targets(_req: web.Request) -> web.Response:
        targets = await asyncio.to_thread(list_all_sonos_targets)
        return web.json_response({"targets": targets, "spatial_map": load_spatial_map()})

    async def api_acoustics_play(req: web.Request) -> web.Response:
        body = await req.json()
        room = body.get("room")
        volume = int(body.get("volume", 38))
        mode = body.get("mode", "tv")
        if not room:
            return web.json_response({"error": "Missing room"}, status=400)
        lan_ip = get_local_lan_ip()
        fname = "tv_probe.wav" if mode == "tv" else "sweep.wav"
        wav_url = f"http://{lan_ip}:{cfg.web_port}/api/acoustics/{fname}"
        try:
            res = await asyncio.to_thread(trigger_single_speaker_sweep, room, wav_url, volume)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_acoustics_analyze(req: web.Request) -> web.Response:
        room = req.query.get("room", "")
        sr = int(req.query.get("sr", "48000"))
        location = req.query.get("location")
        mode = req.query.get("mode", "tv")
        prev_vol_s = req.query.get("prev_volume")
        prev_vol = int(prev_vol_s) if prev_vol_s and prev_vol_s.isdigit() else None
        raw = await req.read()
        try:
            res = await asyncio.to_thread(
                analyze_and_apply_browser_pcm, room, raw, sr, prev_vol, True, location, mode
            )
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def autotune_page(_req: web.Request) -> web.Response:
        return web.Response(text=AUTOTUNE_HTML, content_type="text/html")

    async def api_acoustics_autotune_reset(_req: web.Request) -> web.Response:
        get_autotuner().reset()
        return web.json_response({"ok": True})

    async def api_acoustics_autotune_tick(req: web.Request) -> web.Response:
        sr = int(req.query.get("sr", "48000"))
        raw = await req.read()
        try:
            # Seamlessly upgrade existing open iPhone listener to Dynamic Multi-Zone Surround + Dynamic Volume + Spectral RSI
            res = await asyncio.to_thread(get_dynamic_rsi().process_tick, raw, sr)
            spec = res.get("spectral") or {}
            errs = spec.get("errors_db") or {"mud": 0.0, "lfe": 0.0, "clarity": 0.0, "sibilance": 0.0}
            merged_deltas = dict(spec.get("deltas") or {})
            if res.get("dyn_trim"):
                merged_deltas["dyn_vol"] = res["dyn_trim"]
            if not res.get("skipped"):
                merged_deltas[f"scene:{res.get('scene', 'CINEMA')}"] = 1
            return web.json_response(
                {
                    **res,
                    "reason": f"Quiet/paused ({res.get('rms_dbfs')} dBFS)",
                    "convergence_pct": spec.get("convergence_pct", 85),
                    "errors_db": errs,
                    "deltas": merged_deltas,
                    "locked": False,  # Keep dynamic surround & dynamic volume running continuously
                }
            )
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_acoustics_dynamic_reset(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        get_dynamic_rsi().reset(
            intensity=body.get("intensity", "cinema"),
            dynamic_vol=bool(body.get("dynamic_vol", True)),
        )
        return web.json_response({"ok": True})

    async def api_acoustics_dynamic_tick(req: web.Request) -> web.Response:
        sr = int(req.query.get("sr", "48000"))
        raw = await req.read()
        try:
            res = await asyncio.to_thread(get_dynamic_rsi().process_tick, raw, sr)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def listen_page(_req: web.Request) -> web.Response:
        return web.Response(text=LISTEN_HTML, content_type="text/html")

    async def api_acoustics_movie_sample(req: web.Request) -> web.Response:
        sr = int(req.query.get("sr", "48000"))
        label = req.query.get("label", "scene")
        raw = await req.read()
        try:
            res = await asyncio.to_thread(analyze_live_movie_sample, raw, sr, label)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_acoustics_apply_cinema(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        front_vol = int(body.get("front_vol", 36))
        arc_vol = int(body.get("arc_vol", 12))
        try:
            tune = await asyncio.to_thread(apply_theater_master_tune, front_vol, arc_vol)
            get_dynamic_rsi().reset()
            return web.json_response(
                {
                    "message": f"Front-Heavy 7-Speaker Theater Default active ({len(tune['verified_group'])} zones)!",
                    "tune": tune,
                }
            )
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_acoustics_finish(_req: web.Request) -> web.Response:
        try:
            res = await asyncio.to_thread(route_tv_audio, cfg.sonos_anchor_room, "arc_only", "earc")
            return web.json_response({"ok": True, "restored": res})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    async def api_sonos_status(_req: web.Request) -> web.Response:
        speakers = await asyncio.to_thread(sonos_topology_as_dicts, 2.5)
        return web.json_response(
            {
                "speakers": speakers,
                "toggle_state": load_sonos_toggle_state(),
                "guide": wireless_zero_lag_guide(cfg),
            }
        )

    async def api_sonos_toggle(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        enable = body.get("enable")
        mode = body.get("mode")
        try:
            res = await asyncio.to_thread(toggle_full_home_tv, cfg, enable, mode)
            msg = (
                f"Full Home TV ON: streaming to {res['total_active_rooms']} Sonos rooms from {res['anchor']}"
                if res["active"]
                else f"Full Home TV OFF: ungrouped {len(res.get('ungrouped_rooms', []))} rooms"
            )
            return web.json_response({"message": msg, "result": res})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_sonos_optimize(_req: web.Request) -> web.Response:
        try:
            res = await asyncio.to_thread(optimize_sonos_atmos_sound, cfg.sonos_anchor_room)
            return web.json_response(
                {
                    "message": f"Optimized Atmos/EQ across {res['optimized_count']} Sonos rooms!",
                    "result": res,
                }
            )
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_sonos_route(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        preset = body.get("preset", cfg.sonos_tv_preset)
        mode = body.get("mode", cfg.sonos_audio_mode)
        anchor = body.get("anchor", cfg.sonos_anchor_room)
        rooms = body.get("rooms")
        try:
            res = await asyncio.to_thread(route_tv_audio, anchor, preset, mode, rooms)
            return web.json_response(
                {"message": f"Sonos routed ({mode}): {res['anchor']} + {len(res['joined_rooms'])} rooms", "result": res}
            )
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_sonos_ungroup(_req: web.Request) -> web.Response:
        try:
            done = await asyncio.to_thread(ungroup_sonos_rooms)
            return web.json_response({"message": f"Ungrouped {len(done)} Sonos rooms", "rooms": done})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def api_sonos_volume(req: web.Request) -> web.Response:
        body = await req.json()
        room = body.get("room")
        level = int(body.get("level", 20))
        all_rooms = bool(body.get("all", False))
        try:
            res = await asyncio.to_thread(set_sonos_volume, level, room, all_rooms)
            return web.json_response({"message": f"Sonos volume set to {level}%", "updated": res})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def pwa_manifest(_req: web.Request) -> web.Response:
        return web.Response(text=PWA_MANIFEST_JSON, content_type="application/manifest+json")

    async def pwa_icon(_req: web.Request) -> web.Response:
        return web.Response(text=PWA_ICON_SVG, content_type="image/svg+xml")

    app.router.add_get("/", index)
    app.router.add_get("/manifest.webmanifest", pwa_manifest)
    app.router.add_get("/icon.svg", pwa_icon)
    app.router.add_get("/calibrate", calibrate_page)
    app.router.add_get("/listen", listen_page)
    app.router.add_get("/autotune", autotune_page)
    app.router.add_get("/api/overview", overview)
    app.router.add_post("/api/show", api_show)
    app.router.add_post("/api/next", api_next)
    app.router.add_post("/api/artmode", api_artmode)
    app.router.add_post("/api/brightness", api_brightness)
    app.router.add_get("/api/sonos/status", api_sonos_status)
    app.router.add_post("/api/sonos/toggle", api_sonos_toggle)
    app.router.add_post("/api/sonos/optimize", api_sonos_optimize)
    app.router.add_post("/api/sonos/route", api_sonos_route)
    app.router.add_post("/api/sonos/ungroup", api_sonos_ungroup)
    app.router.add_post("/api/sonos/volume", api_sonos_volume)
    app.router.add_get("/api/acoustics/sweep.wav", api_acoustics_sweep)
    app.router.add_get("/api/acoustics/tv_probe.wav", api_acoustics_tv_probe)
    app.router.add_get("/api/acoustics/targets", api_acoustics_targets)
    app.router.add_post("/api/acoustics/play", api_acoustics_play)
    app.router.add_post("/api/acoustics/analyze", api_acoustics_analyze)
    app.router.add_post("/api/acoustics/movie-sample", api_acoustics_movie_sample)
    app.router.add_post("/api/acoustics/autotune-reset", api_acoustics_autotune_reset)
    app.router.add_post("/api/acoustics/autotune-tick", api_acoustics_autotune_tick)
    app.router.add_post("/api/acoustics/dynamic-reset", api_acoustics_dynamic_reset)
    app.router.add_post("/api/acoustics/dynamic-tick", api_acoustics_dynamic_tick)
    app.router.add_post("/api/acoustics/apply-cinema", api_acoustics_apply_cinema)
    app.router.add_post("/api/acoustics/finish", api_acoustics_finish)
    app.router.add_get("/thumbs/{name}", serve_thumb)

    stop_ev = asyncio.Event()

    async def _start_bg(a: web.Application) -> None:
        tasks = [asyncio.create_task(run_tv_wake_watcher_loop(stop_event=stop_ev))]
        if enable_rotation:
            tasks.append(asyncio.create_task(run_rotation_loop(cfg, stop_event=stop_ev)))
        if enable_sonos_sync:
            tasks.append(asyncio.create_task(watch_tv_audio_sync(cfg, stop_event=stop_ev)))
        a["bg_tasks"] = tasks

    async def _stop_bg(a: web.Application) -> None:
        stop_ev.set()
        for t in a.get("bg_tasks", []):
            t.cancel()

    app.on_startup.append(_start_bg)
    app.on_cleanup.append(_stop_bg)

    return app


def run_web_server(
    cfg: FrameConfig,
    port: int | None = None,
    enable_rotation: bool = False,
    enable_sonos_sync: bool = False,
) -> None:
    p = port or cfg.web_port
    cfg.web_port = p
    https_port = p + 1
    lan_ip = get_local_lan_ip()
    cert_path = DATA_DIR / "certs" / "cert.pem"
    key_path = DATA_DIR / "certs" / "key.pem"

    async def _serve() -> None:
        app = build_web_app(cfg, enable_rotation=enable_rotation, enable_sonos_sync=enable_sonos_sync)
        # Allow up to 8MB PCM uploads for browser acoustic sweeps
        app._client_max_size = 10 * 1024 * 1024
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, cfg.web_host, p).start()
        print(f"Frame Art Web Gallery listening on http://{lan_ip}:{p} (and http://127.0.0.1:{p})", flush=True)
        if cert_path.exists() and key_path.exists():
            ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ssl_ctx.load_cert_chain(str(cert_path), str(key_path))
            await web.TCPSite(runner, cfg.web_host, https_port, ssl_context=ssl_ctx).start()
            print(f"iPhone Great Room Calibrator (HTTPS) listening on https://{lan_ip}:{https_port}/calibrate", flush=True)
        if enable_rotation:
            print(f"Custom Art Mode rotation enabled (every {cfg.rotation_minutes} min)", flush=True)
        if enable_sonos_sync:
            print(f"Automatic Frame TV <-> Sonos whole-home audio sync enabled ({cfg.sonos_tv_preset})", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    asyncio.run(_serve())
