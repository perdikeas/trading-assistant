// Live updates. Untrusted text is only ever set via textContent.
(function () {
  "use strict";
  const feed = document.getElementById("feed");
  const allList = document.getElementById("all");  // below the threshold (stories page only)
  const statusList = document.getElementById("status");
  const live = document.getElementById("live");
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

  function renderStory(li, s) {
    const wasOpen = li.querySelector("details") && li.querySelector("details").open;
    li.replaceChildren();
    const t = el("time", null, s.time);
    t.dateTime = s.time_utc || "";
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
    det.append(el("summary", "muted", n + (n === 1 ? " source" : " sources") +
                  (c > n ? " · " + c + " headlines" : "")));
    const ul = el("ul", "members");
    for (const h of s.headlines || []) {
      const m = el("li");
      m.append(el("time", null, h.time), " ", el("span", "outlet", h.outlet), " ", link(h.url, h.title));
      ul.append(m);
    }
    det.append(ul);
    const moves = el("span", "moves");
    for (const m of s.moves || []) {
      const x = el("span", "move" + (m.up ? " up" : (m.down ? " down" : "")), m.id + " " + m.label);
      x.title = Number(m.minutes) + " min after first seen (delayed data)";
      moves.append(x);
    }
    if ((s.moves || []).length) moves.append(el("span", "muted delayed", "delayed"));
    const score = el("span", "score muted", s.score === null || s.score === undefined ? "–" : String(Number(s.score)));
    score.title = "importance score";
    const fb = el("span", "fb");
    for (const v of ["useful", "noise"]) {
      const b = el("button", s.feedback === v ? "on" : null, v);
      b.type = "button";
      b.dataset.verdict = v;
      fb.append(b);
    }
    li.dataset.signal = s.signal ? "1" : "0";
    li.append(t, " ", link(s.url, s.title), " ");
    if (s.why) {  // model output: text only, labelled as interpretation
      const w = el("div", "why");
      w.append(el("span", "muted", "interpretation:"), " " + String(s.why));
      if (s.why_note) w.append(" ", el("span", "muted", "(" + String(s.why_note) + ")"));
      li.append(w);
    }
    li.append(tags, moves, score, fb, det);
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
      renderStory(li, s);
      if (li.parentElement !== target) { li.remove(); insertSorted(target, li, s.time_utc || ""); }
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
    es.onopen = function () { live.textContent = "live"; };
    es.onerror = function () {
      live.textContent = "reconnecting…";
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

  function tick() {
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
    const s = Math.floor(ms / 1000);
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600);
    const m = Math.floor(s % 3600 / 60), sec = s % 60;
    const pad = function (n) { return String(n).padStart(2, "0"); };
    left.textContent = "in " + (d ? d + "d " : "") + pad(h) + ":" + pad(m) + ":" + pad(sec);
  }
  tick();
  setInterval(tick, 1000);
})();
