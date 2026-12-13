// Live updates. Untrusted text is only ever set via textContent.
(function () {
  "use strict";
  const feed = document.getElementById("feed");
  const allList = document.getElementById("all");  // below the threshold (stories page only)
  const statusList = document.getElementById("status");
  const live = document.getElementById("live");
  const liveDot = document.getElementById("live-dot");
  const MAX_ROWS = 300;  // same as the server-rendered page

  function safeHref(url) {
    try {
      const u = new URL(url);
      return (u.protocol === "http:" || u.protocol === "https:") ? u.href : null;
    } catch (e) { return null; }
  }

  function addHeadline(h) {
    if (feed.querySelector('li[data-id="' + Number(h.id) + '"]')) return;
    const href = safeHref(h.url);
    if (!href) return;
    const empty = feed.querySelector(".empty");
    if (empty) empty.remove();
    const li = document.createElement("li");
    li.dataset.id = String(Number(h.id));
    li.className = "new";
    const t = document.createElement("time");
    t.dateTime = h.time_utc || "";
    t.textContent = h.time;
    const o = document.createElement("span");
    o.className = "outlet";
    o.textContent = h.outlet;
    const a = document.createElement("a");
    a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
    a.textContent = h.title;
    li.append(t, " ", o, " ", a);
    // keep newest first by time
    let before = null;
    for (const row of feed.children) {
      const rt = row.querySelector("time");
      if (rt && rt.dateTime <= li.querySelector("time").dateTime) { before = row; break; }
    }
    feed.insertBefore(li, before);
    while (feed.children.length > MAX_ROWS) feed.lastElementChild.remove();
  }

  // --- stories: one row per piece of news; repeats update the row in place ---
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function link(url, text) {
    const href = safeHref(url);
    const a = el(href ? "a" : "span", null, text);
    if (href) { a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; }
    return a;
  }

  const ALERT_SCORE = Number(document.body.dataset.alertScore) || 0;

  function renderStory(li, s) {
    const wasOpen = li.querySelector("details") && li.querySelector("details").open;
    li.replaceChildren();
    const t = el("time", null, s.time);
    t.dateTime = s.time_utc || "";
    if (s.updated) {  // a later headline added news: shown at its time, marked
      t.append(el("span", "upd", "updated"));
      t.title = "first seen " + String(s.first_time || "");
    }
    const body = el("div", "body");
    const head = link(s.url, s.title);
    head.classList.add("head");
    const meta = el("div", "meta");
    const tags = el("span", "tags");
    let focus = false;
    const ids = [];
    for (const tg of s.tags || []) {
      const x = el("button", "tag", tg.id);
      x.type = "button";
      x.dataset.tier = tg.tier;
      x.dataset.tag = tg.id;
      ids.push(tg.id);
      if (tg.tier === "focus") focus = true;
      tags.append(x);
    }
    li.dataset.focus = focus ? "1" : "0";
    li.dataset.tags = ids.join(" ");
    const det = el("details");
    det.open = !!wasOpen;
    const n = Number(s.sources) || 0, c = Number(s.count) || 0;
    det.append(el("summary", "src", n + (n === 1 ? " source" : " sources") +
                  (c > n ? " · " + c + " headlines" : "")));
    const ul = el("ul", "members");
    for (const h of s.headlines || []) {
      const m = el("li");
      m.append(el("time", null, h.time), " ", el("span", "outlet", h.outlet), " ", link(h.url, h.title));
      ul.append(m);
    }
    det.append(ul);
    meta.append(tags, det);
    body.append(head, meta);
    if (s.why_text) {  // model output and code-decided directions: text only, labelled
      const w = el("div", "why");
      w.append(el("span", "k", "interpretation:"), " ", el("span", "wt", String(s.why_text)));
      for (const d of s.why_moves || []) {
        const chip = el("span", "dir" + (d.gone ? " gone" : ""), String(d.id) + (d.dir === "up" ? " ▲" : " ▼"));
        chip.title = d.gone ? "market disagreed" : "textbook reaction to the stated surprise";
        w.append(" ", chip);
      }
      if (s.why_note) w.append(" ", el("span", "note", "(" + String(s.why_note) + ")"));
      body.append(w);
    }
    if ((s.moves || []).length) {
      const moves = el("div", "moves");
      for (const m of s.moves) {
        const x = el("span", "move" + (m.up ? " up" : (m.down ? " down" : "")));
        x.append(el("span", "dim", String(m.id)), " " + String(m.label));
        x.title = Number(m.minutes) + " min after first seen (delayed data)";
        moves.append(x);
      }
      moves.append(el("span", "dim delayed", "since first seen · delayed"));
      body.append(moves);
    }
    const side = el("div", "side");
    const hasScore = !(s.score === null || s.score === undefined);
    const score = el("span", "score", hasScore ? String(Number(s.score)) : "–");
    score.title = "importance score";
    const meter = el("span", "meter" + (hasScore && ALERT_SCORE && Number(s.score) >= ALERT_SCORE ? " alert" : ""));
    for (let i = 0; i < 10; i++) meter.append(el("i", hasScore && Number(s.score) >= (i + 1) * 10 - 5 ? "on" : null));
    side.append(score, meter);
    if (s.alerted) side.append(el("span", "alert-mark", "alert sent"));
    const fb = el("span", "fb");
    for (const v of ["useful", "noise"]) {
      const b = el("button", s.feedback === v ? "on" : null, v);
      b.type = "button";
      b.dataset.verdict = v;
      fb.append(b);
    }
    side.append(fb);
    li.classList.toggle("alerted", !!s.alerted);
    li.dataset.signal = s.signal ? "1" : "0";
    li.append(t, body, side);
  }

  function emptyRow(list) {
    if (list === feed) return el("li", "empty muted", "Nothing important in the last " + (Number(feed.dataset.hours) || 24) + " hours.");
    return el("li", "empty muted", "No headlines yet. Sources are being polled…");
  }

  function fixEmpty(list) {
    if (!list) return;
    const rows = list.querySelectorAll("li.story").length;
    const empty = list.querySelector(":scope > .empty");
    if (rows && empty) empty.remove();
    if (!rows && !empty) list.append(emptyRow(list));
  }

  function insertSorted(list, li, timeUtc) {
    let before = null;
    for (const row of list.children) {
      const rt = row.querySelector("time");
      if (rt && rt.dateTime <= timeUtc) { before = row; break; }
    }
    list.insertBefore(li, before);
    while (list.children.length > MAX_ROWS) list.lastElementChild.remove();
  }

  function upsertStory(s) {
    const sid = Number(s.story);
    if (!sid) return;
    // signal rows go to the feed; the rest to "All headlines" (if the page has it)
    const target = (s.signal || !allList) ? feed : allList;
    const sel = 'li[data-story="' + sid + '"]';
    let li = feed.querySelector(sel) || (allList && allList.querySelector(sel));
    if (li) {  // repeat or re-score: same row, no "new" mark
      const before = li.querySelector("time");
      const moved = !!before && before.dateTime !== (s.time_utc || "");  // time changed: re-sort
      renderStory(li, s);
      if (li.parentElement !== target || moved) { li.remove(); insertSorted(target, li, s.time_utc || ""); }
      if (moved && s.updated) {  // new figure or development: back on top, highlighted once
        li.classList.remove("new");
        void li.offsetWidth;
        li.classList.add("new");
      }
    } else {
      li = el("li", "story" + (s.new ? " new" : ""));
      li.dataset.story = String(sid);
      renderStory(li, s);
      insertSorted(target, li, s.time_utc || "");
    }
    fixEmpty(feed);
    fixEmpty(allList);
    applyFilter();
  }

  // Useful / noise: one click stores it, a second click on the same button clears it.
  function sendFeedback(btn) {
    const row = btn.closest("li.story");
    const sid = Number(row && row.dataset.story);
    if (!sid) return;
    const verdict = btn.classList.contains("on") ? null : btn.dataset.verdict;
    fetch("/api/feedback", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({story: sid, verdict: verdict})
    }).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        for (const b of row.querySelectorAll(".fb button")) b.classList.toggle("on", b.dataset.verdict === d.verdict);
      })
      .catch(function () {});
  }

  // Filters (only on the stories page): all, focus only, or one instrument
  // (tap a tag; tap it again or "All" to clear).
  const filters = document.getElementById("filters");
  const tagLabel = document.getElementById("tag-filter");
  let filter = "all";
  function applyFilter() {
    for (const row of document.querySelectorAll("#feed li.story, #all li.story")) {
      const tags = (row.dataset.tags || "").split(" ");
      row.hidden = (filter === "focus" && row.dataset.focus !== "1") ||
                   (filter.startsWith("tag:") && tags.indexOf(filter.slice(4)) < 0);
    }
    if (tagLabel) {
      tagLabel.hidden = !filter.startsWith("tag:");
      tagLabel.textContent = filter.startsWith("tag:") ? "showing " + filter.slice(4) : "";
    }
    if (filters) {
      for (const x of filters.querySelectorAll("button")) x.classList.toggle("on", x.dataset.filter === filter);
    }
  }
  if (filters) {
    filters.hidden = false;
    filters.addEventListener("click", function (ev) {
      const b = ev.target.closest("button[data-filter]");
      if (!b) return;
      filter = b.dataset.filter;
      applyFilter();
    });
    const onRowClick = function (ev) {
      const f = ev.target.closest(".fb button[data-verdict]");
      if (f) { sendFeedback(f); return; }
      const t = ev.target.closest("button.tag");
      if (!t) return;
      const next = "tag:" + t.dataset.tag;
      filter = filter === next ? "all" : next;
      applyFilter();
      window.scrollTo(0, 0);
    };
    feed.addEventListener("click", onRowClick);
    if (allList) allList.addEventListener("click", onRowClick);
  }

  function renderStatus(sources) {
    statusList.replaceChildren();
    for (const s of sources) {
      const li = document.createElement("li");
      li.className = s.ok ? "ok" : (s.failures ? "fail" : "pending");
      li.title = s.error || "";
      const dot = document.createElement("span");
      dot.className = "dot";
      const m = document.createElement("span");
      m.className = "muted";
      m.textContent = s.ok ? s.last_success : (s.failures ? s.error : "waiting");
      li.append(dot, s.id + " ", m);
      statusList.append(li);
    }
  }

  // Ask the server for anything stored after the newest row we rendered;
  // on reconnect the browser sends Last-Event-ID itself.
  let lastId = Number(document.body.dataset.lastId) || 0;

  function connect() {
    const es = new EventSource("/stream?after=" + lastId);
    es.onopen = function () { live.textContent = "live"; if (liveDot) liveDot.classList.add("on"); };
    es.onerror = function () {
      live.textContent = "reconnecting…";
      if (liveDot) liveDot.classList.remove("on");
      // The browser retries by itself unless the server refused (e.g. 503):
      // then the stream is closed for good, so start a new one later.
      if (es.readyState === EventSource.CLOSED) setTimeout(connect, 30000);
    };
    es.onmessage = function (ev) {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === "headline") {
        lastId = Math.max(lastId, Number(msg.id) || 0);
        addHeadline(msg);
      } else if (msg.type === "story") {
        lastId = Math.max(lastId, Number(msg.id) || 0);
        upsertStory(msg);
      } else if (msg.type === "status") renderStatus(msg.sources);
    };
  }
  connect();

  // Countdown to the next scheduled high-impact event (time from the server, UTC).
  const cd = document.getElementById("countdown");
  const left = document.getElementById("countdown-left");
  function refreshNext() {
    cd.dataset.fetching = "1";
    fetch("/api/events", {cache: "no-store"})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        const nx = d && d.next;
        if (nx && nx.when !== cd.dataset.when) {
          cd.dataset.when = nx.when;
          const name = cd.querySelector(".ev-name");
          if (name) name.textContent = nx.economy + " · " + nx.name;
          const when = cd.querySelector(".ev-when");
          if (when) when.textContent = nx.day + " " + nx.zurich;
        } else if (!nx) {
          cd.dataset.when = "";
          left.textContent = "";
        }
      })
      .catch(function () {})
      .finally(function () {
        // try again in 5 minutes if the server still has the old event
        setTimeout(function () { delete cd.dataset.fetching; }, 300000);
      });
  }

  function until(ms) {
    const s = Math.floor(ms / 1000);
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600);
    const m = Math.floor(s % 3600 / 60), sec = s % 60;
    const pad = function (n) { return String(n).padStart(2, "0"); };
    return d ? d + "d " + pad(h) + "h" : pad(h) + ":" + pad(m) + ":" + pad(sec);
  }

  const clock = document.getElementById("clock");
  let clockFmt = null;
  try {
    clockFmt = new Intl.DateTimeFormat("en-GB", {timeZone: "Europe/Zurich", hour: "2-digit", minute: "2-digit", second: "2-digit"});
  } catch (e) { clockFmt = null; }

  function tick() {
    if (clock && clockFmt) clock.textContent = clockFmt.format(new Date());
    for (const row of document.querySelectorAll("#week .ev[data-when]")) {
      const ms = Date.parse(row.dataset.when) - Date.now();
      const out = row.querySelector(".cd");
      if (isNaN(ms) || !out) continue;
      out.textContent = ms > 0 ? until(ms) : (ms > -3600000 ? "now" : "");
      row.classList.toggle("past", ms <= -3600000);
    }
    if (!cd || !left || !cd.dataset.when) return;
    const ms = Date.parse(cd.dataset.when) - Date.now();
    if (isNaN(ms)) return;
    if (ms <= 0) {
      left.textContent = "now";
      // the event has passed: ask the server for the next one (no page reload,
      // so a phone clock that runs fast can't cause a reload loop)
      if (ms < -60000 && !cd.dataset.fetching) refreshNext();
      return;
    }
    left.textContent = until(ms);
  }
  tick();
  setInterval(tick, 1000);

  // Markets: values, changes and sparklines from the server once a minute.
  const SPARK_OK = /^[0-9., ]*$/;
  function updateQuote(r) {
    for (const node of document.querySelectorAll('[data-q="' + CSS.escape(String(r.id)) + '"]')) {
      const v = node.querySelector(".v"), c = node.querySelector(".c");
      const changed = v && v.textContent !== String(r.value);
      if (v) v.textContent = String(r.value);
      if (c) c.textContent = r.change ? String(r.change) : "";
      node.classList.toggle("up", r.dir === "up");
      node.classList.toggle("down", r.dir === "down");
      node.title = String(r.fresh_label || "");
      const f = node.querySelector(".fresh");
      if (f) f.className = "fresh " + String(r.fresh || "").replace(/[^a-z]/g, "");
      const tag = node.querySelector(".f");
      if (tag) tag.textContent = String(r.fresh || "");
      const line = node.querySelector(".spark polyline");
      if (line && typeof r.spark === "string" && SPARK_OK.test(r.spark)) line.setAttribute("points", r.spark);
      if (changed) {
        node.classList.remove("flash");
        void node.offsetWidth;  // restart the animation
        node.classList.add("flash");
      }
    }
  }
  function refreshMarkets() {
    fetch("/api/markets", {cache: "no-store"})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        for (const r of d.focus || []) updateQuote(r);
        for (const g of d.groups || []) for (const r of g.rows || []) updateQuote(r);
        for (const r of d.spreads || []) updateQuote(r);
      })
      .catch(function () {});
  }
  setInterval(refreshMarkets, 60000);

  // Markets groups remember being open (this browser only).
  for (const g of document.querySelectorAll("details.group[data-group]")) {
    const key = "meridian.open." + g.dataset.group;
    try { if (localStorage.getItem(key) === "1") g.open = true; } catch (e) { /* storage off */ }
    g.addEventListener("toggle", function () {
      try { localStorage.setItem(key, g.open ? "1" : "0"); } catch (e) { /* storage off */ }
    });
  }

  // Phone: one column at a time.
  const tabs = document.getElementById("tabs");
  if (tabs) {
    tabs.addEventListener("click", function (ev) {
      const b = ev.target.closest("button[data-tab]");
      if (!b) return;
      for (const x of tabs.querySelectorAll("button")) x.classList.toggle("on", x === b);
      for (const sec of document.querySelectorAll(".grid > .col")) sec.classList.toggle("show", sec.id === b.dataset.tab);
      window.scrollTo(0, 0);
    });
  }
})();
