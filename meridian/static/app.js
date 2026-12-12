// Live updates. Untrusted text is only ever set via textContent.
(function () {
  "use strict";
  const feed = document.getElementById("feed");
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
    li.append(t, " ", link(s.url, s.title), " ", tags, det);
  }

  function upsertStory(s) {
    const sid = Number(s.story);
    if (!sid) return;
    let li = feed.querySelector('li[data-story="' + sid + '"]');
    if (li) { renderStory(li, s); applyFilter(); return; }  // repeat: same row, no "new" mark
    const empty = feed.querySelector(".empty");
    if (empty) empty.remove();
    li = el("li", "story" + (s.new ? " new" : ""));
    li.dataset.story = String(sid);
    renderStory(li, s);
    let before = null;
    for (const row of feed.children) {
      const rt = row.querySelector("time");
      if (rt && rt.dateTime <= (s.time_utc || "")) { before = row; break; }
    }
    feed.insertBefore(li, before);
    while (feed.children.length > MAX_ROWS) feed.lastElementChild.remove();
    applyFilter();
  }

  // Filters (only on the stories page): all, focus only, or one instrument
  // (tap a tag; tap it again or "All" to clear).
  const filters = document.getElementById("filters");
  const tagLabel = document.getElementById("tag-filter");
  let filter = "all";
  function applyFilter() {
    for (const row of feed.querySelectorAll("li.story")) {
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
    feed.addEventListener("click", function (ev) {
      const t = ev.target.closest("button.tag");
      if (!t) return;
      const next = "tag:" + t.dataset.tag;
      filter = filter === next ? "all" : next;
      applyFilter();
      window.scrollTo(0, 0);
    });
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
