/* TikTok Live Recorder — Studio UI */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  accounts: [],
  settings: {},
  stats: { per_account: {}, total_seconds: 0, total_sessions: 0 },
  recordings: [],
  logs: [],
  jobs: {},
  page: "studio",
  hero: null,
  heroToken: 0,
  heroNeedsResume: false,
  quality: 0,
  player: null,
  hls: null,
  view: (() => { try { return localStorage.getItem("tk.view") || "hero"; } catch (_) { return "hero"; } })(),
  gridPlayers: {},
  // Names (lowercased) currently being resolved by quick-add, and accounts
  // that resolved offline but stay queued in Multiview as placeholder tiles.
  pendingAdds: new Set(),
  queuedAdds: new Set(),
  // In-flight quick-add requests keyed by normalized username. Cancelling a
  // resolving tile aborts its controller and drops the token so the late
  // response (or AbortError) can no longer add the account or show a toast.
  addControllers: new Map(),
  recordingBusy: false,
  audioEnabled: false,
  audioVolume: 1,
  selectedRecordings: new Set(),
  recordingsToken: 0,
  thumbnailCache: new Map(),
  playerMeta: null,
  filmstripURL: null,
  scrubRAF: 0,
  scrubToken: 0,
  scrubSeeking: false,
  seekQueue: Promise.resolve(),
  lastHoverTime: -1,
  zoom: {
    scale: 1, x: 0, y: 0,
    dragging: false, lastX: 0, lastY: 0,
    pointers: new Map(), pinch: null,
    badgeTimer: 0,
  },
};

/* ------------------------------------------------------------------ utils */
const fmtNum = (n) => (n == null ? "—" : Number(n).toLocaleString());
const fmtBytes = (b) => {
  b = Number(b || 0);
  if (b < 1024) return `${b} B`;
  const u = ["KB", "MB", "GB", "TB"];
  let i = -1;
  do { b /= 1024; i++; } while (b >= 1024 && i < u.length - 1);
  return `${b.toFixed(b < 10 ? 2 : 1)} ${u[i]}`;
};
const fmtDur = (s) => {
  s = Math.max(0, Math.floor(Number(s) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const pad = (x) => String(x).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
};
const fmtHours = (s) => {
  s = Number(s || 0);
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${(s / 60).toFixed(1)}m`;
  return `${(s / 3600).toFixed(1)}h`;
};
const ago = (ts) => {
  if (!ts) return "never";
  const d = Date.now() / 1000 - ts;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const initial = (name) => (name || "?").replace(/^@/, "").slice(0, 1).toUpperCase();
// The server keys accounts by lowercase username; keep grid bookkeeping in
// the same form so a pasted "@Name" and a returned "name" are the same tile.
const userKey = (name) => String(name ?? "").replace(/^@/, "").trim().toLowerCase();
const findAccount = (name) => {
  const key = userKey(name);
  return state.accounts.find((a) => userKey(a.username) === key) || null;
};
function upsertAccount(acc) {
  if (!acc || !acc.username) return null;
  const key = userKey(acc.username);
  const i = state.accounts.findIndex((a) => userKey(a.username) === key);
  if (i >= 0) state.accounts[i] = acc;
  else state.accounts.push(acc);
  return acc;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = {};
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function toast(msg, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(4px)";
    el.style.transition = "all .2s ease";
    setTimeout(() => el.remove(), 220);
  }, 3200);
}

let audioCtx = null;
function playBeep(kind = "info") {
  if (state.settings.notify_sound === false) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    audioCtx = audioCtx || new AC();
    if (audioCtx.state === "suspended") audioCtx.resume();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.value = kind === "error" ? 330 : kind === "live" ? 880 : 660;
    const now = audioCtx.currentTime;
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.12, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.28);
    osc.connect(gain); gain.connect(audioCtx.destination);
    osc.start(now); osc.stop(now + 0.3);
  } catch (_) {}
}

/* ------------------------------------------------------------ record state */
/* The server is the source of truth: a job only counts as "recording" while it
   is actually capturing. stopping/converting are winding-down states. */
function recStatus(acc) {
  if (!acc) return "idle";
  const status = acc.job_status || "idle";
  if (status !== "idle") return status;
  return acc.recording ? "recording" : "idle";
}
function isRecording(acc) {
  const s = recStatus(acc);
  return s === "starting" || s === "recording";
}
function isBusy(acc) {
  const s = recStatus(acc);
  return s === "stopping" || s === "converting";
}
function recButtonText(acc) {
  const s = recStatus(acc);
  if (s === "stopping") return "Stopping…";
  if (s === "converting") return "Converting…";
  return isRecording(acc) ? "Stop" : "Record";
}

/* ------------------------------------------------------------- navigation */
const PAGE_META = {
  studio: ["Studio", "Live preview and multi-account recording"],
  accounts: ["Accounts", "Track, reorder and auto-record creators"],
  cookies: ["Cookies", "Manage local TikTok cookie profiles securely"],
  recordings: ["Recordings", "Every finished MP4 on this machine"],
  stats: ["Stats", "Viewer trends and recorded time"],
  activity: ["Activity", "Live event log for checks, recordings and errors"],
  settings: ["Settings", "Recording, automation and network"],
};

function go(page) {
  state.page = page;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${page}`));
  const [title, sub] = PAGE_META[page] || ["", ""];
  $("#pageTitle").textContent = title;
  $("#pageSub").textContent = sub;
  if (page === "recordings") loadRecordings();
  if (page === "cookies") loadCookieProfiles();
  if (page === "stats") { renderStats(); loadRequestStats(); }
  if (page === "activity") renderLogs();
  if (page !== "studio") {
    // Stop burning bandwidth while the studio is not visible: tear the hero
    // stream down fully and remember it so it can reconnect on return.
    if (state.hero) state.heroNeedsResume = true;
    destroyPlayer();
    destroyGridPlayers();
    // Hidden <video autoplay> tiles must not linger and keep streaming after
    // an SSE update rebuilds the strip on another page.
    gridSignature = "";
    const strip = $("#strip");
    if (strip) { strip.innerHTML = ""; strip.classList.remove("grid-mode"); }
  } else if (state.view === "hero") {
    // Only the hero view may resume the hero; grid mode keeps it paused.
    if (state.heroNeedsResume || (state.hero && !heroStreamActive() && currentHero()?.live)) {
      resumeHero();
    } else if (state.hero) {
      try { $("#hero").play().catch(() => {}); } catch (_) {}
    }
  } else {
    // Grid mode: hero stays down, tiles are rendered only while visible.
    gridSignature = "";
    renderStrip();
  }
}

// Returning to the hero view (or the Studio tab) reconnects a hero whose
// player was destroyed when Multiview was entered or the page was left.
function resumeHero() {
  state.heroNeedsResume = false;
  const acc = currentHero();
  if (!acc || !acc.live) return;
  playHero(acc, state.quality, true);
}

// SSE updates must not create (or recreate) autoplaying grid tiles while the
// Studio is hidden — those players would stream audio/video in the background.
function studioVisible() {
  return state.page === "studio" && !document.hidden;
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden || state.page !== "studio") return;
  if (state.view === "grid") {
    gridSignature = "";
    renderStrip();
  } else if (state.hero) {
    if (state.heroNeedsResume || (!heroStreamActive() && currentHero()?.live)) resumeHero();
  }
});

/* ------------------------------------------------------------------ player */
function destroyPlayer() {
  state.heroToken++;  // invalidate any preview request still in flight
  try { if (state.player) { state.player.pause(); state.player.unload(); state.player.detachMediaElement(); state.player.destroy(); } } catch (_) {}
  try { if (state.hls) { state.hls.destroy(); } } catch (_) {}
  state.player = null;
  state.hls = null;
  const v = $("#hero");
  try { v.pause(); v.removeAttribute("src"); v.load(); } catch (_) {}
  $("#heroStage").classList.remove("playing", "portrait");
}

function startFlv(url) {
  const v = $("#hero");
  v.muted = !state.audioEnabled;
  v.volume = state.audioVolume;
  const player = mpegts.createPlayer(
    { type: "flv", isLive: true, url },
    {
      enableStashBuffer: false,
      stashInitialSize: 128,
      liveBufferLatencyChasing: true,
      liveBufferLatencyMaxLatency: 3.0,
      liveBufferLatencyMinRemain: 0.4,
      lazyLoad: false,
      autoCleanupSourceBuffer: true,
    }
  );
  state.player = player;
  player.attachMediaElement(v);
  player.load();
  const p = player.play();
  if (p && p.catch) p.catch(() => {});
  player.on(mpegts.Events.ERROR, (type, detail) => {
    if (type === mpegts.ErrorTypes.NETWORK_ERROR) {
      $("#heroHint").textContent = "Stream error · retrying…";
      setTimeout(() => {
        if (state.player !== player) return;
        destroyPlayer();  // detach the old loader before creating a new one
        startFlv(url);
      }, 2500);
    }
  });
}

function startHls(url) {
  const v = $("#hero");
  v.muted = !state.audioEnabled;
  v.volume = state.audioVolume;
  if (window.Hls && Hls.isSupported()) {
    const hls = new Hls({ lowLatencyMode: true, backBufferLength: 30, maxBufferLength: 12 });
    state.hls = hls;
    hls.loadSource(url);
    hls.attachMedia(v);
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      const p = v.play();
      if (p && p.catch) p.catch(() => {});
    });
    hls.on(Hls.Events.ERROR, (_e, data) => {
      if (data.fatal) {
        $("#heroHint").textContent = "HLS error · retrying…";
        setTimeout(() => { if (state.hls === hls) { destroyPlayer(); playHero(state.hero, state.quality, true); } }, 2500);
      }
    });
  } else {
    v.src = url;
    const p = v.play();
    if (p && p.catch) p.catch(() => {});
  }
}

// FLV stores its player in state.player, HLS in state.hls (or on the <video>
// itself for native HLS). Checking only state.player restarts HLS on every
// account broadcast.
function heroStreamActive() {
  return !!(state.player || state.hls || $("#hero")?.currentSrc);
}

async function playHero(acc, quality = 0, force = false) {
  if (!acc) return;
  if (!force && state.hero && state.hero.username === acc.username && heroStreamActive()) return;
  state.hero = acc;
  state.quality = quality;
  destroyPlayer();  // bumps heroToken, invalidating earlier requests
  const gen = state.heroToken;
  renderHero();
  renderStrip();
  $("#heroSpinner").classList.add("on");
  $("#heroHint").textContent = "Connecting…";
  try {
    const res = await api(`/api/preview/${encodeURIComponent(acc.username)}?q=${quality}`);
    // A newer tile/quality click (or a stop) superseded this request.
    if (gen !== state.heroToken) return;
    if (res.error) throw new Error(res.error);
    if (res.mode === "flv") startFlv(res.url);
    else startHls(res.url);
    $("#heroHint").textContent = `${res.quality || "Auto"} · ${res.mode.toUpperCase()} · ${state.audioEnabled ? "audio on" : "muted"}`;
    if (res.qualities) renderQualities(res.qualities, quality);
  } catch (e) {
    if (gen !== state.heroToken) return;
    $("#heroSpinner").classList.remove("on");
    $("#heroHint").textContent = "No playable stream";
    toast(`Preview: ${e.message}`, "warn");
  }
}

function renderQualities(list, selected = 0) {
  const sel = $("#quality");
  sel.innerHTML = "";
  (list || []).forEach((q, i) => {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = `${q.label || `Stream ${i + 1}`} · ${(q.format || "").toUpperCase()}`;
    if (i === selected) opt.selected = true;
    sel.appendChild(opt);
  });
  if (!list || !list.length) {
    sel.innerHTML = '<option value="0">Auto</option>';
  }
  const label = sel.selectedOptions[0]?.textContent?.split(" · ")[0];
  if (label) $("#ovQuality").textContent = label;
}

function fitHeroStage() {
  const v = $("#hero");
  const stage = $("#heroStage");
  if (!v.videoWidth || !v.videoHeight) return;
  stage.classList.toggle("portrait", v.videoHeight > v.videoWidth * 1.05);
}

$("#hero").addEventListener("loadedmetadata", () => fitHeroStage());
$("#hero").addEventListener("playing", () => {
  $("#heroStage").classList.add("playing");
  $("#heroSpinner").classList.remove("on");
  fitHeroStage();
});
$("#hero").addEventListener("waiting", () => $("#heroSpinner").classList.add("on"));
$("#hero").addEventListener("error", () => $("#heroSpinner").classList.remove("on"));

/* ------------------------------------------------------------------- hero */
function currentHero() {
  if (!state.hero) return null;
  return state.accounts.find((a) => a.username === state.hero.username) || state.hero;
}

// An SSE check can take the hero account offline (or remove it) while its
// stream is still attached to #hero. Drop the player so the video stops
// rendering stale frames behind the OFFLINE pill, but keep the selection so
// resumeHero()/the live reconnect guard can bring it back when it goes live.
function pruneHeroStream() {
  if (!state.hero) return false;
  const acc = state.accounts.find((a) => a.username === state.hero.username);
  if (acc && acc.live) return false;
  destroyPlayer();
  state.heroNeedsResume = true;
  renderHero();
  return true;
}

function renderHero() {
  const acc = currentHero();
  const pill = $("#heroPill");
  const stage = $("#heroStage");
  const ambient = acc ? (acc.cover || acc.avatar || "") : "";
  if (ambient) {
    stage.style.setProperty("--ambient", `url(${JSON.stringify(ambient)})`);
    stage.classList.add("has-ambient");
  } else {
    stage.style.removeProperty("--ambient");
    stage.classList.remove("has-ambient");
  }
  if (!acc) {
    $("#heroName").textContent = "No stream selected";
    $("#heroSub").textContent = "Add an account and check if they are live";
    pill.textContent = "OFFLINE";
    pill.classList.remove("on");
    $("#heroRecord").disabled = true;
    return;
  }
  pill.textContent = acc.live ? "LIVE" : "OFFLINE";
  pill.classList.toggle("on", !!acc.live);
  $("#heroName").textContent = `@${acc.username}`;
  $("#heroSub").textContent = acc.title || (acc.live ? "Live now" : acc.error || "Not live right now");
  $("#ovViewers").textContent = fmtNum(acc.viewers);
  $("#ovLikes").textContent = fmtNum(acc.likes);
  $("#ovQuality").textContent = $("#quality").selectedOptions[0]?.textContent?.split(" · ")[0] || "—";

  const btn = $("#heroRecord");
  const audio = $("#audioToggle");
  audio.textContent = state.audioEnabled ? "🔊" : "🔇";
  audio.title = state.audioEnabled ? "Mute live audio" : "Enable live audio";
  audio.setAttribute("aria-label", audio.title);
  audio.classList.toggle("active", state.audioEnabled);
  const recording = isRecording(acc);
  const busy = isBusy(acc);
  const status = recStatus(acc);
  btn.disabled = busy;
  btn.classList.toggle("recording", recording);
  btn.classList.toggle("busy", busy);
  btn.innerHTML = busy
    ? `<span class="rec-dot"></span> ${status === "stopping" ? "Stopping…" : "Converting…"}`
    : recording
      ? '<span class="rec-dot"></span> Stop recording'
      : '<span class="rec-dot"></span> Start recording';
}

/* ------------------------------------------------------------------ strip */
let gridSignature = "";

function setView(view) {
  state.view = view;
  try { localStorage.setItem("tk.view", view); } catch (_) {}
  $$("#viewSeg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  const studio = $(".studio");
  if (studio) studio.classList.toggle("multiview", view === "grid");
  document.body.classList.toggle("mv", view === "grid");
  if (view === "grid") {
    // The hero would duplicate one of the tiles and waste bandwidth. Pausing
    // alone leaves state.player/state.hls and the /stream connection alive, so
    // destroy the player and reconnect it when the hero view comes back.
    if (state.hero) state.heroNeedsResume = true;
    destroyPlayer();
  } else {
    destroyGridPlayers();
    if (state.heroNeedsResume) {
      resumeHero();
    } else if (state.hero) {
      try { $("#hero").play().catch(() => {}); } catch (_) {}
    }
  }
  gridSignature = "";
  renderStrip();
  if (view === "grid") {
    applyGridLayout();
    requestAnimationFrame(applyGridLayout);
  }
}

function destroyGridPlayers() {
  Object.values(state.gridPlayers || {}).forEach((p) => {
    try { p.pause(); p.unload(); p.detachMediaElement(); p.destroy(); } catch (_) {}
  });
  state.gridPlayers = {};
}

/* Size the multiview grid so every tile fits on screen at once. Tiles are
   assumed to hold portrait (9:16) video, which TikTok lives almost always are. */
function applyGridLayout() {
  const strip = $("#strip");
  if (!strip || !strip.classList.contains("grid-mode")) return;
  const count = strip.querySelectorAll(".tile.video").length;
  if (!count) {
    strip.style.setProperty("--cols", 1);
    strip.style.setProperty("--rows", 1);
    return;
  }
  const gap = 8;
  const w = strip.clientWidth || (window.innerWidth - 280);
  const h = strip.clientHeight || (window.innerHeight - 140);
  const aspect = 9 / 16;
  let best = { score: -1, cols: 1, rows: count };
  for (let rows = 1; rows <= count; rows++) {
    const cols = Math.ceil(count / rows);
    const cellW = (w - gap * (cols - 1)) / cols;
    const cellH = (h - gap * (rows - 1)) / rows;
    if (cellW <= 0 || cellH <= 0) continue;
    const shown = Math.min(cellW, cellH * aspect);
    if (shown > best.score) best = { score: shown, cols, rows };
  }
  strip.style.setProperty("--cols", best.cols);
  strip.style.setProperty("--rows", best.rows);
}

let gridResizeTimer = 0;
window.addEventListener("resize", () => {
  if (state.view !== "grid") return;
  clearTimeout(gridResizeTimer);
  gridResizeTimer = setTimeout(applyGridLayout, 120);
});

function renderStrip() {
  // SSE account updates fire on every page; never rebuild autoplaying tiles
  // while the Studio is hidden.
  if (!studioVisible()) return;
  const strip = $("#strip");
  const live = state.accounts
    .filter((a) => a.live)
    .sort((a, b) => (b.viewers || 0) - (a.viewers || 0))
    .slice(0, 9);
  $("#stripCount").textContent = `${live.length} live · ${state.accounts.length} tracked`;
  strip.classList.toggle("grid-mode", state.view === "grid");

  if (state.view === "grid") return renderGrid(live);

  destroyGridPlayers();
  strip.innerHTML = "";
  if (!state.accounts.length) {
    strip.innerHTML = `<div class="strip-empty">No accounts yet — add a @username in the top bar.</div>`;
    return;
  }
  if (!live.length) {
    strip.innerHTML = `<div class="strip-empty">No one is live right now. Enable auto-record and the recorder will catch them.</div>`;
    return;
  }

  live.forEach((acc) => {
    const el = document.createElement("div");
    el.className = "tile" + (state.hero?.username === acc.username ? " active" : "");
    const cover = acc.cover || acc.avatar;
    el.innerHTML = `
      <div class="tile-fallback">${esc(initial(acc.username))}</div>
      ${cover ? `<img src="${esc(cover)}" alt="" onerror="this.remove()"/>` : ""}
      <div class="tile-shade"></div>
      <span class="tile-live">LIVE</span>
      ${isRecording(acc) ? '<span class="tile-rec"></span>' : ""}
      <div class="tile-body">
        <div class="tile-name">@${esc(acc.username)}</div>
        <div class="tile-meta">${fmtNum(acc.viewers)} watching</div>
      </div>`;
    el.addEventListener("click", () => playHero(acc, 0));
    strip.appendChild(el);
  });
}

function renderGrid(live) {
  if (!studioVisible()) return;
  const strip = $("#strip");
  // A queued tile must still point at a tracked, still-offline account (it may
  // have gone live or been removed while Multiview was hidden).
  for (const name of [...state.queuedAdds]) {
    const acc = findAccount(name);
    if (!acc || acc.live) state.queuedAdds.delete(name);
  }
  // Live feeds, in-flight adds and newly added offline accounts share one
  // grid. Membership (not viewer counts) decides when players are rebuilt.
  // Pending and queued accounts are the same placeholder slot: resolving an
  // add updates just that tile in place instead of restarting every player.
  const members = [];
  const seen = new Set();
  const addMember = (username, acc, player = false) => {
    const key = userKey(username);
    if (!key || seen.has(key)) return;
    seen.add(key);
    members.push({ key, username, acc: acc || null, player });
  };
  live.forEach((a) => addMember(a.username, a, true));
  state.pendingAdds.forEach((key) => {
    const acc = findAccount(key);
    addMember(acc?.username || key, acc);
  });
  state.queuedAdds.forEach((key) => {
    const acc = findAccount(key);
    if (acc && !acc.live) addMember(acc.username, acc);
  });

  // Only a real player <-> placeholder slot change rebuilds the grid. A
  // pending -> queued transition keeps both the key and the slot kind, so the
  // existing tile stays put and is settled in place by quickAdd().
  const sig = members.map((m) => `${m.player ? "player" : "slot"}:${m.key}`).sort().join("|");
  if (sig === gridSignature && strip.querySelector(".tile.video")) {
    updateGridMeta(live);
    applyGridLayout();
    return;
  }
  gridSignature = sig;
  destroyGridPlayers();
  strip.innerHTML = "";

  if (!members.length) {
    strip.innerHTML = `<div class="strip-empty">No one is live right now. Add an @username above to check them here — Multiview shows up to 9 live feeds at once.</div>`;
    return;
  }

  members.forEach((m) => {
    const el = document.createElement("div");
    el.className = "tile video";
    el.dataset.user = m.username;
    const ambient = m.acc?.cover || m.acc?.avatar || "";
    if (ambient) {
      el.style.setProperty("--tile-ambient", `url(${JSON.stringify(ambient)})`);
      el.classList.add("has-ambient");
    }

    if (!m.player) {
      // Placeholder tiles deliberately have no <video>: only live members
      // may start a stream player.
      const pending = state.pendingAdds.has(m.key);
      el.classList.add(pending ? "is-pending" : "is-queued");
      el.innerHTML = `
        ${pending ? '<div class="tile-spinner" aria-hidden="true"></div>' : ""}
        <div class="tile-fallback">${esc(initial(m.username))}</div>
        <div class="tile-shade"></div>
        <div class="tile-badge ${pending ? "pending" : "offline"}"><i></i>${pending ? "RESOLVING…" : "OFFLINE"}</div>
        <div class="tile-actions">
          ${pending ? "" : '<button data-check title="Check live status again">Check</button>'}
          <button data-remove title="${pending ? "Cancel adding this account" : "Remove this account"}">${pending ? "Cancel" : "Remove"}</button>
        </div>
        <div class="tile-body">
          <div class="tile-name">@${esc(m.username)}</div>
          <div class="tile-meta">${pending ? "Checking TikTok…" : "Added — not live yet"}</div>
        </div>`;
      strip.appendChild(el);
      if (pending) {
        el.querySelector("[data-remove]").addEventListener("click", (e) => {
          e.stopPropagation();
          cancelQuickAdd(m.key);
        });
      } else {
        el.querySelector("[data-check]").addEventListener("click", (e) => {
          e.stopPropagation();
          checkQueuedAccount(m.key);
        });
        el.querySelector("[data-remove]").addEventListener("click", (e) => {
          e.stopPropagation();
          removeQueuedAccount(m.key);
        });
      }
      return;
    }

    const acc = m.acc;
    el.innerHTML = `
      <video muted playsinline autoplay></video>
      <div class="tile-fallback">${esc(initial(acc.username))}</div>
      <div class="tile-shade"></div>
      <div class="tile-badge"><i></i>LIVE</div>
      <div class="tile-actions">
        <button data-rec class="${isRecording(acc) ? "rec" : ""}" ${isBusy(acc) ? "disabled" : ""}>${recButtonText(acc)}</button>
        <button data-expand>Expand</button>
      </div>
      <div class="expand-hint" data-expand title="Open in hero player"></div>
      <div class="tile-body">
        <div class="tile-name">@${esc(acc.username)}</div>
        <div class="tile-meta">${fmtNum(acc.viewers)} watching</div>
      </div>`;
    strip.appendChild(el);

    el.querySelectorAll("[data-expand]").forEach((n) =>
      n.addEventListener("click", () => {
        setView("hero");
        playHero(acc, 0, true);
      })
    );
    el.querySelector("[data-rec]").addEventListener("click", (e) => {
      e.stopPropagation();
      toggleRecord(acc);
    });
    startTilePlayer(acc, el.querySelector("video"), el);
  });
  applyGridLayout();
  requestAnimationFrame(applyGridLayout);
}

function updateGridMeta(live) {
  live.forEach((acc) => {
    const el = $(`.tile.video[data-user="${CSS.escape(acc.username)}"]`);
    if (!el) return;
    const meta = el.querySelector(".tile-meta");
    if (meta) meta.textContent = `${fmtNum(acc.viewers)} watching`;
    const rec = el.querySelector("[data-rec]");
    if (rec) {
      rec.textContent = recButtonText(acc);
      rec.classList.toggle("rec", isRecording(acc));
      rec.disabled = isBusy(acc);
    }
    el.classList.toggle("active", state.hero?.username === acc.username);
  });
}

async function startTilePlayer(acc, video, tile) {
  if (!studioVisible()) return;
  const gen = gridSignature;
  try {
    const res = await api(`/api/preview/${encodeURIComponent(acc.username)}?q=0`);
    // The strip may have been rebuilt while the preview request was in flight.
    if (gen !== gridSignature || !tile.isConnected) return;
    if (res.error) throw new Error(res.error);
    if (res.mode === "hls") {
      if (window.Hls && Hls.isSupported()) {
        const hls = new Hls({ lowLatencyMode: true, maxBufferLength: 8 });
        hls.loadSource(res.url);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
        state.gridPlayers[acc.username] = { destroy: () => hls.destroy(), pause: () => video.pause(), unload: () => {}, detachMediaElement: () => {} };
      } else {
        video.src = res.url;
        video.play().catch(() => {});
        state.gridPlayers[acc.username] = { destroy: () => {}, pause: () => video.pause(), unload: () => {}, detachMediaElement: () => {} };
      }
    } else {
      const player = mpegts.createPlayer(
        { type: "flv", isLive: true, url: res.url },
        {
          enableStashBuffer: false,
          stashInitialSize: 128,
          liveBufferLatencyChasing: true,
          lazyLoad: false,
          autoCleanupSourceBuffer: true,
        }
      );
      player.attachMediaElement(video);
      player.load();
      player.play()?.catch?.(() => {});
      state.gridPlayers[acc.username] = player;
    }
    video.addEventListener("loadedmetadata", () => {
      if (video.videoWidth && video.videoHeight) {
        tile.classList.toggle("portrait", video.videoHeight > video.videoWidth * 1.05);
      }
    });
    video.addEventListener("playing", () => {
      const fb = tile.querySelector(".tile-fallback");
      if (fb) fb.style.display = "none";
    });
  } catch (e) {
    if (gen !== gridSignature || !tile.isConnected) return;
    const fb = tile.querySelector(".tile-fallback");
    if (fb) fb.textContent = "no signal";
  }
}

/* --------------------------------------------------------------- accounts */
function renderAccounts() {
  const list = $("#accountsList");
  list.innerHTML = "";
  $("#accountsEmpty").classList.toggle("on", !state.accounts.length);
  $("#navAccounts").textContent = String(state.accounts.length);

  const anyAuto = state.accounts.some((a) => a.auto_record);
  const master = !!state.settings.auto_record;
  const hint = $("#accountsHint");
  if (hint) {
    hint.textContent =
      anyAuto && !master
        ? "Auto-record is on for some accounts — enable the master switch in Settings."
        : "Choose which accounts should be recorded automatically";
    hint.classList.toggle("warn-text", anyAuto && !master);
  }

  state.accounts.forEach((acc, idx) => {
    const row = document.createElement("div");
    row.className = "acc-row";
    row.draggable = true;
    row.dataset.username = acc.username;
    row.dataset.idx = String(idx);
    const recording = isRecording(acc);
    row.innerHTML = `
      <div class="acc-grip" title="Drag to reorder">
        <svg viewBox="0 0 16 16"><path d="M6 4h.01M6 8h.01M6 12h.01M10 4h.01M10 8h.01M10 12h.01" stroke-width="2"/></svg>
      </div>
      <div class="acc-id">
        <div class="avatar">${acc.avatar ? `<img src="${esc(acc.avatar)}" onerror="this.remove()"/>` : esc(initial(acc.username))}</div>
        <div class="acc-text">
          <div class="acc-name">@${esc(acc.username)}</div>
          <div class="acc-sub">${esc(acc.nickname || acc.title || (acc.room_id ? `room ${acc.room_id}` : "not checked yet"))}</div>
        </div>
      </div>
      <div>
        <span class="status-chip ${acc.live ? "live" : ""}">
          <span class="sdot"></span>${acc.live ? "LIVE" : "offline"}
        </span>
      </div>
      <div class="num">${acc.live ? fmtNum(acc.viewers) : "—"}</div>
      <div class="acc-sub account-details" title="${esc(acc.notes || "")}">${esc((acc.tags || []).join(" · ") || "no tags")} · P${Number(acc.priority || 0)}</div>
      <div>
        <label class="switch" title="Auto-record when live">
          <input type="checkbox" ${acc.auto_record ? "checked" : ""} data-auto="${esc(acc.username)}"/>
          <i></i>
        </label>
      </div>
      <div class="acc-actions">
        <button class="mini-btn" data-act="check">Check</button>
        <button class="mini-btn ${recording ? "danger" : ""}" data-act="record" ${isBusy(acc) ? "disabled" : ""}>
          ${recButtonText(acc)}
        </button>
        <button class="mini-btn danger" data-act="remove">✕</button>
      </div>`;
    list.appendChild(row);

    row.querySelector('[data-act="check"]').addEventListener("click", async () => {
      toast(`Checking @${acc.username}…`);
      try {
        await api(`/api/accounts/${encodeURIComponent(acc.username)}/check`, { method: "POST" });
      } catch (e) { toast(e.message, "error"); }
    });
    row.querySelector('[data-act="record"]').addEventListener("click", () => toggleRecord(acc));
    row.querySelector('[data-act="remove"]').addEventListener("click", async () => {
      try {
        await api(`/api/accounts/${encodeURIComponent(acc.username)}`, { method: "DELETE" });
      } catch (e) { toast(e.message, "error"); return; }
      if (state.hero?.username === acc.username) { destroyPlayer(); state.hero = null; renderHero(); }
      toast(`Removed @${acc.username}`);
    });
    row.querySelector("[data-auto]").addEventListener("change", async (e) => {
      try {
        await api(`/api/accounts/${encodeURIComponent(acc.username)}`, {
          method: "PATCH",
          body: JSON.stringify({ auto_record: e.target.checked }),
        });
      } catch (err) {
        toast(err.message, "error");
        e.target.checked = !e.target.checked;  // keep the toggle in sync
      }
    });
    row.querySelector(".account-details").addEventListener("dblclick", async () => {
      const tags = prompt("Tags (comma separated):", (acc.tags || []).join(", "));
      if (tags === null) return;
      const notes = prompt("Private note:", acc.notes || "");
      if (notes === null) return;
      const priority = prompt("Priority (0-100):", String(acc.priority || 0));
      try {
        await api(`/api/accounts/${encodeURIComponent(acc.username)}`, {
          method: "PATCH",
          body: JSON.stringify({
            tags: tags.split(","),
            notes,
            priority: Number(priority) || 0,
          }),
        });
        toast("Account details saved", "success");
      } catch (e) { toast(e.message, "error"); }
    });
  });
  wireDragAndDrop();
}

function wireDragAndDrop() {
  let dragName = null;
  $$(".acc-row").forEach((row) => {
    row.addEventListener("dragstart", (e) => {
      dragName = row.dataset.username;
      row.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
    });
    row.addEventListener("dragend", () => {
      dragName = null;
      $$(".acc-row").forEach((r) => r.classList.remove("dragging", "drop-target"));
    });
    row.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (row.dataset.username !== dragName) row.classList.add("drop-target");
    });
    row.addEventListener("dragleave", () => row.classList.remove("drop-target"));
    row.addEventListener("drop", async (e) => {
      e.preventDefault();
      row.classList.remove("drop-target");
      if (!dragName || dragName === row.dataset.username) return;
      const order = state.accounts.map((a) => a.username);
      const from = order.indexOf(dragName);
      const to = order.indexOf(row.dataset.username);
      order.splice(to, 0, order.splice(from, 1)[0]);
      state.accounts = order.map((n) => state.accounts.find((a) => a.username === n)).filter(Boolean);
      renderAccounts();
      renderStrip();
      renderWatchlist();
      try {
        await api("/api/accounts/reorder", { method: "POST", body: JSON.stringify({ order }) });
      } catch (e) { toast(e.message, "error"); }
    });
  });
}

async function toggleRecord(acc) {
  const status = recStatus(acc);
  if (status === "stopping") {
    toast(`@${acc.username} is already stopping…`);
    return;
  }
  if (status === "converting") {
    toast(`@${acc.username} is still converting the last file…`);
    return;
  }
  const recording = isRecording(acc);
  let previous = null;
  try {
    if (recording) {
      // optimistic: never leave the button saying "Stop" after a stop click
      previous = { recording: acc.recording, job_status: acc.job_status };
      acc.recording = false;
      acc.job_status = "stopping";
      renderAll();
      const res = await api(`/api/accounts/${encodeURIComponent(acc.username)}/stop`, { method: "POST" });
      if (res && res.account) Object.assign(acc, res.account);
      toast(`Stopping @${acc.username}…`);
    } else {
      const res = await api(`/api/accounts/${encodeURIComponent(acc.username)}/record`, { method: "POST" });
      if (res && res.account) Object.assign(acc, res.account);
      if (res && res.account && res.account.job_status === "converting") {
        toast(`@${acc.username} is still converting the last file…`);
      } else {
        toast(`Recording @${acc.username}`, "success");
      }
    }
  } catch (e) {
    if (previous) Object.assign(acc, previous);  // the server never stopped it
    toast(e.message, "error");
  } finally {
    renderAll();
  }
}

/* ---------------------------------------------------------------- sessions */
function renderSessions() {
  const wrap = $("#sessions");
  const active = state.accounts.filter(
    (a) => isRecording(a) || recStatus(a) === "converting" || recStatus(a) === "stopping"
  );
  $("#sessionCount").textContent = `${active.length} active`;
  wrap.innerHTML = "";
  if (!active.length) {
    wrap.innerHTML = '<div class="empty-mini">No active recordings.<br/>Pick a live account and hit record.</div>';
    return;
  }
  active.forEach((acc) => {
    const job = state.jobs[acc.username.toLowerCase()] || {};
    const status = recStatus(acc) === "idle" ? "recording" : recStatus(acc);
    const elapsed = job.elapsed ?? acc.elapsed ?? 0;
    const bytes = job.bytes_written ?? acc.bytes ?? 0;
    const label = status === "converting" ? "converting" : status === "stopping" ? "stopping" : status === "starting" ? "starting" : "recording";
    const el = document.createElement("div");
    el.className = "session";
    el.innerHTML = `
      <div class="session-top">
        <span class="session-name">@${esc(acc.username)}</span>
        <span class="session-state ${status === "converting" || status === "stopping" ? "conv" : "rec"}">${label}</span>
      </div>
      <div class="session-meta"><span>${fmtDur(elapsed)}</span><span>${fmtBytes(bytes)}</span></div>
      <div class="session-bar ${status === "converting" || status === "stopping" ? "" : "rec"}"><i style="${status === "converting" || status === "stopping" ? "width:100%" : ""}"></i></div>
      <div class="session-actions">
        <button class="mini-btn" data-hero>Preview</button>
        <button class="mini-btn danger" data-stop ${isBusy(acc) ? "disabled" : ""}>${status === "converting" ? "Converting" : status === "stopping" ? "Stopping" : "Stop"}</button>
      </div>`;
    el.querySelector("[data-hero]").addEventListener("click", () => {
      go("studio");
      if (acc.live) playHero(acc, 0);
    });
    el.querySelector("[data-stop]").addEventListener("click", () => toggleRecord(acc));
    wrap.appendChild(el);
  });
}

/* --------------------------------------------------------------- watchlist */
function renderWatchlist() {
  const wrap = $("#watchList");
  wrap.innerHTML = "";
  if (!state.accounts.length) {
    wrap.innerHTML = '<div class="empty-mini">Add an account to watch it here.</div>';
    return;
  }
  state.accounts.forEach((acc) => {
    const row = document.createElement("div");
    row.className = "watch-row" + (state.hero?.username === acc.username ? " active" : "");
    row.innerHTML = `
      <span class="watch-dot ${acc.live ? "live" : ""}"></span>
      <span class="watch-name">@${esc(acc.username)}</span>
      <span class="watch-viewers">${acc.live ? fmtNum(acc.viewers) : ""}</span>`;
    row.addEventListener("click", () => {
      go("studio");
      if (acc.live) playHero(acc, 0);
      else toast(`@${acc.username} is offline`, "warn");
    });
    wrap.appendChild(row);
  });
}

/* ---------------------------------------------------------------- cookies */
async function loadCookieProfiles() {
  try {
    const data = await api("/api/cookie-profiles");
    renderCookieProfiles(data.profiles || []);
  } catch (e) { toast(e.message, "error"); }
}

function renderCookieProfiles(profiles) {
  const wrap = $("#cookieList");
  $("#navCookies").textContent = String(profiles.length);
  wrap.innerHTML = "";
  if (!profiles.length) {
    wrap.innerHTML = '<div class="empty-mini">No cookie profiles yet. Add one below, or create src/cookies-2.json manually.</div>';
    return;
  }
  profiles.forEach((p) => {
    const row = document.createElement("div");
    row.className = "cookie-row";
    row.innerHTML = `
      <div>
        <div class="cookie-name">${esc(p.name)}</div>
        <div class="cookie-meta">${esc(p.source)} · device ${esc(String(p.device_id).slice(0, 10))}…</div>
      </div>
      <div class="cookie-meta">${p.keys.length} keys ${p.has_session ? "· session ✓" : '· <b class="warn-text">no session</b>'}</div>
      <div class="cookie-meta">${p.accounts.length ? esc(p.accounts.join(", ")) : "unassigned"}</div>
      <div class="row gap-8">
        <button class="mini-btn" data-edit>Edit</button>
        <button class="mini-btn danger" data-del>Delete</button>
      </div>`;
    row.querySelector("[data-edit]").addEventListener("click", async () => {
      let detail;
      try { detail = await api(`/api/cookie-profiles/${p.index}`); }
      catch (e) { toast(e.message, "error"); return; }
      const profile = detail.profile;
      const name = prompt("Profile name:", profile.name);
      if (name === null) return;
      const raw = prompt("Edit cookies JSON:", JSON.stringify(profile.cookies, null, 2));
      if (raw === null) return;
      try {
        const res = await api(`/api/cookie-profiles/${p.index}`, {
          method: "PATCH",
          body: JSON.stringify({ name, cookies: JSON.parse(raw) }),
        });
        renderCookieProfiles(res.profiles);
        toast("Profile saved", "success");
      } catch (e) { toast(e.message, "error"); }
    });
    row.querySelector("[data-del]").addEventListener("click", async () => {
      if (!confirm(`Delete cookie profile "${p.name}"? Accounts using it will move to profile 0.`)) return;
      try {
        const res = await api(`/api/cookie-profiles/${p.index}`, { method: "DELETE" });
        renderCookieProfiles(res.profiles);
        const accounts = await api("/api/accounts");
        state.accounts = accounts.accounts || [];
        renderAccounts();
        toast("Profile deleted", "success");
      } catch (e) { toast(e.message, "error"); }
    });
    wrap.appendChild(row);
  });
}

/* -------------------------------------------------------------- recordings */
async function loadRecordings() {
  // Overlapping refreshes (navigation, SSE, repair/optimize callbacks) must not
  // apply an older response after a newer one has already landed.
  const token = ++state.recordingsToken;
  try {
    const data = await api("/api/recordings");
    if (token !== state.recordingsToken) return;
    state.recordings = data.recordings || [];
    // Drop selections for files that disappeared on disk since the last load.
    const paths = new Set(state.recordings.map((r) => r.path));
    [...state.selectedRecordings].forEach((path) => {
      if (!paths.has(path)) state.selectedRecordings.delete(path);
    });
    renderRecordings();
  } catch (e) {
    if (token === state.recordingsToken) toast(e.message, "error");
  }
}

function renderRecordings() {
  const q = ($("#recSearch").value || "").toLowerCase();
  const list = state.recordings
    .filter((r) => r.name.toLowerCase().includes(q))
    .sort((a, b) => {
      const sort = $("#recSort").value;
      if (sort === "oldest") return (a.mtime || 0) - (b.mtime || 0);
      if (sort === "largest") return (b.size || 0) - (a.size || 0);
      if (sort === "smallest") return (a.size || 0) - (b.size || 0);
      return (b.mtime || 0) - (a.mtime || 0);
    });
  const total = list.reduce((s, r) => s + (r.size || 0), 0);
  $("#recMeta").textContent = `${list.length} files · ${fmtBytes(total)}`;
  $("#recSelectAll").checked = list.length > 0 && list.every((r) => state.selectedRecordings.has(r.path));
  updateRecordingBulkActions();
  const table = $("#recTable");
  table.innerHTML = "";
  if (!list.length) {
    table.innerHTML = '<div class="empty-mini">No recordings yet.</div>';
    return;
  }
  list.forEach((rec) => {
    const row = document.createElement("div");
    row.className = "rec-row";
    const when = new Date((rec.mtime || 0) * 1000).toLocaleString();
    const selected = state.selectedRecordings.has(rec.path);
    const thumbnail = rec.thumbnail || state.thumbnailCache.get(rec.path);
    const meta = rec.metadata || {};
    const metaLine = [meta.nickname ? `@${meta.nickname}` : "", meta.title || ""]
      .filter(Boolean)
      .join(" · ");
    row.innerHTML = `
      <label class="rec-check"><input type="checkbox" data-select ${selected ? "checked" : ""}/></label>
      <div class="rec-thumb">${thumbnail ? `<img src="${thumbnail}" alt="" />` : '<span>▶</span>'}</div>
      <div>
        <div class="rec-name">${esc(rec.name)}</div>
        <div class="rec-sub">${esc(when)}${metaLine ? ` · ${esc(metaLine)}` : ""}${rec.faststart === false ? ' · <b class="warn-text">not seekable</b>' : ""}</div>
      </div>
      <div class="num">${fmtBytes(rec.size)}</div>
      <div class="rec-sub">${esc(rec.path.split("\\").slice(-2, -1)[0] || "")}</div>
      <div class="rec-actions">
        <button class="mini-btn" data-repair title="Re-encode to remove long frozen frames caused by timestamp jumps">Repair</button>
        ${rec.faststart === false ? '<button class="mini-btn" data-optimize title="Remux without re-encoding so seeking works">Optimize</button>' : ""}
        <button class="mini-btn" data-play>Open</button>
        <button class="mini-btn" data-reveal>Reveal</button>
        <button class="mini-btn danger" data-del>Delete</button>
      </div>`;
    row.querySelector("[data-select]").addEventListener("change", (e) => {
      if (e.target.checked) state.selectedRecordings.add(rec.path);
      else state.selectedRecordings.delete(rec.path);
      updateRecordingBulkActions();
    });
    row.querySelector("[data-repair]").addEventListener("click", async () => {
      if (!confirm(`Repair ${rec.name}? This re-encodes the file to remove long frozen frames and may take a few minutes.`)) return;
      try {
        await api("/api/recordings/repair", { method: "POST", body: JSON.stringify({ path: rec.path }) });
        toast("Repair started — check Activity for progress", "info");
        setTimeout(loadRecordings, 4000);
      } catch (e) { toast(e.message, "error"); }
    });
    const optimize = row.querySelector("[data-optimize]");
    if (optimize) optimize.addEventListener("click", async () => {
      if (!confirm(`Optimize ${rec.name} for seeking? This remuxes the file without re-encoding.`)) return;
      try {
        await api("/api/recordings/optimize", { method: "POST", body: JSON.stringify({ path: rec.path }) });
        toast("Optimized — seeking should work now", "success");
        loadRecordings();
      } catch (e) { toast(e.message, "error"); }
    });
    row.querySelector("[data-play]").addEventListener("click", () =>
      openRecordingPlayer(rec)
    );
    row.querySelector("[data-reveal]").addEventListener("click", async () => {
      try {
        await api("/api/recordings/reveal", { method: "POST", body: JSON.stringify({ path: rec.path }) });
      } catch (e) { toast(e.message, "error"); }
    });
    row.querySelector("[data-del]").addEventListener("click", async () => {
      if (!confirm(`Delete ${rec.name}?`)) return;
      try {
        await api("/api/recordings/delete", { method: "POST", body: JSON.stringify({ path: rec.path }) });
      } catch (e) { toast(e.message, "error"); return; }
      state.selectedRecordings.delete(rec.path);  // don't keep a deleted path selected
      toast("Deleted", "success");
      loadRecordings();
    });
    table.appendChild(row);
    if (!thumbnail && !rec.thumbnail) createRecordingThumbnail(rec);
  });
}

function recordingUrl(rec) {
  return `/api/recordings/file?path=${encodeURIComponent(rec.path)}`;
}

function createRecordingThumbnail(rec) {
  const video = document.createElement("video");
  video.preload = "metadata";
  video.muted = true;
  video.src = recordingUrl(rec);
  video.addEventListener("loadeddata", () => {
    video.currentTime = Math.min(1, Math.max(0, (video.duration || 2) / 10));
  }, { once: true });
  video.addEventListener("seeked", () => {
    const canvas = document.createElement("canvas");
    canvas.width = 160;
    canvas.height = 90;
    const context = canvas.getContext("2d");
    const scale = Math.min(canvas.width / video.videoWidth, canvas.height / video.videoHeight);
    const width = video.videoWidth * scale;
    const height = video.videoHeight * scale;
    context.fillStyle = "#08090a";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(
      video,
      (canvas.width - width) / 2,
      (canvas.height - height) / 2,
      width,
      height
    );
    state.thumbnailCache.set(rec.path, canvas.toDataURL("image/jpeg", 0.72));
    if (state.page === "recordings") renderRecordings();
    video.remove();
  }, { once: true });
  video.addEventListener("error", () => video.remove(), { once: true });
  video.load();
}

function updateRecordingBulkActions() {
  const count = state.selectedRecordings.size;
  $("#recBulkReveal").disabled = count === 0;
  $("#recBulkDelete").disabled = count === 0;
}

function fmtClock(sec, precise = false) {
  sec = Math.max(0, Number(sec) || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const pad = (x) => String(x).padStart(2, "0");
  const base = h ? `${h}:${pad(m)}:${pad(Math.floor(s))}` : `${pad(m)}:${pad(Math.floor(s))}`;
  return precise
    ? `${base}.${String(Math.floor((s % 1) * 1000)).padStart(3, "0")}`
    : base;
}

function playerDuration() {
  const v = $("#recordingPlayer");
  return Number.isFinite(v.duration) && v.duration > 0
    ? v.duration
    : (state.playerMeta?.duration || 0);
}

function seekTo(t, precise = false) {
  const v = $("#recordingPlayer");
  const target = Math.max(0, Math.min(playerDuration(), t));
  // fastSeek is snappier for dragging; exact currentTime is used for stepping.
  try {
    if (!precise && typeof v.fastSeek === "function") v.fastSeek(target);
    else v.currentTime = target;
  } catch (_) { v.currentTime = target; }
  updateScrubber();
}

function stepFrames(delta) {
  const v = $("#recordingPlayer");
  v.pause();
  seekTo(v.currentTime + delta / (state.playerMeta?.fps || 30), true);
}

function stepSeconds(delta) {
  const v = $("#recordingPlayer");
  v.pause();
  seekTo(v.currentTime + delta);
}

function updatePlayToggle() {
  const btn = $("#playToggle");
  if (!btn) return;
  const playing = !$("#recordingPlayer").paused;
  btn.dataset.playing = playing ? "true" : "false";
  btn.setAttribute("aria-label", playing ? "Pause" : "Play");
  btn.title = playing ? "Pause (Space)" : "Play (Space)";
}

function togglePlay() {
  const v = $("#recordingPlayer");
  if (v.paused) v.play().catch(() => {}); else v.pause();
  updatePlayToggle();
}

function updateScrubber() {
  const v = $("#recordingPlayer");
  const dur = playerDuration();
  const t = v.currentTime || 0;
  const pct = dur ? Math.max(0, Math.min(100, (t / dur) * 100)) : 0;
  $("#scrubProgress").style.width = `${pct}%`;
  $("#scrubHead").style.left = `${pct}%`;
  $("#playerCurrent").textContent = fmtClock(t, true);
  $("#playerDuration").textContent = fmtClock(dur);
  const fps = state.playerMeta?.fps || 30;
  const total = state.playerMeta?.frames || Math.round(dur * fps);
  $("#frameBadge").textContent = `${Math.round(t * fps)} / ${total || "—"} · ${fps.toFixed(2)} fps`;
  let buffered = 0;
  try { if (v.buffered.length) buffered = v.buffered.end(v.buffered.length - 1); } catch (_) {}
  $("#scrubBuffered").style.width = dur ? `${Math.min(100, (buffered / dur) * 100)}%` : "0%";
}

/* ------------------------------------------------------------- video zoom */
const ZOOM_MIN = 1;
const ZOOM_MAX = 8;
const ZOOM_FACTOR = 1.25;

function zoomBaseSize() {
  const stage = $("#playerStage");
  const v = $("#recordingPlayer");
  // offsetWidth/Height ignore transforms, so this is the unzoomed fit size.
  const w = v.offsetWidth || v.videoWidth || stage.clientWidth;
  const h = v.offsetHeight || v.videoHeight || stage.clientHeight;
  return { w: Math.max(1, w), h: Math.max(1, h) };
}

function zoomPanLimits() {
  const stage = $("#playerStage");
  const base = zoomBaseSize();
  return {
    x: Math.max(0, (base.w * state.zoom.scale - stage.clientWidth) / 2),
    y: Math.max(0, (base.h * state.zoom.scale - stage.clientHeight) / 2),
  };
}

function applyZoom() {
  const z = state.zoom;
  const lim = zoomPanLimits();
  z.x = Math.max(-lim.x, Math.min(lim.x, z.x));
  z.y = Math.max(-lim.y, Math.min(lim.y, z.y));
  $("#recordingPlayer").style.transform =
    `translate(${z.x.toFixed(2)}px, ${z.y.toFixed(2)}px) scale(${z.scale.toFixed(4)})`;
  $("#playerStage").classList.toggle("zoomed", z.scale > ZOOM_MIN + 1e-3);
  $("#zoomReset").textContent = `${Math.round(z.scale * 100)}%`;
  $("#zoomOut").disabled = z.scale <= ZOOM_MIN + 1e-3;
  $("#zoomIn").disabled = z.scale >= ZOOM_MAX - 1e-3;
}

function showZoomBadge() {
  const badge = $("#zoomBadge");
  badge.textContent = `${Math.round(state.zoom.scale * 100)}%`;
  badge.classList.add("show");
  clearTimeout(state.zoom.badgeTimer);
  state.zoom.badgeTimer = setTimeout(() => badge.classList.remove("show"), 900);
}

function setZoom(next, anchor = null, silent = false) {
  const z = state.zoom;
  const prev = z.scale;
  const target = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, next));
  if (Math.abs(target - prev) < 1e-4) { applyZoom(); return; }
  // Keep the content under the cursor/finger pinned while the scale changes.
  const rect = $("#playerStage").getBoundingClientRect();
  const ax = anchor ? anchor.x - rect.left - rect.width / 2 : 0;
  const ay = anchor ? anchor.y - rect.top - rect.height / 2 : 0;
  const ratio = target / prev;
  z.x = ax + ratio * (z.x - ax);
  z.y = ay + ratio * (z.y - ay);
  z.scale = target;
  applyZoom();
  if (!silent) showZoomBadge();
}

function zoomBy(factor, anchor = null) { setZoom(state.zoom.scale * factor, anchor); }

function resetZoom(silent = false) {
  const z = state.zoom;
  z.scale = ZOOM_MIN; z.x = 0; z.y = 0;
  z.pointers.clear(); z.pinch = null; z.dragging = false;
  $("#playerStage").classList.remove("panning");
  applyZoom();
  if (!silent) showZoomBadge();
}

function zoomToFill() {
  const stage = $("#playerStage");
  const base = zoomBaseSize();
  const fill = Math.min(ZOOM_MAX, Math.max(stage.clientWidth / base.w, stage.clientHeight / base.h));
  // Clicking Fill again returns to the fitted 1x view.
  const atFill = state.zoom.scale > ZOOM_MIN + 1e-3
    && Math.abs(state.zoom.scale - fill) < 0.02;
  if (atFill) resetZoom(); else setZoom(fill);
}

function initPlayerZoom() {
  const stage = $("#playerStage");
  const z = state.zoom;

  stage.addEventListener("wheel", (ev) => {
    if (!$("#playerModal").classList.contains("open")) return;
    ev.preventDefault();
    const unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? stage.clientHeight : 1;
    zoomBy(Math.exp(-ev.deltaY * unit * 0.0015), { x: ev.clientX, y: ev.clientY });
  }, { passive: false });

  stage.addEventListener("dblclick", (ev) => {
    if (!$("#playerModal").classList.contains("open")) return;
    if (z.scale > ZOOM_MIN + 1e-3) resetZoom();
    else setZoom(Math.min(ZOOM_MAX, 2), { x: ev.clientX, y: ev.clientY });
  });

  const midpoint = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

  stage.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    z.pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    try { stage.setPointerCapture(ev.pointerId); } catch (_) {}
    if (z.pointers.size === 1) {
      z.dragging = z.scale > ZOOM_MIN + 1e-3;
      z.lastX = ev.clientX; z.lastY = ev.clientY;
      stage.classList.toggle("panning", z.dragging);
    } else if (z.pointers.size === 2) {
      const [a, b] = [...z.pointers.values()];
      z.dragging = false;
      stage.classList.remove("panning");
      z.pinch = {
        dist: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
        scale: z.scale,
        mid: midpoint(a, b),
        x: z.x, y: z.y,
      };
    }
  });

  stage.addEventListener("pointermove", (ev) => {
    if (!z.pointers.has(ev.pointerId)) return;
    z.pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (z.pointers.size >= 2 && z.pinch) {
      const [a, b] = [...z.pointers.values()];
      const mid = midpoint(a, b);
      z.x = z.pinch.x + (mid.x - z.pinch.mid.x);
      z.y = z.pinch.y + (mid.y - z.pinch.mid.y);
      setZoom(z.pinch.scale * Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)) / z.pinch.dist, mid, true);
      showZoomBadge();
    } else if (z.dragging) {
      z.x += ev.clientX - z.lastX;
      z.y += ev.clientY - z.lastY;
      z.lastX = ev.clientX; z.lastY = ev.clientY;
      applyZoom();
    }
  });

  const endPointer = (ev) => {
    z.pointers.delete(ev.pointerId);
    if (z.pointers.size < 2) z.pinch = null;
    if (z.pointers.size === 1) {
      const [p] = [...z.pointers.values()];
      z.dragging = z.scale > ZOOM_MIN + 1e-3;
      z.lastX = p.x; z.lastY = p.y;
      stage.classList.toggle("panning", z.dragging);
    } else if (!z.pointers.size) {
      z.dragging = false;
      stage.classList.remove("panning");
    }
  };
  stage.addEventListener("pointerup", endPointer);
  stage.addEventListener("pointercancel", endPointer);

  $("#zoomOut").addEventListener("click", () => zoomBy(1 / ZOOM_FACTOR));
  $("#zoomIn").addEventListener("click", () => zoomBy(ZOOM_FACTOR));
  $("#zoomReset").addEventListener("click", () => resetZoom());
  $("#zoomFill").addEventListener("click", zoomToFill);
  window.addEventListener("resize", () => {
    if ($("#playerModal").classList.contains("open")) applyZoom();
  });
}

function scrubLoop() {
  if (!$("#playerModal").classList.contains("open")) return;
  updateScrubber();
  state.scrubRAF = requestAnimationFrame(scrubLoop);
}

// All seeks of #scrubVideo go through one queue. The filmstrip builder and
// the hover preview used to attach their own `seeked` listeners to the same
// element, so a seek from one would resolve the other's promise prematurely.
function queueSeek(v, t) {
  const run = () => seekHidden(v, t);
  const job = state.seekQueue.then(run, run);
  state.seekQueue = job.catch(() => {});
  return job;
}

function seekHidden(v, t) {
  return new Promise((resolve) => {
    const target = Number(t) || 0;
    // Browsers don't fire `seeked` when the requested frame is already current.
    if (Math.abs((v.currentTime || 0) - target) <= 0.02) { resolve(); return; }
    let done = false;
    let timer = 0;
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);  // early success: don't leave the fallback timer running
      v.removeEventListener("seeked", onSeeked);
      resolve();
    };
    const onSeeked = () => {
      // Verify the media actually reached the requested time — a stale seek
      // event must not resolve this request (and paint the wrong frame).
      if (Math.abs((v.currentTime || 0) - target) > 0.25) return;
      finish();
    };
    v.addEventListener("seeked", onSeeked);
    try {
      // Exact assignment (fastSeek may land on a distant keyframe, which
      // would never satisfy the target check above).
      v.currentTime = target;
    } catch (_) { finish(); }
    timer = setTimeout(finish, 4000);
  });
}

function drawFrame(ctx, video, dx, dy, dw, dh) {
  const vw = video.videoWidth, vh = video.videoHeight;
  if (!vw || !vh) return;
  const scale = Math.min(dw / vw, dh / vh);
  const w = vw * scale, h = vh * scale;
  ctx.fillStyle = "#08090a";
  ctx.fillRect(dx, dy, dw, dh);
  ctx.drawImage(video, dx + (dw - w) / 2, dy + (dh - h) / 2, w, h);
}

async function buildFilmstrip(token) {
  const v = $("#scrubVideo");
  const dur = playerDuration();
  if (!dur) return;
  const count = 24;
  const canvas = document.createElement("canvas");
  canvas.width = 160 * count;
  canvas.height = 90;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#0a0b0d";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  for (let i = 0; i < count; i++) {
    if (token !== state.scrubToken) return;
    // Respect the shared seek lock/queue: a hover preview may be seeking the
    // same element, so never issue this seek concurrently with one.
    await queueSeek(v, (dur * i) / (count - 1));
    if (token !== state.scrubToken) return;
    drawFrame(ctx, v, i * 160, 0, 160, 90);
  }
  if (token !== state.scrubToken) return;
  state.filmstripURL = canvas.toDataURL("image/jpeg", 0.7);
  $("#filmstrip").style.backgroundImage = `url(${state.filmstripURL})`;
}

async function openRecordingPlayer(rec) {
  const modal = $("#playerModal");
  const player = $("#recordingPlayer");
  state.scrubToken++;
  state.seekQueue = Promise.resolve();  // drop queued seeks from the previous recording
  const token = state.scrubToken;
  state.playerMeta = null;
  $("#filmstrip").style.backgroundImage = "";
  $("#scrubTooltip").style.display = "none";
  $("#playerCurrent").textContent = "0:00";
  $("#playerDuration").textContent = "0:00";
  $("#playerTitle").textContent = rec.name;
  $("#playerInfo").textContent = `${fmtBytes(rec.size)} · ${new Date(rec.mtime * 1000).toLocaleString()}`;

  const url = recordingUrl(rec);
  player.src = url;
  const scrubVideo = $("#scrubVideo");
  scrubVideo.src = url;
  player.playbackRate = Number($("#playbackSpeed").value) || 1;
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  resetZoom(true);
  updatePlayToggle();
  cancelAnimationFrame(state.scrubRAF);
  state.scrubRAF = requestAnimationFrame(scrubLoop);
  player.play().catch(() => {});

  try {
    const meta = await api(`/api/recordings/metadata?path=${encodeURIComponent(rec.path)}`);
    if (token === state.scrubToken) state.playerMeta = meta;
  } catch (_) {}
  if (token === state.scrubToken) buildFilmstrip(token);
}

function closeRecordingPlayer() {
  state.scrubToken++;
  state.seekQueue = Promise.resolve();  // abandon any in-flight/queued seek
  cancelAnimationFrame(state.scrubRAF);
  const player = $("#recordingPlayer");
  player.pause();
  player.removeAttribute("src");
  player.load();
  const sv = $("#scrubVideo");
  sv.pause();
  sv.removeAttribute("src");
  sv.load();
  $("#scrubTooltip").style.display = "none";
  resetZoom(true);
  $("#playerModal").classList.remove("open");
  $("#playerModal").setAttribute("aria-hidden", "true");
  state.playerMeta = null;
  state.filmstripURL = null;
  state.scrubbing = false;
  state.lastHoverTime = -1;
}

function scrubFraction(ev) {
  const rect = $("#scrubTrack").getBoundingClientRect();
  return Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
}

async function onScrubHover(ev) {
  if (!$("#playerModal").classList.contains("open")) return;
  const dur = playerDuration();
  const t = scrubFraction(ev) * dur;
  const tip = $("#scrubTooltip");
  const stageRect = $("#playerStage").getBoundingClientRect();
  tip.style.display = "block";
  tip.style.left = `${Math.max(4, Math.min(stageRect.width - 196, ev.clientX - stageRect.left - 96))}px`;
  $("#scrubTime").textContent = fmtClock(t, true);
  const fps = state.playerMeta?.fps || 30;
  if (Math.abs(t - state.lastHoverTime) < 0.5 / fps) return;
  state.lastHoverTime = t;
  if (state.scrubSeeking) return;
  state.scrubSeeking = true;
  try {
    await queueSeek($("#scrubVideo"), t);
    drawFrame($("#scrubCanvas").getContext("2d"), $("#scrubVideo"), 0, 0, 192, 108);
  } finally {
    state.scrubSeeking = false;
  }
}

/* ------------------------------------------------------------------- stats */
let sparkId = 0;
function sparkline(samples) {
  if (!samples || samples.length < 2) return null;
  const gid = `spark-${++sparkId}`;  // duplicate gradient ids break url(#id)
  const vals = samples.map((s) => Number(s[1]) || 0);
  const max = Math.max(...vals, 1);
  const min = Math.min(...vals, 0);
  const W = 280, H = 64, pad = 2;
  const span = Math.max(1, max - min);
  const pts = vals.map((v, i) => {
    const x = pad + (i / (vals.length - 1)) * (W - pad * 2);
    const y = H - pad - ((v - min) / span) * (H - pad * 2);
    return [x, y];
  });
  const line = pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const area = `${pad},${H} ${line} ${W - pad},${H}`;
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#6e79e0"/><stop offset="1" stop-color="#6e79e0" stop-opacity="0"/>
    </linearGradient></defs>
    <polygon points="${area}" fill="url(#${gid})" opacity=".28"/>
    <polyline points="${line}" fill="none" stroke="#7d88ea" stroke-width="1.6"/>
  </svg>`;
}

function renderComparison(per) {
  const wrap = $("#compareChart");
  if (!wrap) return;
  const names = Object.keys(per).sort(
    (a, b) => (per[b].peak_viewers || 0) - (per[a].peak_viewers || 0)
  );
  wrap.innerHTML = "";
  if (!names.length) {
    wrap.innerHTML = '<div class="chart-empty">No comparison data yet.</div>';
    return;
  }
  const max = Math.max(1, ...names.map((n) => per[n].peak_viewers || 0));
  names.forEach((name) => {
    const d = per[name];
    const peak = d.peak_viewers || 0;
    const last = d.last_viewers || 0;
    const pct = (v) => `${Math.max(0, Math.min(100, (v / max) * 100))}%`;
    const row = document.createElement("div");
    row.className = "compare-row";
    row.innerHTML = `
      <span class="compare-name" title="@${esc(name)}">@${esc(name)}</span>
      <div class="compare-bars">
        <div class="compare-bar peak"><i style="width:${pct(peak)}"></i></div>
        <div class="compare-bar last"><i style="width:${pct(last)}"></i></div>
      </div>
      <span class="compare-val">${fmtNum(peak)} · ${fmtNum(last)}<br/><small>${fmtHours(d.seconds || 0)}</small></span>`;
    wrap.appendChild(row);
  });
}

function renderSessionTimeline() {
  const wrap = $("#sessionTimeline");
  if (!wrap) return;
  const sessions = state.stats.sessions_log || [];
  $("#sessionStat").textContent = `${sessions.length} session${sessions.length === 1 ? "" : "s"}`;
  wrap.innerHTML = "";
  if (!sessions.length) {
    wrap.innerHTML = '<div class="chart-empty">No finished recordings yet.</div>';
    return;
  }
  const now = Date.now() / 1000;
  const start = Math.min(...sessions.map((s) => s.start || now));
  const end = Math.max(...sessions.map((s) => s.end || now));
  const span = Math.max(1, end - start);
  sessions.forEach((s) => {
    const left = ((s.start - start) / span) * 100;
    const width = Math.max(1, ((s.end - s.start) / span) * 100);
    const row = document.createElement("div");
    row.className = "timeline-row";
    row.innerHTML = `
      <span class="timeline-label" title="@${esc(s.username || "")}">@${esc(s.username || "?")}</span>
      <div class="timeline-track" title="${esc(new Date((s.start || 0) * 1000).toLocaleString())}">
        <i class="${s.status === "error" ? "error" : ""}" style="left:${left}%;width:${width}%"></i>
      </div>
      <span class="timeline-meta">${fmtDur(s.seconds || 0)}</span>`;
    wrap.appendChild(row);
  });
}

async function loadRequestStats() {
  try {
    const data = await api("/api/request-stats");
    const counts = data.counts || {};
    const grid = $("#requestGrid");
    if (!grid) return;
    const cells = [
      ["Full checks", data.full_checks || 0, ""],
      ["Skipped by gate", data.skipped_checks || 0, ""],
      ["Est. requests saved", data.estimated_saved || 0, "saved"],
      ["room/info", counts.room_info || 0, ""],
      ["Batch gate calls", counts.check_alive_batch || 0, ""],
      ["Room lookups", (counts.room_lookup_tiktok || 0) + (counts.room_lookup_legacy || 0) + (counts.room_lookup_page || 0), ""],
      ["CDN probes", counts.cdn_probe || 0, ""],
      ["tikrec calls", counts.tikrec || 0, ""],
      ["Rate-limit hits", data.rate_limit_hits || 0, ""],
      ["p95 latency (ms)", Math.round(data.p95_latency_ms || 0), ""],
      ["Adaptive factor", data.adaptive_factor ?? 1, ""],
      ["Outcomes tracked", data.outcome_count || 0, ""],
    ];
    grid.innerHTML = cells
      .map(([label, value, cls]) => `<div class="request-cell ${cls}"><span>${esc(label)}</span><strong>${fmtNum(value)}</strong></div>`)
      .join("");
    $("#requestInfo").textContent = data.estimated_saved
      ? `${fmtNum(data.estimated_saved)} requests avoided`
      : "Counters are zero — run a few checks";
  } catch (e) { toast(e.message, "error"); }
}

function renderStats() {
  const per = state.stats.per_account || {};
  const names = Object.keys(per);
  const totalSec = state.stats.total_seconds || 0;
  $("#statHours").textContent = fmtHours(totalSec);
  $("#statSessions").textContent = fmtNum(state.stats.total_sessions || 0);
  $("#statPeak").textContent = fmtNum(state.stats.peak_viewers || 0);
  $("#statAccounts").textContent = fmtNum(state.accounts.length);
  const storage = state.storageBytes ?? state.recordings.reduce((s, r) => s + (r.size || 0), 0);
  $("#statStorage").textContent = fmtBytes(storage);
  renderComparison(per);
  renderSessionTimeline();

  const wrap = $("#charts");
  wrap.innerHTML = "";
  if (!names.length) {
    wrap.innerHTML = '<div class="chart-empty">No data yet — check a live account to start sampling viewers.</div>';
    return;
  }
  names.forEach((name) => {
    const d = per[name];
    const samples = d.samples || [];
    const last = d.last_viewers || (samples.length ? samples[samples.length - 1][1] : 0);
    const chart = sparkline(samples);
    const el = document.createElement("div");
    el.className = "chart";
    el.innerHTML = `
      <div class="chart-head">
        <span class="chart-name">@${esc(name)}</span>
        <span class="chart-val">${fmtNum(last)} viewers · peak ${fmtNum(d.peak_viewers || 0)} · ${fmtHours(d.seconds || 0)}</span>
      </div>
      ${chart || '<div class="chart-empty">not enough samples</div>'}`;
    wrap.appendChild(el);
  });
}

/* ------------------------------------------------------------------ logs */
function clockTime(ts) {
  try {
    return new Date((ts || 0) * 1000).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch (_) {
    return "—";
  }
}

function renderLogs() {
  const wrap = $("#logList");
  if (!wrap) return;
  // Remember whether the user was at the bottom before replacing innerHTML;
  // otherwise one new log yanks them away from whatever they were reading.
  const atBottom = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 30;
  const logs = state.logs || [];
  const shown = Math.min(logs.length, 400);
  $("#logCount").textContent = `${shown} event${shown === 1 ? "" : "s"}`;
  if (!logs.length) {
    wrap.innerHTML = '<div class="empty-mini">No activity yet. Checks, recordings and errors show up here.</div>';
    return;
  }
  wrap.innerHTML = logs
    .slice(-400)
    .map((log) => {
      const level = String(log.level || "info").toLowerCase();
      return `<div class="log-row ${esc(level)}">
        <span class="log-time">${clockTime(log.ts)}</span>
        <span class="log-level">${esc(level.toUpperCase())}</span>
        <span class="log-msg">${esc(log.message)}</span>
      </div>`;
    })
    .join("");
  if (atBottom) wrap.scrollTop = wrap.scrollHeight;
}

/* ---------------------------------------------------------------- settings */
function fillSettings() {
  const s = state.settings || {};
  $("#setOutput").value = s.output_dir || "";
  $("#setFfmpeg").value = s.ffmpeg_path || "ffmpeg";
  $("#setBitrate").value = s.bitrate || "";
  $("#setEncoder").value = s.encoder || "auto";
  $("#setTelegram").checked = !!s.telegram;
  $("#setAutoRecord").checked = !!s.auto_record;
  $("#setNotifyAllLive").checked = !!s.notify_all_live;
  $("#setPoll").value = s.poll_interval ?? 90;
  $("#setMax").value = s.max_concurrent ?? 9;
  $("#setCheckConc").value = s.check_concurrency ?? 3;
  $("#setRateSaver").checked = s.rate_saver !== false;
  $("#setOfflineBackoff").value = s.offline_backoff_max ?? 900;
  $("#setUseTikrec").checked = s.use_tikrec !== false;
  $("#setProxy").value = s.proxy || "";
  $("#setWebhook").value = s.webhook_url || "";
  $("#setNotifyLive").checked = s.notify_on_live !== false;
  $("#setNotifyStart").checked = !!s.notify_on_start;
  $("#setNotifyFinish").checked = s.notify_on_finish !== false;
  $("#setNotifyError").checked = s.notify_on_error !== false;
  $("#setNotifySound").checked = s.notify_sound !== false;
  $("#setDuration").value = Math.round((s.max_recording_seconds || 0) / 60);
  $("#setMinFree").value = s.min_free_gb ?? 5;
  $("#setRetention").value = s.retention_days ?? 0;
  // Human-like requests (graceful defaults when a key is absent).
  $("#setFingerprintProfile").value = s.fingerprint_profile || "chrome136";
  $("#setLocale").value = s.locale || "en-US";
  $("#setHttp2").checked = s.http2_enabled !== false;
  $("#setTlsVersion").value = s.tls_version || "auto";
  $("#setTimeoutS").value = s.request_timeout_s ?? 15;
  $("#setMinGapMs").value = s.min_request_gap_ms ?? 500;
  $("#setGapJitterMs").value = s.gap_jitter_ms ?? 700;
  $("#setJitterProfile").value = s.jitter_profile || "lognormal";
  $("#setJitterCv").value = s.jitter_cv ?? 0.35;
  $("#setJitterMinS").value = s.jitter_min_s ?? 3;
  $("#setJitterMaxS").value = s.jitter_max_s ?? 25;
  $("#setPhaseSpread").checked = s.phase_spread !== false;
  $("#setSchedulerTick").value = s.scheduler_tick_s ?? 10;
  $("#setRespectRetryAfter").checked = s.respect_retry_after !== false;
  $("#setAdaptive").checked = s.adaptive_enabled !== false;
  $("#setMaxDetectDelay").value = s.max_detect_delay_s ?? 120;
  $("#setHumanWindow").checked = !!s.human_window_enabled;
  $("#setTheme").value = s.theme || "dark";
  document.body.dataset.theme = s.theme || "dark";
}

function _numValue(id, fallback, lo, hi) {
  const raw = Number($(id).value);
  const n = Number.isFinite(raw) ? raw : fallback;
  return Math.max(lo, Math.min(hi, n));
}

async function saveSettings() {
  if (
    $("#setNotifyAllLive").checked
    && "Notification" in window
    && Notification.permission === "default"
  ) {
    await Notification.requestPermission();
  }
  const jitterMin = _numValue("#setJitterMinS", 3, 0, 300);
  const payload = {
    output_dir: $("#setOutput").value.trim(),
    ffmpeg_path: $("#setFfmpeg").value.trim() || "ffmpeg",
    bitrate: $("#setBitrate").value.trim(),
    encoder: $("#setEncoder").value,
    telegram: $("#setTelegram").checked,
    auto_record: $("#setAutoRecord").checked,
    notify_all_live: $("#setNotifyAllLive").checked,
    poll_interval: Math.max(65, Number($("#setPoll").value) || 90),
    max_concurrent: Math.max(1, Math.min(16, Number($("#setMax").value) || 9)),
    check_concurrency: Math.max(1, Math.min(8, Number($("#setCheckConc").value) || 3)),
    rate_saver: $("#setRateSaver").checked,
    offline_backoff_max: Math.max(65, Math.min(7200, Number($("#setOfflineBackoff").value) || 900)),
    use_tikrec: $("#setUseTikrec").checked,
    proxy: ($("#setProxy").value || "").trim(),
    webhook_url: ($("#setWebhook").value || "").trim(),
    notify_on_live: $("#setNotifyLive").checked,
    notify_on_start: $("#setNotifyStart").checked,
    notify_on_finish: $("#setNotifyFinish").checked,
    notify_on_error: $("#setNotifyError").checked,
    notify_sound: $("#setNotifySound").checked,
    max_recording_seconds: Math.max(0, Number($("#setDuration").value) || 0) * 60,
    min_free_gb: Math.max(0, Number($("#setMinFree").value) || 0),
    retention_days: Math.max(0, Number($("#setRetention").value) || 0),
    fingerprint_profile: $("#setFingerprintProfile").value || "chrome136",
    locale: ($("#setLocale").value || "en-US").trim() || "en-US",
    http2_enabled: $("#setHttp2").checked,
    tls_version: $("#setTlsVersion").value || "auto",
    request_timeout_s: _numValue("#setTimeoutS", 15, 1, 120),
    min_request_gap_ms: Math.round(_numValue("#setMinGapMs", 500, 0, 5000)),
    gap_jitter_ms: Math.round(_numValue("#setGapJitterMs", 700, 0, 5000)),
    jitter_profile: $("#setJitterProfile").value || "lognormal",
    jitter_cv: _numValue("#setJitterCv", 0.35, 0, 2),
    jitter_min_s: jitterMin,
    jitter_max_s: Math.max(jitterMin, _numValue("#setJitterMaxS", 25, 0, 3600)),
    phase_spread: $("#setPhaseSpread").checked,
    scheduler_tick_s: Math.round(_numValue("#setSchedulerTick", 10, 1, 120)),
    respect_retry_after: $("#setRespectRetryAfter").checked,
    adaptive_enabled: $("#setAdaptive").checked,
    max_detect_delay_s: _numValue("#setMaxDetectDelay", 120, 65, 600),
    human_window_enabled: $("#setHumanWindow").checked,
    theme: $("#setTheme").value === "light" ? "light" : "dark",
  };
  try {
    const res = await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    state.settings = res.settings;
    document.body.dataset.theme = state.settings.theme || "dark";
    renderAccounts();
    toast("Settings saved", "success");
  } catch (e) {
    toast(e.message, "error");
  }
}

/* ----------------------------------------------------------------- engine */
function renderEngine() {
  const live = state.accounts.filter((a) => a.live).length;
  const rec = state.accounts.filter((a) => isRecording(a)).length;
  $("#engineLabel").textContent = rec ? "Recording" : live ? "Watching live" : "Engine ready";
  $("#engineMeta").textContent = `${rec} recording · ${live} live`;
  $("#engineDot").className = "dot " + (rec ? "live" : live ? "ok" : "");
  $(".engine-card").classList.toggle("on", rec > 0 || live > 0);
}

/* ------------------------------------------------------------------ render */
function renderAll() {
  renderHero();
  renderStrip();
  renderAccounts();
  renderSessions();
  renderWatchlist();
  renderEngine();
  renderStats();
}

/* -------------------------------------------------------------------- SSE */
let es = null;
function connectSSE() {
  if (es) try { es.close(); } catch (_) {}
  es = new EventSource("/api/events");
  es.onopen = () => $("#conn").classList.remove("off");
  es.onerror = () => {
    $("#conn").classList.add("off");
    try { es.close(); } catch (_) {}
    setTimeout(connectSSE, 2500);
  };
  es.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (_) { return; }
    handleEvent(msg);
  };
}

function handleEvent(msg) {
  switch (msg.type) {
    case "live_notification": {
      const title = msg.title || "TikTok LIVE";
      const body = msg.message || `@${msg.username || "creator"} is live.`;
      playBeep("live");
      if ("Notification" in window && Notification.permission === "granted") {
        new Notification(title, { body });
      } else {
        toast(body, "success");
      }
      break;
    }
    case "accounts":
      state.accounts = msg.accounts || state.accounts;
      pruneHeroStream();  // hero went offline or disappeared from the account list
      renderAccounts();
      renderStrip();
      renderWatchlist();
      renderSessions();
      renderEngine();
      renderHero();
      break;
    case "account": {
      const acc = msg.account;
      if (!acc) break;
      const i = state.accounts.findIndex((a) => a.username === acc.username);
      if (i >= 0) state.accounts[i] = acc; else state.accounts.push(acc);
      pruneHeroStream();  // don't keep playing a stream for an offline hero
      renderAccounts();
      renderStrip();
      renderWatchlist();
      renderSessions();
      renderEngine();
      renderHero();
      if (state.hero?.username === acc.username && acc.live && !heroStreamActive()
          && state.view === "hero" && state.page === "studio") playHero(acc, 0);
      break;
    }
    case "job": {
      const name = (msg.username || "").toLowerCase();
      if (msg.job) state.jobs[name] = msg.job;
      const acc = state.accounts.find((a) => a.username.toLowerCase() === name);
      if (acc && msg.job) {
        acc.job_status = msg.job.status;
        acc.elapsed = msg.job.elapsed;
        acc.bytes = msg.job.bytes_written;
        acc.recording = ["starting", "recording"].includes(msg.job.status);
        if (msg.job.status === "done") playBeep("info");
        else if (msg.job.status === "error") playBeep("error");
      }
      renderSessions();
      renderStrip();
      renderEngine();
      renderHero();
      break;
    }
    case "recordings":
      loadRecordings();
      break;
    case "stats":
      state.stats = msg.stats || state.stats;
      if (state.page === "stats") renderStats();
      break;
    case "log": {
      const log = msg.log;
      if (!log) break;
      state.logs.push(log);
      if (state.logs.length > 600) state.logs = state.logs.slice(-600);
      if (log.level === "error") toast(log.message, "error");
      if (state.page === "activity") renderLogs();
      break;
    }
  }
}

/* --------------------------------------------------------------- bootstrap */
async function bootstrap() {
  try {
    const data = await api("/api/bootstrap");
    state.accounts = data.accounts || [];
    state.settings = data.settings || {};
    state.stats = data.stats || state.stats;
    state.recordings = data.recordings || [];
    state.storageBytes = data.storage_bytes;
    state.logs = data.logs || [];
    $("#version").textContent = data.version || "7.7.1";
    fillSettings();
    renderAll();
    renderLogs();
    setView(state.view);
    connectSSE();
    const firstLive = state.accounts.find((a) => a.live);
    // setView("grid") tears the hero down (styles.css hides it in multiview),
    // so starting a hidden stream here would waste bandwidth. Grid tiles own
    // playback in that view.
    if (firstLive && studioVisible() && state.view === "hero") playHero(firstLive, 0);
  } catch (e) {
    toast(`Cannot reach the recorder: ${e.message}`, "error");
  }
}

/* ------------------------------------------------------------------ wiring */
$$(".nav-item").forEach((b) => b.addEventListener("click", () => go(b.dataset.page)));
$$("#viewSeg .seg-btn").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
$("#manageAccounts").addEventListener("click", () => go("accounts"));

async function addAccount() {
  const input = $("#quickAdd");
  const value = input.value.trim();
  if (!value) return;
  try {
    const res = await api("/api/accounts", { method: "POST", body: JSON.stringify({ username: value }) });
    input.value = "";
    toast(`Added @${res.account?.username || value}`, "success");
    setTimeout(async () => {
      try { await api(`/api/accounts/${encodeURIComponent(res.account.username)}/check`, { method: "POST" }); } catch (_) {}
    }, 600);
  } catch (e) {
    toast(e.message, "error");
  }
}
$("#addBtn").addEventListener("click", addAccount);
$("#quickAdd").addEventListener("keydown", (e) => { if (e.key === "Enter") addAccount(); });

function mvAddBusy(busy) {
  const input = $("#mvAddInput");
  const btn = $("#mvAddBtn");
  if (!input || !btn) return;
  input.disabled = busy;
  btn.disabled = busy;
  btn.textContent = busy ? "Adding…" : "Add";
  $("#mvAdd")?.classList.toggle("is-busy", busy);
  $("#mvAdd")?.setAttribute("aria-busy", busy ? "true" : "false");
}

/* Add an account without leaving Multiview. The backend resolves live status
   synchronously; a placeholder tile appears immediately so the wait is visible. */
async function quickAdd() {
  if (!studioVisible()) return;
  const input = $("#mvAddInput");
  const btn = $("#mvAddBtn");
  if (!input || !btn || btn.disabled) return;
  const raw = (input.value || "").trim();
  const key = userKey(raw);
  if (!key) return;
  if (state.pendingAdds.has(key)) {
    toast(`@${key} is already being checked…`, "warn");
    return;
  }
  const controller = new AbortController();
  state.addControllers.set(key, controller);
  state.pendingAdds.add(key);
  mvAddBusy(true);
  renderStrip();

  // Cancel deletes this token and aborts the fetch. Any late response or
  // AbortError is then ignored: no upsert, no input clearing, no toast.
  const isCurrent = () => state.addControllers.get(key) === controller;
  let addedKey = key;
  try {
    const res = await api("/api/accounts/quick-add", {
      method: "POST",
      body: JSON.stringify({ username: raw }),
      signal: controller.signal,  // api() forwards fetch options to fetch()
    });
    if (!isCurrent()) return;
    const acc = res?.account || null;
    addedKey = acc?.username ? userKey(acc.username) : key;
    if (acc) upsertAccount(acc);
    input.value = "";  // only clear after the backend accepted the account
    if (res?.live) {
      state.queuedAdds.delete(key);
      state.queuedAdds.delete(addedKey);
    } else if (acc) {
      state.queuedAdds.add(addedKey);  // offline, but visible as a queued tile
    }
    // Offline resolution keeps the same grid member, so settle the existing
    // tile instead of rebuilding (which would restart every live player).
    if (acc && !res?.live) settlePlaceholderTile([key, addedKey], acc.username);
    renderAccounts();
    renderWatchlist();
    renderEngine();
    const name = `@${acc?.username || key}`;
    if (res?.live) {
      toast(`${name} is live — ${res.added ? "added to" : "already in"} Multiview`, "success");
    } else {
      const note = res?.error ? ` (${res.error})` : "";
      toast(`${name} ${res.added ? "added, currently offline" : "already tracked, offline"}${note} — queued in Multiview`, "warn");
    }
  } catch (e) {
    if (!isCurrent()) return;  // an abort is expected after Cancel
    toast(e.message, "error");
  } finally {
    if (!isCurrent()) return;  // a newer add (or Cancel) owns the cleanup now
    state.addControllers.delete(key);
    state.pendingAdds.delete(key);
    state.pendingAdds.delete(addedKey);
    mvAddBusy(state.addControllers.size > 0);
    renderStrip();
    if (studioVisible()) input.focus();
  }
}

// Cancel a resolving tile immediately: mark it stale, abort the in-flight
// request, and remove the placeholder by re-rendering the grid.
function cancelQuickAdd(key) {
  const controller = state.addControllers.get(key);
  state.addControllers.delete(key);
  if (controller) controller.abort();
  state.pendingAdds.delete(key);
  mvAddBusy(state.addControllers.size > 0);
  renderStrip();
}

// Turn a "RESOLVING…" placeholder into the queued/offline variant in place,
// wiring the same Check/Remove handlers as a freshly rendered queued tile.
function settlePlaceholderTile(keys, username) {
  const tile = [...new Set(keys.filter(Boolean))]
    .map((k) => $(`.tile.video.is-pending[data-user="${CSS.escape(k)}"]`))
    .find(Boolean);
  if (!tile) return;
  tile.classList.remove("is-pending");
  tile.classList.add("is-queued");
  if (username) tile.dataset.user = username;
  tile.querySelector(".tile-spinner")?.remove();
  const badge = tile.querySelector(".tile-badge");
  if (badge) {
    badge.classList.remove("pending");
    badge.classList.add("offline");
    badge.innerHTML = "<i></i>OFFLINE";
  }
  const meta = tile.querySelector(".tile-meta");
  if (meta) meta.textContent = "Added — not live yet";
  const actions = tile.querySelector(".tile-actions");
  if (actions) {
    const key = userKey(username) || keys[0];
    actions.innerHTML =
      '<button data-check title="Check live status again">Check</button>' +
      '<button data-remove title="Remove this account">Remove</button>';
    actions.querySelector("[data-check]").addEventListener("click", (e) => {
      e.stopPropagation();
      checkQueuedAccount(key);
    });
    actions.querySelector("[data-remove]").addEventListener("click", (e) => {
      e.stopPropagation();
      removeQueuedAccount(key);
    });
  }
}

$("#mvAddBtn").addEventListener("click", quickAdd);
$("#mvAddInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); quickAdd(); }
});

async function checkQueuedAccount(key) {
  const acc = findAccount(key);
  if (!acc) return;
  // Update this tile in place: a retry must not tear down the other live
  // players in the grid.
  const tile = $(`.tile.video.is-queued[data-user="${CSS.escape(acc.username)}"]`);
  if (!tile || tile.classList.contains("is-pending")) return;
  const badge = tile.querySelector(".tile-badge");
  const meta = tile.querySelector(".tile-meta");
  tile.classList.add("is-pending");
  tile.insertAdjacentHTML("beforeend", '<div class="tile-spinner" aria-hidden="true"></div>');
  if (badge) badge.innerHTML = "<i></i>CHECKING…";
  if (meta) meta.textContent = "Checking TikTok…";
  tile.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  toast(`Checking @${acc.username}…`);
  try {
    const res = await api(`/api/accounts/${encodeURIComponent(acc.username)}/check`, { method: "POST" });
    const fresh = res?.account || null;
    if (fresh) upsertAccount(fresh);
    const live = fresh ? !!fresh.live : !!res?.live;
    if (live) {
      state.queuedAdds.delete(key);
      toast(`@${acc.username} is live — added to Multiview`, "success");
    } else {
      toast(`@${acc.username} is still offline`, "warn");
    }
    renderAccounts();
    renderWatchlist();
    renderEngine();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    if (tile.isConnected) {
      tile.classList.remove("is-pending");
      tile.querySelector(".tile-spinner")?.remove();
      if (badge) badge.innerHTML = "<i></i>OFFLINE";
      if (meta) meta.textContent = "Added — not live yet";
      tile.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
    renderStrip();  // only rebuilds when membership actually changed
  }
}

async function removeQueuedAccount(key) {
  state.pendingAdds.delete(key);
  state.queuedAdds.delete(key);
  renderStrip();  // optimistic: the tile disappears immediately
  const acc = findAccount(key);
  if (!acc) return;
  try {
    await api(`/api/accounts/${encodeURIComponent(acc.username)}`, { method: "DELETE" });
  } catch (e) {
    state.queuedAdds.add(key);
    renderStrip();
    toast(e.message, "error");
    return;
  }
  state.accounts = state.accounts.filter((a) => userKey(a.username) !== key);
  if (state.hero && userKey(state.hero.username) === key) {
    destroyPlayer();
    state.hero = null;
    renderHero();
  }
  renderAccounts();
  renderWatchlist();
  renderEngine();
  renderStrip();
  toast(`Removed @${acc.username}`);
}

$("#cookieAdd").addEventListener("click", async () => {
  const name = ($("#cookieName").value || "").trim();
  const raw = ($("#cookieJson").value || "").trim();
  if (!name || !raw) { toast("Enter a name and cookies JSON", "warn"); return; }
  let cookies;
  try { cookies = JSON.parse(raw); }
  catch (e) { toast("Invalid cookies JSON", "error"); return; }
  try {
    const res = await api("/api/cookie-profiles", {
      method: "POST",
      body: JSON.stringify({ name, cookies }),
    });
    $("#cookieName").value = "";
    $("#cookieJson").value = "";
    renderCookieProfiles(res.profiles);
    toast(`Profile "${name}" added`, "success");
  } catch (e) { toast(e.message, "error"); }
});

$("#heroRecord").addEventListener("click", () => {
  const acc = currentHero();
  if (acc) toggleRecord(acc);
});
$("#heroCheck").addEventListener("click", async () => {
  const acc = currentHero();
  if (!acc) return;
  toast(`Checking @${acc.username}…`);
  try {
    const res = await api(`/api/accounts/${encodeURIComponent(acc.username)}/check`, { method: "POST" });
    if (res.account?.live) playHero(res.account, 0, true);
  } catch (e) { toast(e.message, "error"); }
});
$("#heroTiktok").addEventListener("click", () => {
  const acc = currentHero();
  if (acc) window.open(`https://www.tiktok.com/@${encodeURIComponent(acc.username)}/live`, "_blank");
});
$("#quality").addEventListener("change", (e) => {
  const acc = currentHero();
  if (acc) playHero(acc, Number(e.target.value) || 0, true);
});
$("#audioToggle").addEventListener("click", async () => {
  const video = $("#hero");
  if (!state.audioEnabled) {
    state.audioEnabled = true;
    video.muted = false;
    video.volume = state.audioVolume;
    $("#heroHint").textContent = `${$("#quality").selectedOptions[0]?.textContent?.split(" · ")[0] || "Auto"} · audio on`;
    renderHero();
    // No loaded preview -> play() rejects with NotSupportedError, which is not
    // an autoplay-policy block. Keep the setting so the next stream is audible.
    // In grid mode the hero is deliberately destroyed/paused, so don't restart it.
    if (!video.currentSrc || state.view === "grid" || state.page !== "studio") return;
    try {
      await video.play();
    } catch (e) {
      state.audioEnabled = false;
      video.muted = true;
      renderHero();
      toast("The browser blocked audio playback. Click the speaker again when the stream is playing.", "warn");
    }
  } else {
    state.audioEnabled = false;
    video.muted = true;
    $("#heroHint").textContent = "Muted preview · click the speaker to listen";
    renderHero();
  }
});
$("#fullscreenBtn").addEventListener("click", () => {
  const stage = $("#heroStage");
  if (document.fullscreenElement) document.exitFullscreen();
  else stage.requestFullscreen?.();
});
async function checkAllAccounts(button) {
  const buttons = [$("#checkAllBtn"), $("#checkAllBtn2")].filter(Boolean);
  if (buttons.some((item) => item.disabled)) return;
  buttons.forEach((item) => { item.disabled = true; });
  try {
    await api("/api/check-all", { method: "POST" });
    toast(`Checking ${state.accounts.length} account${state.accounts.length === 1 ? "" : "s"}…`, "success");
    const until = Date.now() + 65000;
    const updateCooldown = () => {
      const remaining = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      buttons.forEach((item) => {
        item.textContent = remaining ? `Check all (${remaining}s)` : "Check all";
      });
      if (remaining) {
        window.setTimeout(updateCooldown, 250);
      } else {
        buttons.forEach((item) => { item.disabled = false; });
      }
    };
    updateCooldown();
  } catch (e) {
    toast(`Check all failed: ${e.message}`, "error");
    buttons.forEach((item) => { item.disabled = false; });
  }
}
$("#checkAllBtn").addEventListener("click", (e) => checkAllAccounts(e.currentTarget));
$("#checkAllBtn2").addEventListener("click", (e) => checkAllAccounts(e.currentTarget));
$("#openFolder").addEventListener("click", async () => {
  try { await api("/api/open-folder", { method: "POST" }); }
  catch (e) { toast(e.message, "error"); }
});
$("#recOptimizeAll").addEventListener("click", async () => {
  try {
    await api("/api/recordings/optimize-all", { method: "POST" });
    toast("Optimizing recordings in the background…", "info");
    setTimeout(loadRecordings, 1500);
  } catch (e) { toast(e.message, "error"); }
});
$("#exportRecs").addEventListener("click", () => { window.location.href = "/api/recordings/export"; });
$("#recSort").addEventListener("change", renderRecordings);
$("#recSelectAll").addEventListener("change", (e) => {
  const visible = state.recordings.filter((r) =>
    r.name.toLowerCase().includes(($("#recSearch").value || "").toLowerCase())
  );
  visible.forEach((rec) => e.target.checked
    ? state.selectedRecordings.add(rec.path)
    : state.selectedRecordings.delete(rec.path));
  renderRecordings();
});
$("#recBulkReveal").addEventListener("click", async () => {
  const paths = [...state.selectedRecordings];
  for (const path of paths) {
    try { await api("/api/recordings/reveal", { method: "POST", body: JSON.stringify({ path }) }); }
    catch (e) { toast(e.message, "error"); }
  }
});
$("#recBulkDelete").addEventListener("click", async () => {
  const paths = [...state.selectedRecordings];
  if (!paths.length || !confirm(`Delete ${paths.length} selected recording${paths.length === 1 ? "" : "s"}?`)) return;
  for (const path of paths) {
    try { await api("/api/recordings/delete", { method: "POST", body: JSON.stringify({ path }) }); }
    catch (e) { toast(e.message, "error"); }
  }
  state.selectedRecordings.clear();
  toast("Selected recordings deleted", "success");
  loadRecordings();
});
$("#playbackSpeed").addEventListener("change", (e) => {
  $("#recordingPlayer").playbackRate = Number(e.target.value) || 1;
});

/* ---------------------------------------------------------- scrub controls */
$("#jumpStart").addEventListener("click", () => {
  $("#recordingPlayer").pause(); updatePlayToggle(); seekTo(0);
});
$("#jumpEnd").addEventListener("click", () => {
  $("#recordingPlayer").pause(); updatePlayToggle(); seekTo(playerDuration());
});
$("#stepBack").addEventListener("click", () => stepFrames(-1));
$("#stepFwd").addEventListener("click", () => stepFrames(1));
$("#secondBack").addEventListener("click", () => stepSeconds(-1));
$("#secondFwd").addEventListener("click", () => stepSeconds(1));
$("#playToggle").addEventListener("click", togglePlay);
initPlayerZoom();
["play", "pause", "seeked", "timeupdate", "loadedmetadata"].forEach((evt) =>
  $("#recordingPlayer").addEventListener(evt, updateScrubber)
);
$("#recordingPlayer").addEventListener("play", updatePlayToggle);
$("#recordingPlayer").addEventListener("pause", updatePlayToggle);

const scrubTrack = $("#scrubTrack");
scrubTrack.addEventListener("mousemove", onScrubHover);
scrubTrack.addEventListener("mouseleave", () => {
  $("#scrubTooltip").style.display = "none";
  state.lastHoverTime = -1;
});
scrubTrack.addEventListener("mousedown", (ev) => {
  state.scrubbing = true;
  $("#recordingPlayer").pause();
  updatePlayToggle();
  seekTo(scrubFraction(ev) * playerDuration());
});
window.addEventListener("mousemove", (ev) => {
  if (state.scrubbing) seekTo(scrubFraction(ev) * playerDuration());
});
window.addEventListener("mouseup", () => { state.scrubbing = false; });

document.addEventListener("keydown", (e) => {
  if (!$("#playerModal").classList.contains("open")) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName || "") || e.target?.isContentEditable) return;
  const v = $("#recordingPlayer");
  const key = e.key.toLowerCase();
  if (e.key === " ") { e.preventDefault(); togglePlay(); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); e.shiftKey ? stepSeconds(-1) : stepFrames(-1); }
  else if (e.key === "ArrowRight") { e.preventDefault(); e.shiftKey ? stepSeconds(1) : stepFrames(1); }
  else if (key === "j") stepSeconds(-1);
  else if (key === "k") { v.pause(); updatePlayToggle(); }
  else if (key === "l") stepSeconds(1);
  else if (e.key === ",") stepFrames(-1);
  else if (e.key === ".") stepFrames(1);
  else if (e.key === "Home") { e.preventDefault(); v.pause(); updatePlayToggle(); seekTo(0); }
  else if (e.key === "End") { e.preventDefault(); v.pause(); updatePlayToggle(); seekTo(playerDuration()); }
  else if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomBy(ZOOM_FACTOR); }
  else if (e.key === "-" || e.key === "_") { e.preventDefault(); zoomBy(1 / ZOOM_FACTOR); }
  else if (e.key === "0") { e.preventDefault(); resetZoom(); }
  else if (key === "f") { e.preventDefault(); zoomToFill(); }
}, true);

$$("[data-close-player]").forEach((el) => el.addEventListener("click", closeRecordingPlayer));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("#playerModal").classList.contains("open")) closeRecordingPlayer();
});
$("#exportStats").addEventListener("click", () => {
  const kind = $("#exportStatsKind").value;
  window.location.href = `/api/stats/export?kind=${encodeURIComponent(kind)}`;
});
$("#resetRequests").addEventListener("click", async () => {
  try {
    await api("/api/request-stats/reset", { method: "POST" });
    loadRequestStats();
    toast("Request counters reset", "success");
  } catch (e) { toast(e.message, "error"); }
});
$("#refreshRecs").addEventListener("click", loadRecordings);
$("#recSearch").addEventListener("input", renderRecordings);
$("#saveSettings").addEventListener("click", saveSettings);
$("#healthBtn").addEventListener("click", async () => {
  try {
    const h = await api("/api/health");
    $("#healthText").textContent = `${h.free_gb} GB free · FFmpeg ${h.ffmpeg_available ? "ready" : "missing"} · ${h.encoder || "cpu"} · ${h.recording_jobs} recording`;
  } catch (e) { toast(e.message, "error"); }
});
$("#backupBtn").addEventListener("click", async () => {
  try { const r = await api("/api/backup", { method: "POST" }); toast(`Backup saved to ${r.path}`, "success"); }
  catch (e) { toast(e.message, "error"); }
});
$("#clearLogs").addEventListener("click", async () => {
  state.logs = [];
  renderLogs();
  try { await api("/api/logs/clear", { method: "POST" }); } catch (_) {}
});
$("#resetSettings").addEventListener("click", async () => {
  $("#setOutput").value = "";
  $("#setFfmpeg").value = "ffmpeg";
  $("#setBitrate").value = "";
  $("#setEncoder").value = "auto";
  $("#setTelegram").checked = false;
  $("#setAutoRecord").checked = false;
  $("#setNotifyAllLive").checked = false;
  $("#setPoll").value = 90;
  $("#setMax").value = 9;
  $("#setCheckConc").value = 3;
  $("#setRateSaver").checked = true;
  $("#setOfflineBackoff").value = 900;
  $("#setUseTikrec").checked = true;
  $("#setProxy").value = "";
  $("#setWebhook").value = "";
  $("#setNotifyLive").checked = true;
  $("#setNotifyStart").checked = false;
  $("#setNotifyFinish").checked = true;
  $("#setNotifyError").checked = true;
  $("#setNotifySound").checked = true;
  $("#setDuration").value = 0;
  $("#setMinFree").value = 5;
  $("#setRetention").value = 0;
  $("#setFingerprintProfile").value = "chrome136";
  $("#setLocale").value = "en-US";
  $("#setHttp2").checked = true;
  $("#setTlsVersion").value = "auto";
  $("#setTimeoutS").value = 15;
  $("#setMinGapMs").value = 500;
  $("#setGapJitterMs").value = 700;
  $("#setJitterProfile").value = "lognormal";
  $("#setJitterCv").value = 0.35;
  $("#setJitterMinS").value = 3;
  $("#setJitterMaxS").value = 25;
  $("#setPhaseSpread").checked = true;
  $("#setSchedulerTick").value = 10;
  $("#setRespectRetryAfter").checked = true;
  $("#setAdaptive").checked = true;
  $("#setMaxDetectDelay").value = 120;
  $("#setHumanWindow").checked = false;
  $("#setTheme").value = "dark";
  await saveSettings();
});
document.addEventListener("keydown", (e) => {
  if ($("#playerModal").classList.contains("open")) return;
  if (e.key === "/" && document.activeElement?.tagName !== "INPUT") {
    e.preventDefault();
    // In Multiview the top bar is hidden, so focus the inline add box.
    const target = state.view === "grid" ? $("#mvAddInput") : $("#quickAdd");
    if (target) target.focus();
  }
  if (e.key === "Escape") {
    document.activeElement?.blur();
  }
  if (e.altKey && e.key >= "1" && e.key <= "7") {
    // Keep in sync with the nav order in index.html (Alt+3 = Cookies).
    const pages = ["studio", "accounts", "cookies", "recordings", "stats", "activity", "settings"];
    go(pages[Number(e.key) - 1]);
  }
});

bootstrap();
