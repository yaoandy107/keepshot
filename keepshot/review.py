"""Generate a self-contained HTML review gallery for culled photos and videos."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>keepshot — __TITLE__</title>
<style>
  :root {
    color-scheme: dark;
    --ink: #f3f3f2;
    --muted: #aeaeae;
    --line: #343434;
    --accent: #ffad68;
    --pad: clamp(14px, 2vw, 36px);
    font: 14px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-variant-numeric: tabular-nums;
    background: #141414;
    color: var(--ink);
  }
  * { box-sizing: border-box }
  body, h1, dialog { margin: 0 }
  body:has(dialog[open]) { overflow: hidden }
  button, select {
    cursor: pointer; font: inherit; color: inherit; background: transparent;
    border: 0; border-radius: 5px; padding: 0 9px; min-height: 34px;
  }
  button, .row, nav, .actions, label { display: flex; align-items: center; gap: 8px }
  button { justify-content: center; font-weight: 500 }
  button:hover:enabled, label:hover { background: #303030; color: white }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px }
  button:disabled { opacity: .3; cursor: default }
  svg { width: 18px; height: 18px; flex: none; fill: none; stroke: currentColor;
        stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round }
  .row { justify-content: space-between }
  .muted, label, nav, .actions, small { color: var(--muted) }
  header { position: sticky; top: 0; z-index: 1; background: #191919;
           border-bottom: 1px solid var(--line); padding: 0 var(--pad) }
  .top { padding: 16px 0 8px }
  h1 { font-size: 20px; letter-spacing: -.025em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
  .brand { color: var(--accent); width: 26px; height: 26px; margin-right: 4px }
  .spacer { flex: 1 }
  #exportBtn, #finishBtn { background: var(--ink); color: #161616; padding: 0 14px; font-size: 13px; font-weight: 600; flex: none }
  #exportBtn:hover:enabled, #finishBtn:hover:enabled { background: #ddd; color: #161616 }
  #done { color: #88deb0; font-size: 14px; font-weight: 550; padding: 4px 0 10px; overflow-wrap: anywhere }
  nav { gap: 20px }
  nav button { position: relative; min-height: 48px; padding: 0; border-radius: 0 }
  nav button:hover:enabled { background: transparent }
  nav [aria-pressed=true] { color: white }
  nav [aria-pressed=true]::after { content: ""; position: absolute; inset: auto 0 -1px; height: 2px; background: var(--accent) }
  nav span { font-size: 12px; color: var(--muted) }
  label { border-radius: 5px; padding-left: 8px; gap: 0; font-size: 13px }
  select { padding: 0 4px }
  option { background: #222 }
  #density { color: var(--muted); border-left: 1px solid var(--line); border-radius: 0 }
  #density[aria-pressed=true] { color: var(--accent) }
  #storage { color: var(--accent); font-size: 13px }
  main { --size: 290px; display: grid; grid-template-columns: repeat(auto-fill,minmax(min(100%,var(--size)),1fr));
         gap: 22px 14px; padding: 20px var(--pad) 60px }
  main.compact { --size: 220px }
  article { min-width: 0 }
  .thumb { width: 100%; aspect-ratio: 3/2; background: #0b0b0b; padding: 0; cursor: zoom-in; overflow: hidden }
  .thumb:hover:enabled { outline: 1px solid #aaa; outline-offset: 2px; background: #0b0b0b }
  img { display: block; width: 100%; height: 100%; object-fit: contain; min-height: 0 }
  .caption { margin-top: 7px }
  .file { font-size: 13px; font-weight: 550; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
  .details { font-size: 12px; color: var(--muted); padding: 0 2px; gap: 5px; flex-wrap: wrap; overflow-wrap: anywhere }
  .details svg { width: 14px; height: 14px }
  .details .row { white-space: nowrap }
  .thumb, #strip button { position: relative; isolation: isolate }
  .badge { position: absolute; z-index: 1; left: 8px; top: 8px; display: flex; align-items: center; gap: 4px;
           background: #101010ed; color: var(--tone); font-size: 12px; font-weight: 600;
           padding: 3px 7px; border-radius: 4px }
  .badge svg { width: 15px; height: 15px; stroke-width: 2.5 }
  [data-state=reject] .thumb img { opacity: .58 }
  [data-state=reject] .thumb:is(:hover,:focus-visible) img { opacity: 1 }
  #strip .badge { top: auto; bottom: 2px; left: 2px; padding: 2px }
  .vbadge { position: absolute; z-index: 1; right: 8px; bottom: 8px; display: flex; align-items: center; gap: 3px;
            background: #101010d9; color: var(--ink); font-size: 12px; font-weight: 600; padding: 2px 6px 2px 4px; border-radius: 4px }
  .vbadge svg { width: 13px; height: 13px; fill: currentColor; stroke: none }
  #strip .vbadge { right: 2px; bottom: 2px; padding: 1px 3px }
  #strip .vbadge span { display: none }
  .noposter { display: grid; place-items: center; width: 100%; height: 100%; color: var(--muted); font-size: 12px }
  .media { position: relative; height: 100%; min-height: 0; display: grid; place-items: center }
  .media > img, .media > video { grid-area: 1/1; width: 100%; height: 100%; object-fit: contain; min-height: 0; background: #080808 }
  .media > [hidden] { display: none }
  #lbNote { grid-area: 1/1; align-self: end; margin-bottom: 16px; background: #101010e6; padding: 6px 12px;
            border-radius: 5px; font-size: 13px; color: var(--muted); text-align: center }
  #edits { color: var(--accent); white-space: nowrap; font-size: 13px }
  #undo { flex: none }
  #summary, #position, #lbClose { white-space: nowrap }
  #position { font-size: 13px }
  h2 { grid-column: 1/-1; font-size: 14px; margin: 0; padding-top: 12px;
       border-top: 1px solid var(--line); font-weight: 550 }
  h2:first-child { padding: 0; border: none }
  h2 span { font-weight: 400; margin-left: 8px; color: var(--muted) }
  .actions { gap: 3px }
  .actions button { min-height: 32px; min-width: 32px; padding: 0 6px }
  [data-act=keep], [data-state=keep] .badge, [data-filter=keep] span { color: var(--tone); --tone: #88deb0 }
  [data-act=reject], [data-state=reject] .badge, [data-filter=reject] span { color: var(--tone); --tone: #ff9892 }
  .actions button[aria-pressed=true] { color: var(--tone); background: color-mix(in srgb,var(--tone) 15%,transparent) }
  .actions button[aria-pressed=false] { color: var(--muted) }
  .actions button:hover:enabled { color: var(--tone) }
  #empty { text-align: center; padding: 12vh 0 }
  #empty button { margin: auto; color: var(--accent) }
  footer { padding: 0 var(--pad) 26px; color: var(--muted); font-size: 12px }
  dialog { width: 100%; height: 100%; max-width: none; max-height: none; background: #101010;
           color: inherit; padding: 0; border: none }
  dialog[open] { display: flex; flex-direction: column }
  dialog > .row { padding: 10px var(--pad); flex: none }
  #lbTitle { font-size: 15px }
  .stage { display: grid; grid-template-columns: 48px minmax(0,1fr) 48px; grid-template-rows: minmax(0,1fr);
           align-items: center; flex: 1; min-height: 0; background: #080808 }
  .stage button { min-height: 52px }
  .stage svg { width: 24px; height: 24px }
  .film { display: flex; justify-content: center; align-items: center; flex: none; padding: 0 var(--pad) }
  .film[hidden] { display: none }
  .film > button { flex: none; font-size: 13px; min-height: 44px }
  #strip { display: flex; gap: 9px; overflow-x: auto; padding: 12px; overscroll-behavior-x: contain }
  #strip:empty { display: none }
  #strip button { padding: 0; width: 96px; height: 64px; background: #050505; flex: none; border-radius: 2px }
  #strip [aria-current=true] { outline: 2px solid var(--accent); outline-offset: 1px }
  .bottom { border-top: 1px solid var(--line); gap: 12px }
  #info { font-size: 13px; overflow-wrap: anywhere; max-height: 17vh; overflow: auto }
  #info div { color: var(--muted); margin-top: 3px }
  dialog .actions button { padding: 0 12px; min-height: 40px }
  kbd { font-family: inherit; font-size: 12px; border: 1px solid #555; border-radius: 4px; padding: 1px 5px }
  @media (max-width: 780px) {
    .toolbar { flex-wrap: wrap; gap: 0 }
    nav { width: 100%; justify-content: space-between; gap: 4px; font-size: 13px }
    nav button { min-height: 40px; gap: 4px }
    .tools { width: 100%; justify-content: start; margin: 5px 0 }
    label { padding-left: 0 }
    #density { border: 0 }
    .bottom { flex-direction: column }
    #info { text-align: center }
    #summary, kbd, .film > button span { display: none }
    .film { padding: 0 }
    #strip button { width: 75px; height: 50px }
    #undo { padding: 0 4px }
    .top { gap: 5px }
    .tools label { margin-left: auto; min-width: 0 }
    select { min-width: 0 }
    .actions button { flex: none }
    .compact .details { gap: 2px }
    .stage { grid-template-columns: 34px minmax(0,1fr) 34px }
    .actions button { min-height: 40px; min-width: 40px }
    dialog .actions button { padding: 0 8px; gap: 4px }
    main.compact { --size: 43%; gap: 14px 8px }
    .compact .caption { flex-direction: column; gap: 4px; align-items: start }
    .compact .file { max-width: 100% }
  }
  @media (max-width: 400px) {
    nav svg, #exportBtn svg, #finishBtn svg { display: none }
    nav { font-size: 12px }
    nav span { font-size: 11px }
    h1 { font-size: 17px }
    #exportBtn, #finishBtn { padding: 0 8px }
  }
  @media (max-height: 500px) {
    #strip button { width: 60px; height: 40px }
    #strip { padding: 6px }
    #info div { display: none }
    dialog > .row { padding: 3px 10px }
    .bottom { flex-direction: row }
    header { position: static }
  }
</style>
</head>
<body>
<svg style="display:none" aria-hidden="true">
  <defs>
    <path id="keep" d="M4 12l5 5L20 6"/>
    <path id="reject" d="M6 6l12 12M6 18L18 6"/>
    <path id="group" d="M6 4h15v13H6zM3 8v12h14"/>
    <path id="back" d="M5 5v14M19 5l-8 7 8 7"/>
    <path id="forward" d="M19 5v14M5 5l8 7-8 7"/>
    <path id="play" d="M7 4.5v15l12-7.5z"/>
  </defs>
</svg>
<header>
  <div class="row top">
    <svg class="brand" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/>
      <path d="M6 4l5 8.66M16 3l-5 8.66M22 11H12M18 20l-5-8.66M8 21l5-8.66M2 13h10"/>
    </svg>
    <h1>__TITLE__</h1>
    <span class="muted" id="summary"></span>
    <div class="spacer"></div>
    <button id="exportBtn"><svg viewBox="0 0 24 24"><path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg>Export picks.json</button>
    <button id="finishBtn" hidden></button>
  </div>
  <div id="done" role="status" hidden></div>
  <div id="storage" role="status"></div>
  <div class="row toolbar">
    <nav aria-label="Filter photos">
      <button data-filter="all">All <span></span></button>
      <button data-filter="keep">Keep <span></span></button>
      <button data-filter="reject">Reject <span></span></button>
      <button data-filter="groups"><svg viewBox="0 0 24 24"><use href="#group"/></svg>Groups <span></span></button>
      <button data-filter="videos" hidden><svg viewBox="0 0 24 24"><use href="#play"/></svg>Videos <span></span></button>
    </nav>
    <div class="row tools">
      <span id="edits" role="status"></span>
      <button id="undo" title="Undo last change (Z)" disabled>Undo</button>
      <label><svg viewBox="0 0 24 24"><path d="M6 4v16l-3-3m3 3 3-3M11 6h10m-10 5h7m-7 5h4"/></svg>
        <select id="sortSelect" aria-label="Sort photos">
          <option value="time">Capture time</option>
          <option value="confidence">Keep confidence</option>
        </select>
      </label>
      <button id="density" aria-label="Compact grid" title="Compact grid" aria-pressed="false">
        <svg viewBox="0 0 24 24"><path d="M3 3h18v18H3zM9 3v18m6-18v18M3 9h18M3 15h18"/></svg>
      </button>
    </div>
  </div>
</header>
<main id="grid"></main>
<div id="empty" hidden><p>No photos in this view</p><button id="reset">Show all photos</button></div>
<footer id="run"></footer>
<dialog id="lightbox" aria-labelledby="lbTitle">
  <div class="row">
    <strong class="file" id="lbTitle"></strong>
    <span id="position" class="muted"></span>
    <button id="lbClose">Close <kbd>Esc</kbd></button>
  </div>
  <div class="stage">
    <button id="lbPrev" aria-label="Previous photo" title="Previous photo (←)"><svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg></button>
    <div class="media">
      <img id="lbImg" alt="">
      <video id="lbVideo" controls playsinline muted preload="metadata" hidden></video>
      <div id="lbNote" hidden></div>
    </div>
    <button id="lbNext" aria-label="Next photo" title="Next photo (→)"><svg viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></svg></button>
  </div>
  <div class="film" hidden>
    <button id="prevGroup" aria-label="Previous group" title="Previous group (↑)"><svg viewBox="0 0 24 24"><use href="#back"/></svg><span>Prev group</span></button>
    <div id="strip" role="group" aria-label="All frames in group"></div>
    <button id="nextGroup" aria-label="Next group" title="Next group (↓)"><span>Next group</span><svg viewBox="0 0 24 24"><use href="#forward"/></svg></button>
  </div>
  <div class="row bottom">
    <div id="info"></div>
    <div class="row">
      <button id="lbUndo" disabled>Undo <kbd>Z</kbd></button>
      <div id="lbActions" class="actions"></div>
    </div>
  </div>
</dialog>
<script>
const DATA = __DATA_JSON__;
// Set only when served by `keepshot` live review; null in the static review.html file.
const LIVE = __LIVE_JSON__;
const STORAGE_KEY = "keepshot:" + DATA.run_id;
const DECISIONS = ["keep", "reject"];

// Filenames and notes are untrusted text: escape before putting them in HTML.
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}
// Relative thumbnail path -> URL (handles spaces, #, ? in filenames).
function thumbUrl(rel) {
  return rel.split("/").map(encodeURIComponent).join("/");
}
const isVideo = p => p.kind === "video";
// Opaque /media/<id> URL for a video, only available in live review.
function mediaUrl(p) {
  const id = LIVE && LIVE.media ? LIVE.media[p.name] : null;
  return id ? "/media/" + encodeURIComponent(id) : null;
}
function fmtDuration(s) {
  if (s == null || !isFinite(s)) return "";
  const t = Math.round(s), h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), sec = t % 60;
  const ss = String(sec).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}
function poster(p, lazy = true) {
  const img = p.thumb_rel
    ? `<img src="${esc(thumbUrl(p.thumb_rel))}"${lazy ? ' loading="lazy"' : ""} alt="${esc(p.name)}">`
    : `<span class="noposter">${esc(p.name)}</span>`;
  const dur = fmtDuration(p.duration_s);
  return img + (isVideo(p)
    ? `<span class="vbadge" aria-hidden="true">${icon("play")}${dur ? `<span>${esc(dur)}</span>` : ""}</span>`
    : "");
}

// Normalize any non-reject decision to keep, then restore local edits.
let saved = {};
try {
  const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) saved = parsed;
} catch {}
DATA.photos.forEach(p => {
  p.decision = p.decision === "reject" ? "reject" : "keep";
  p.original = p.decision;
  if (Object.hasOwn(saved, p.name) && DECISIONS.includes(saved[p.name])) p.decision = saved[p.name];
});

const $ = id => document.getElementById(id);
const grid = $("grid");
const lightbox = $("lightbox");
const filters = document.querySelectorAll("[data-filter]");
const chronological = (a, b) => a.captured_at.localeCompare(b.captured_at) || a.name.localeCompare(b.name);
const groups = new Map();
for (const p of [...DATA.photos].sort(chronological)) {
  const gid = p.cluster_id ?? 0;
  p._gid = gid;
  if (!groups.has(gid)) groups.set(gid, []);
  groups.get(gid).push(p);
}
const inGroup = p => groups.get(p._gid).length > 1;
const groupCount = [...groups.values()].filter(frames => frames.length > 1).length;
const videoCount = DATA.photos.filter(isVideo).length;
document.querySelector('[data-filter="videos"]').hidden = !videoCount;
const cards = new Map();
const changes = [];
let groupStarts = [];
let anchor = null;
let currentFilter = "all";
let visiblePhotos = [];
let current = null;
let finishing = false;
let finished = false;

$("summary").textContent = `·  ${DATA.photos.length - videoCount} photos` + (videoCount ? ` · ${videoCount} videos` : "");
$("run").textContent = `${DATA.model} · Estimated cost $${Number(DATA.estimated_cost_usd || 0).toFixed(4)}`;

function saveEdits() {
  const map = Object.fromEntries(DATA.photos.filter(p => p.decision !== p.original).map(p => [p.name, p.decision]));
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(map));
    $("storage").textContent = "";
  } catch {
    $("storage").textContent = "Local saving unavailable. Export picks.json before closing.";
  }
}

function renderSummary() {
  const counts = {all: DATA.photos.length, keep: 0, reject: 0, groups: groupCount, videos: videoCount};
  for (const p of DATA.photos) counts[p.decision]++;
  for (const btn of filters) {
    btn.setAttribute("aria-pressed", btn.dataset.filter === currentFilter);
    btn.querySelector("span").textContent = counts[btn.dataset.filter];
  }
  const edits = DATA.photos.filter(p => p.decision !== p.original).length;
  $("edits").textContent = edits ? edits + (edits === 1 ? " edit" : " edits") : "";
  $("undo").disabled = $("lbUndo").disabled = !changes.length || finished;
  if (LIVE && !finishing && !finished) $("finishBtn").textContent = `Finish (${counts.keep})`;
  $("empty").hidden = visiblePhotos.length > 0;
  $("reset").hidden = currentFilter === "all";
}

function icon(id) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#${id}"/></svg>`;
}
function actions(p, expanded = false) {
  return DECISIONS.map(d => {
    const label = d[0].toUpperCase() + d.slice(1);
    return `<button data-act="${d}"${finished ? " disabled" : ""} aria-pressed="${p.decision === d}" title="${label}" aria-label="${label}">
      ${icon(d)}${expanded ? `${label} <kbd>${label[0]}</kbd>` : ""}
    </button>`;
  }).join("");
}

function groupLabel(p) {
  const frames = groups.get(p._gid);
  return `Group ${Number(p._gid) + 1} · ${frames.indexOf(p) + 1}/${frames.length}`;
}

function badge(p, compact = false) {
  return `<span class="badge" aria-hidden="true">${icon(p.decision)}${compact ? "" : p.decision === "keep" ? "Keep" : "Reject"}</span>`;
}

function render() {
  visiblePhotos = DATA.photos.filter(p => currentFilter === "all" ||
    (currentFilter === "groups" ? inGroup(p) : currentFilter === "videos" ? isVideo(p) : p.decision === currentFilter));
  visiblePhotos.sort($("sortSelect").value === "confidence"
    ? (a, b) => (b.keep_prob ?? 0) - (a.keep_prob ?? 0) : chronological);
  // Preserve the sort order of the first matching frame in each group.
  const starts = new Map();
  for (const p of visiblePhotos) {
    if (inGroup(p) && !starts.has(p._gid)) starts.set(p._gid, p);
  }
  groupStarts = [...starts.values()];
  if (currentFilter === "groups") {
    groupStarts = groupStarts.map(p => groups.get(p._gid)[0]);
    visiblePhotos = groupStarts.flatMap(p => groups.get(p._gid));
  }
  renderSummary();
  cards.clear();
  grid.replaceChildren();
  for (const p of visiblePhotos) {
    const card = document.createElement("article");
    card.setAttribute("aria-label", p.name);
    cards.set(p, card);
    card.dataset.state = p.decision;
    if (currentFilter === "groups" && groups.get(p._gid)[0] === p) {
      const heading = document.createElement("h2");
      heading.innerHTML = `Group ${Number(p._gid) + 1} <span>${groups.get(p._gid).length} ${isVideo(p) ? "takes" : "frames"}</span>`;
      grid.append(heading);
    }
    const pct = Math.round((p.keep_prob ?? 0) * 100);
    card.innerHTML = `
      <button class="thumb" aria-label="Open ${esc(p.name)}">
        ${badge(p)}
        ${poster(p)}
      </button>
      <div class="row caption">
        <span class="file" title="${esc(p.name)}">${esc(p.name)}</span>
        <div class="actions">${actions(p)}</div>
      </div>
      <div class="row details">
        ${inGroup(p) ? `<span class="row">
          ${icon("group")} ${esc(groupLabel(p))}</span>` :
          `<span>${esc(p.captured_at.replace("T", " "))}</span>`}
        <span title="Original suggestion">${p.evaluation_status && p.evaluation_status !== "evaluated" ? "" : "AI · "}${esc(p.note) || `Keep ${pct}%`}</span>
      </div>
    `;
    card.querySelector(".thumb").onclick = () => {
      anchor = current = p;
      updateLightbox();
      lightbox.showModal();
      centerFrame();
    };
    card.querySelectorAll("[data-act]").forEach(btn => {
      btn.onclick = () => setDecision(p, btn.dataset.act);
    });
    grid.append(card);
  }
}

function mark(container, decision) {
  for (const btn of container.querySelectorAll("[data-act]")) {
    btn.setAttribute("aria-pressed", btn.dataset.act === decision);
  }
}

function setDecision(p, decision) {
  if (finished || p.decision === decision) return;
  changes.push({p, previous: p.decision});
  p.decision = decision;
  saveEdits();
  if (DECISIONS.includes(currentFilter)) {
    const index = visiblePhotos.indexOf(p);
    render();
    // A comparison frame may just have entered the filtered view.
    const next = index < 0 ? p : visiblePhotos[Math.min(index, visiblePhotos.length - 1)];
    if (lightbox.open) {
      if (next) show(next);
      else lightbox.close();
    } else {
      focusCard(next);
    }
  } else {
    const card = cards.get(p);
    if (card) {
      card.dataset.state = decision;
      card.querySelector(".badge").outerHTML = badge(p);
      mark(card, decision);
    }
    renderSummary();
    if (lightbox.open) updateLightbox();
  }
}

function focusCard(p) {
  (cards.get(p)?.querySelector(".thumb") || $("reset")).focus();
}

function undo() {
  if (finished || !changes.length) return;
  const {p, previous} = changes.pop();
  p.decision = previous;
  saveEdits();
  if ((DECISIONS.includes(currentFilter) && currentFilter !== previous) ||
      (currentFilter === "groups" && !inGroup(p))) {
    currentFilter = "all";
  }
  render();
  if (lightbox.open) show(p);
  else focusCard(p);
}

$("undo").onclick = $("lbUndo").onclick = undo;

function centerFrame() {
  $("strip").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest", inline:"center"});
}

function show(p) {
  if (!p) return;
  current = p;
  if (cards.has(p)) anchor = p;
  updateLightbox();
}

function groupTarget(offset) {
  const i = groupStarts.findIndex(p => p._gid === current._gid);
  if (i >= 0) return groupStarts[i + offset];
  for (let j = visiblePhotos.indexOf(anchor) + offset; visiblePhotos[j]; j += offset) {
    if (inGroup(visiblePhotos[j])) return visiblePhotos[j];
  }
}

// Show `p` in the lightbox stage. A video keeps playing untouched when re-rendered for the
// same clip (e.g. after K/R); switching between takes of one group carries over currentTime.
let shownMedia = null;
function showMedia(p) {
  if (shownMedia === p) return;
  const prev = shownMedia;
  shownMedia = p;
  const video = $("lbVideo"), img = $("lbImg"), note = $("lbNote");
  const url = isVideo(p) ? mediaUrl(p) : null;
  let carry = null;
  if (!video.hidden && video.getAttribute("src")) {
    if (url && prev && prev._gid === p._gid && isVideo(prev)) carry = video.currentTime;
    video.pause();
  }
  if (url) {
    img.hidden = true;
    img.removeAttribute("src");
    video.hidden = false;
    video.poster = p.thumb_rel ? thumbUrl(p.thumb_rel) : "";
    video.src = url;
    if (carry) {
      video.addEventListener("loadedmetadata", () => {
        const d = video.duration;
        video.currentTime = isFinite(d) ? Math.min(carry, Math.max(0, d - 0.05)) : carry;
      }, {once: true});
    }
    note.hidden = true;
  } else {
    stopVideo();
    img.hidden = false;
    if (p.thumb_rel) img.src = thumbUrl(p.thumb_rel);
    else img.removeAttribute("src");
    note.hidden = !isVideo(p);
    note.textContent = isVideo(p)
      ? `Video${p.duration_s != null ? " · " + fmtDuration(p.duration_s) : ""}. Playback needs live review: run keepshot on this folder.`
      : "";
  }
}
function stopVideo() {
  const video = $("lbVideo");
  video.pause();
  video.removeAttribute("src");
  video.removeAttribute("poster");
  video.load();  // release the connection to the server
  video.hidden = true;
}

function updateLightbox() {
  const p = current;
  const index = visiblePhotos.indexOf(anchor);
  showMedia(p);
  $("lbImg").alt = $("lbTitle").textContent = p.name;
  $("position").textContent = p === anchor ? `${index + 1} / ${visiblePhotos.length}` : "Comparing";
  $("lbPrev").disabled = index === 0;
  $("lbNext").disabled = index === visiblePhotos.length - 1;
  $("prevGroup").disabled = !groupTarget(-1);
  $("nextGroup").disabled = !groupTarget(1);
  const aiNote = p.note && (p.evaluation_status && p.evaluation_status !== "evaluated" ? p.note : "AI · " + p.note);
  const notes = [p.captured_at.replace("T", " "), isVideo(p) && fmtDuration(p.duration_s), aiNote].filter(Boolean);
  $("info").innerHTML = `${esc(inGroup(p) ? groupLabel(p) : p.name)}${p.decision !== p.original ? " · Edited" : ""}
    <div>${esc(notes.join(" · "))}</div>`;
  const strip = $("strip");
  const focusInStrip = strip.contains(document.activeElement);
  strip.parentElement.hidden = !inGroup(p) && !groupStarts.length;
  const frames = inGroup(p) ? groups.get(p._gid) : [];
  if (strip.dataset.group !== String(p._gid)) {
    strip.dataset.group = String(p._gid);
    strip.replaceChildren();
    for (const frame of frames) {
      const btn = document.createElement("button");
      btn.innerHTML = poster(frame, false);
      btn.onclick = () => show(frame);
      strip.append(btn);
    }
  }
  frames.forEach((frame, i) => {
    const btn = strip.children[i];
    btn.setAttribute("aria-current", frame === p);
    if (btn.dataset.state !== frame.decision) {
      btn.dataset.state = frame.decision;
      btn.title = frame.name + " · " + frame.decision;
      btn.setAttribute("aria-label", btn.title);
      btn.querySelector(".badge")?.remove();
      btn.insertAdjacentHTML("beforeend", badge(frame, true));
    }
  });
  if (focusInStrip) strip.children[frames.indexOf(p)]?.focus();
  centerFrame();
  mark($("lbActions"), p.decision);
}

function move(offset) {
  show(visiblePhotos[visiblePhotos.indexOf(anchor) + offset]);
}

$("prevGroup").onclick = () => show(groupTarget(-1));
$("nextGroup").onclick = () => show(groupTarget(1));

for (const btn of filters) {
  btn.onclick = () => {
    currentFilter = btn.dataset.filter;
    render();
    window.scrollTo(0, 0);
  };
}
$("reset").onclick = () => filters[0].click();
$("sortSelect").onchange = () => { render(); window.scrollTo(0, 0); };
$("density").onclick = () => {
  $("density").setAttribute("aria-pressed", grid.classList.toggle("compact"));
};
function picks() {
  return {
    keep: DATA.photos.filter(p => p.decision === "keep").map(p => p.name),
    reject: DATA.photos.filter(p => p.decision === "reject").map(p => p.name),
  };
}
$("exportBtn").onclick = () => {
  const payload = {source_dir: DATA.source_dir, ...picks()};
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "picks.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};

if (LIVE) {
  $("finishBtn").hidden = false;
  $("exportBtn").hidden = true;
}
$("finishBtn").onclick = async () => {
  if (finishing || finished) return;
  const btn = $("finishBtn");
  finishing = btn.disabled = true;
  btn.textContent = "Saving…";
  try {
    const res = await fetch("/api/finish", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Keepshot-Token": LIVE.token},
      body: JSON.stringify(picks()),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `server replied ${res.status}`);
    finished = true;
    if (lightbox.open) lightbox.close();
    const n = Number(data.saved) || 0;
    const photos = videoCount ? (n === 1 ? "file" : "files") : (n === 1 ? "photo" : "photos");
    $("done").textContent = data.dest
      ? `Saved ${n} ${photos} to ${data.dest}. You can close this tab.`
      : `Saved ${n} Keep ${photos}. You can close this tab.`;
    $("done").hidden = false;
    $("storage").textContent = "";
    btn.textContent = "Finished";
    render();
    document.querySelectorAll("[data-act]").forEach(b => { b.disabled = true; });
  } catch (err) {
    btn.disabled = false;
    $("storage").textContent = `Could not finish: ${err.message}. Try again, or export picks.json as a backup.`;
    $("exportBtn").hidden = false;
  } finally {
    finishing = false;
    renderSummary();
  }
};

$("lbPrev").onclick = () => move(-1);
$("lbNext").onclick = () => move(1);
$("lbActions").innerHTML = actions({}, true);
$("lbActions").querySelectorAll("[data-act]").forEach(btn => {
  btn.onclick = () => setDecision(current, btn.dataset.act);
});
$("lbClose").onclick = () => lightbox.close();
lightbox.onclose = () => {
  stopVideo();
  shownMedia = null;
  focusCard(anchor);
  anchor = current = null;
};

window.addEventListener("keydown", e => {
  if (e.target.tagName === "SELECT") return;
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "z" && !e.repeat) {
    e.preventDefault();
    return undo();
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key.toLowerCase() === "z" && !e.repeat) return undo();
  if (!lightbox.open) return;
  if (e.key === " " && isVideo(current) && !$("lbVideo").hidden) {
    // Let the focused <video> handle its own Space to avoid a double toggle.
    if (e.target === $("lbVideo")) return;
    e.preventDefault();
    const video = $("lbVideo");
    if (video.paused) video.play().catch(() => {});
    else video.pause();
    return;
  }
  if (e.key.startsWith("Arrow")) e.preventDefault();
  if (e.key === "ArrowDown") return show(groupTarget(1));
  if (e.key === "ArrowUp") return show(groupTarget(-1));
  if ($("strip").contains(e.target) && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
    const frames = groups.get(current._gid);
    const i = frames.indexOf(current) + (e.key === "ArrowRight" ? 1 : -1);
    if (frames[i]) { show(frames[i]); return; }
  }
  if (e.key === "ArrowRight") move(1);
  else if (e.key === "ArrowLeft") move(-1);
  else if (!e.repeat) {
    const decision = DECISIONS.find(d => d[0] === e.key.toLowerCase());
    if (decision) setDecision(current, decision);
  }
});

render();
</script>
</body>
</html>
"""


def _script_safe_json(data: Any) -> str:
    """JSON that cannot terminate the surrounding <script> element (e.g. a `</script>` filename)."""
    return json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_review_html(payload: dict[str, Any], live: dict[str, Any] | None = None) -> str:
    """Render the gallery. `live` (e.g. the session token) is only passed by the local server."""
    title = html.escape(Path(payload["source_dir"]).name or "Photos")
    before, after = HTML_TEMPLATE.split("__DATA_JSON__")
    return (
        before.replace("__TITLE__", title)
        + _script_safe_json(payload)
        + after.replace("__LIVE_JSON__", _script_safe_json(live))
    )


def write_review_html(out_dir: Path, payload: dict[str, Any]) -> Path:
    html_path = out_dir / "review.html"
    html_path.write_text(render_review_html(payload), encoding="utf-8")
    return html_path
