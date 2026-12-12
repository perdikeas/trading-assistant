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
      } else if (msg.type === "status") renderStatus(msg.sources);
    };
  }
  connect();
})();
