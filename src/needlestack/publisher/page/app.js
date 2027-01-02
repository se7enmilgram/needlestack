// The reference page (docs/page.md). Reads, from this site: catalog.json and covers/ (what the publisher writes).
// From the public component, when it answers: /api/now and /api/events (what's playing), /api/plays.json (play
// counts between publishes), /live.mp3 (the stream), /recent.rss (a link) and
// /api/presence (heartbeats while listening).
// Without them (a static host) it shows the collection only. Field names follow contracts/schemas: catalog,
// now (public_now), plays, event (track, place). No build step and nothing from another site.
"use strict";

const meta = document.querySelector('meta[name="needlestack-live"]');
const LIVE = (meta && meta.content.trim()) || "";               // "" = this site (the served model)
const live = (path) => (LIVE ? LIVE.replace(/\/?$/, "/") : "") + path;
const $ = (id) => document.getElementById(id);

const params = new URLSearchParams(location.search);
// guests = also list guests' records (album.visitor: real, played here, not in the collection); off unless ?guests=1
const state = { albums: [], q: "", sort: "artist", playingId: null, guests: params.get("guests") === "1" };

// ---------- small helpers ----------

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== "") n.append(k);
  return n;
}

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-cache" });
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  if (!(r.headers.get("Content-Type") || "").includes("json")) throw new Error(`${url}: not JSON`);
  return r.json();
}

function mmss(s) {
  if (typeof s !== "number" || !isFinite(s)) return "";
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.round(s % 60)).padStart(2, "0")}`;
}

function sideWord(n) { return `${n} side${n === 1 ? "" : "s"}`; }

// ---------- the collection (catalog.json) ----------

function matches(album, q) {
  if (!q) return true;
  const hay = [album.artist, album.title, album.year, album.kind, album.genre, album.shelf,
    ...(album.genres || []), ...(album.styles || []), ...(album.tracks || []).map((track) => track.title)]
    .filter(Boolean).join(" ").toLowerCase();
  return q.toLowerCase().split(/\s+/).every((w) => hay.includes(w));
}

const SORTS = {
  artist: (a, b) => (a.artist || "").localeCompare(b.artist || "") || (a.year || "").localeCompare(b.year || ""),
  title: (a, b) => (a.title || "").localeCompare(b.title || ""),
  added: (a, b) => (b.added || "").localeCompare(a.added || ""),
  played: (a, b) => (b.last_played || "").localeCompare(a.last_played || "") || (b.plays || 0) - (a.plays || 0),
};

function card(album) {
  const none = () => el("div", { class: "nocover", "aria-hidden": "true" }, "♪");
  let cover = none();
  if (album.cover) {
    cover = el("img", { class: "cover", src: album.cover, alt: "", loading: "lazy", decoding: "async" });
    cover.addEventListener("error", () => cover.replaceWith(none()), { once: true });
  }
  const facts = [album.year, album.kind].filter(Boolean).join(" · ");
  const played = album.plays ? `Played ${sideWord(album.plays)}` + (album.last_played ? `, last ${album.last_played}` : "") : "";
  const tracks = album.tracks || [];
  const list = tracks.length ? el("details", {},
    el("summary", {}, `${tracks.length} track${tracks.length === 1 ? "" : "s"}`),
    el("ol", {}, tracks.map((track) => el("li", {},
      el("span", { class: "n" }, track.n || ""),
      el("span", { class: "t" }, track.title || ""),
      track.heard ? el("span", { class: "heard", title: "Heard on the turntable", "aria-label": "heard" }, "✓") : null,
      el("span", { class: "len" }, mmss(track.len)))))) : null;
  const playing = album.id === state.playingId;
  return el("li", { class: "card" + (playing ? " playing" : ""), "data-id": album.id },
    cover,
    el("div", { class: "body" },
      playing ? el("span", { class: "badge" }, "Playing now") : null,
      album.visitor ? el("span", { class: "badge guest", title: "A guest's record, not in the collection" }, "guest") : null,
      el("h3", {}, album.title || "Untitled"),
      el("p", {}, album.artist || ""),
      facts ? el("p", { class: "muted" }, facts) : null,
      played ? el("p", { class: "muted" }, played) : null,
      list));
}

function render() {
  const pool = state.albums.filter((album) => state.guests || !album.visitor);
  const shown = pool.filter((album) => matches(album, state.q)).sort(SORTS[state.sort]);
  $("grid").replaceChildren(...shown.map(card));
  $("status").textContent = shown.length === pool.length ? "" :
    shown.length ? `${shown.length} of ${pool.length} records` : "No records match.";
}

// Guests' records are hidden unless asked for; the choice is kept in the URL (?guests=1) so a link keeps it.
function setGuests(on) {
  state.guests = on;
  const url = new URL(location.href);
  if (on) url.searchParams.set("guests", "1"); else url.searchParams.delete("guests");
  history.replaceState(null, "", url);
  render();
}

async function loadCatalog() {
  try {
    const cat = await getJSON("catalog.json");
    state.albums = cat.albums || [];
    const guests = state.albums.filter((album) => album.visitor).length;
    $("count").textContent = `${state.albums.length - guests} records` + (guests ? ` (and ${guests} guests')` : "");
    $("guests-label").hidden = !guests;
    $("guests").checked = state.guests;
    render();
  } catch (e) {
    $("status").textContent = "The collection couldn't be loaded.";
  }
}

// Play counts change between publishes: public serves them live. Missing (a static host) = catalog.json's own.
async function loadPlays() {
  let plays;
  try { plays = await getJSON(live("api/plays.json")); } catch { return; }
  for (const album of state.albums) {
    const rec = (plays.records || {})[album.id];
    if (!rec) continue;
    album.plays = rec.plays;
    album.last_played = rec.last_played;
    (album.tracks || []).forEach((track, i) => { track.heard = rec.heard.includes(i); });
  }
  render();
}

// ---------- what's playing (public's /api/now and /api/events) ----------

function renderNow(now) {
  const playing = now.live ? now.playing : null;
  state.playingId = playing ? playing.record_id || null : null;
  const box = $("now");
  if (!now.live) {
    box.replaceChildren(el("p", { class: "muted" }, "Nothing on right now."));
  } else if (!playing) {
    box.replaceChildren(el("p", {}, el("span", { class: "dot", "aria-hidden": "true" }), "On air: listening for the record…"));
  } else {
    const img = playing.image ? el("img", { src: playing.image, alt: "" }) : null;
    box.replaceChildren(img || "", el("div", {},
      el("div", { class: "track" }, el("span", { class: "dot", "aria-hidden": "true" }), playing.title),
      el("div", {}, [playing.artist, playing.album].filter(Boolean).join(" — ")),
      playing.n ? el("div", { class: "muted" }, `Track ${playing.n}`) : null));
  }
  const extra = [];
  if (now.on_deck) { const onDeck = now.on_deck; extra.push(el("p", { class: "muted" }, `Up next: ${onDeck.artist} — ${onDeck.title}`)); }
  if (now.listeners) {
    const places = (now.where || []).map((place) => place.n > 1 ? `${place.place} (${place.n})` : place.place);
    extra.push(el("p", { class: "muted" }, `${now.listeners} listening` + (places.length ? `: ${places.join(", ")}` : "")));
  }
  if (now.party && (now.requests || []).length) {
    extra.push(el("p", { class: "muted" }, "Requested:"),
      el("ol", { class: "list" }, now.requests.map((req) => el("li", {}, `${req.artist} — ${req.title} (${req.votes})`))));
  }
  $("now-more").replaceChildren(...extra);
  $("listen").hidden = !now.live && !listening;
  render();
}

function follow() {
  if (!("EventSource" in window)) {                       // old browsers: ask every 15 s
    setInterval(() => getJSON(live("api/now")).then(renderNow, () => {}), 15000);
    return;
  }
  const es = new EventSource(live("api/events"));
  es.addEventListener("now", (e) => { try { renderNow(JSON.parse(e.data)); } catch { /* a bad frame: wait for the next */ } });
}

async function loadLive() {
  let now;
  try { now = await getJSON(live("api/now")); } catch { return false; }   // no public here: collection only
  $("live").hidden = false;
  renderNow(now);
  follow();
  return true;
}

// ---------- the player (/live.mp3) and its heartbeats (/api/presence) ----------

let listening = false, sid = "", beat = null;

function presence(ev) {
  try {
    fetch(live("api/presence"), { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sid, ev, t: "mp3" }) }).catch(() => {});
  } catch { /* heartbeats never break playback */ }
}

function stop() {
  const audio = $("player");
  audio.pause();
  audio.removeAttribute("src");
  audio.load();                                           // drop the connection: a paused stream would go stale
  if (listening) presence("stop");
  listening = false;
  clearInterval(beat);
  $("listen").textContent = "Listen live";
  $("listen").setAttribute("aria-pressed", "false");
}

function start() {
  const audio = $("player");
  sid = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2, 18)).replace(/[^A-Za-z0-9-]/g, "");
  audio.src = live("live.mp3") + `?sid=${sid}&t=${Date.now()}`;      // a fresh URL joins at the live point
  $("player-error").hidden = true;
  audio.play().then(() => {
    listening = true;
    presence("start");
    beat = setInterval(() => presence("hb"), 20000);
    $("listen").textContent = "Stop";
    $("listen").setAttribute("aria-pressed", "true");
  }, () => {
    stop();
    $("player-error").textContent = "The stream couldn't be played.";
    $("player-error").hidden = false;
  });
}

$("listen").addEventListener("click", () => (listening ? stop() : start()));
$("player").addEventListener("pause", () => { if (listening) stop(); });    // paused from the lock screen
window.addEventListener("pagehide", () => { if (listening) presence("stop"); });

// ---------- start ----------

$("q").addEventListener("input", (e) => { state.q = e.target.value.trim(); render(); });
$("sort").addEventListener("change", (e) => { state.sort = e.target.value; render(); });
$("guests").addEventListener("change", (e) => setGuests(e.target.checked));
$("rss").href = live("recent.rss");

loadCatalog().then(async () => {
  if (await loadLive()) loadPlays();
});
