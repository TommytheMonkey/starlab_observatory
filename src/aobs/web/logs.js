// System › Logs (served as /ui/logs.js): service logs from Starlab on observatory (/v1/logs) and from the brain on
// monkeybrain (the brain API's /api/logs, asked directly; it checks who you are through its own Tailscale Serve).
// Read-only. Filter by service, severity, time range and text; follow live; hand any line to the Brain drawer.
(function () {
  "use strict";
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const LV = [["error", "Errors"], ["warning", "Warnings and errors"], ["info", "Info and above"], ["debug", "Everything (debug)"]];
  const LVNAME = {0: "EMERG", 1: "ALERT", 2: "CRIT", 3: "ERROR", 4: "WARN", 5: "NOTICE", 6: "INFO", 7: "DEBUG"};
  const RANGES = [["15m", "Last 15 minutes", 15], ["1h", "Last hour", 60], ["6h", "Last 6 hours", 360], ["24h", "Last 24 hours", 1440],
                  ["7d", "Last 7 days", 10080], ["custom", "Custom range", 0]];
  const CSS = `.lg-bar{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;margin-bottom:10px}
  .lg-bar label{font-size:12.5px;color:var(--ink-2)}.lg-bar select,.lg-bar input{font:inherit;font-size:13px;padding:5px 8px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink)}
  .lg-units{display:flex;flex-wrap:wrap;gap:6px 14px;margin-bottom:10px;font-size:13px}.lg-units b{font-size:12px;color:var(--ink-2);text-transform:uppercase;letter-spacing:.4px;margin-right:4px}
  .lg-units label{display:inline-flex;gap:4px;align-items:center}
  .lg-list{background:var(--panel);border:1px solid var(--line);border-radius:10px;font:12.5px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;overflow:auto;max-height:calc(100vh - 290px);min-height:200px}
  .lg-row{display:grid;grid-template-columns:150px 250px 64px minmax(0,1fr) auto;gap:10px;padding:3px 10px;border-bottom:1px solid var(--panel-2);align-items:start}
  .lg-row:hover{background:var(--panel-2)}.lg-row .m{white-space:pre-wrap;overflow-wrap:anywhere}.lg-row .u{color:var(--ink-2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .lg-row .t{color:var(--ink-2)}.lg-l{font-weight:700;font-size:11px}.lg-l.p3,.lg-l.p2,.lg-l.p1,.lg-l.p0{color:var(--bad)}.lg-l.p4{color:var(--warn)}.lg-l.p6,.lg-l.p5{color:var(--ink-2)}.lg-l.p7{color:var(--unk)}
  .lg-row.p3,.lg-row.p2,.lg-row.p1,.lg-row.p0{background:var(--bad-bg)}.lg-row.p4{background:var(--warn-bg)}
  .lg-ask{font:12px system-ui,sans-serif;border:1px solid var(--line);background:var(--panel);border-radius:6px;padding:1px 7px;cursor:pointer;opacity:.55}
  .lg-row:hover .lg-ask{opacity:1}.lg-note{font-size:12.5px;color:var(--ink-2);margin:6px 0}
  @media (max-width:820px){.lg-row{grid-template-columns:1fr auto}.lg-row .t,.lg-row .u,.lg-row .lg-l{grid-column:1}.lg-row .m{grid-column:1/-1}}`;

  function mount(root, opts = {}) {     // opts.units: preselect only these observatory units (a watch's Logs tab)
    if (!document.getElementById("lg-style")) { const st = document.createElement("style"); st.id = "lg-style"; st.textContent = CSS; document.head.appendChild(st); }
    const S = {units: [], brain: null, brainUnits: [], sel: new Set(), level: "info", range: "1h", since: "", until: "", grep: "",
               live: false, rows: [], cur: {obs: null, brain: null}, timer: null, notes: {}};
    root.innerHTML = `<div class="lg-bar">
        <label>Severity <select id="lg-level">${LV.map(([k, l]) => `<option value="${k}"${k === "info" ? " selected" : ""}>${l}</option>`).join("")}</select></label>
        <label>Time <select id="lg-range">${RANGES.map(([k, l]) => `<option value="${k}"${k === "1h" ? " selected" : ""}>${l}</option>`).join("")}</select></label>
        <span id="lg-custom" hidden><label>from <input type="datetime-local" id="lg-since"></label> <label>to <input type="datetime-local" id="lg-until"></label></span>
        <label>Contains <input id="lg-grep" placeholder="text" size="16"></label>
        <label><input type="checkbox" id="lg-live"> Follow live</label>
        <button class="btn small" id="lg-go">Refresh</button></div>
      <div class="lg-units" id="lg-units"><span class="muted">Loading services…</span></div>
      <div class="lg-note" id="lg-note"></div>
      <div class="lg-list" id="lg-list" role="log" aria-live="polite"></div>`;
    const $ = (id) => root.querySelector("#" + id);

    const obsGet = async (path) => {
      const r = await fetch(path, {credentials: "same-origin", headers: {"X-AOBS-RF": "1"}});
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      return r.json();
    };
    const brainGet = async (path) => {
      const r = await fetch(S.brain + path, {credentials: "omit"});
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    };
    function params(units, after) {
      const q = new URLSearchParams();
      units.forEach((u) => q.append("unit", u));
      q.set("level", S.level); q.set("limit", "500");
      if (S.grep) q.set("grep", S.grep);
      if (after) q.set("after", after);
      else if (S.range === "custom") { if (S.since) q.set("since", S.since); if (S.until) q.set("until", S.until); }
      else { const min = RANGES.find(([k]) => k === S.range)[2]; q.set("since", new Date(Date.now() - min * 60000).toISOString()); }
      return q.toString();
    }
    function drawUnits() {
      const chk = (host, u) => `<label><input type="checkbox" data-u="${host}:${esc(u)}"${S.sel.has(host + ":" + u) ? " checked" : ""}>${esc(u.replace(/\.service$/, ""))}</label>`;
      $("lg-units").innerHTML = `<span><b>observatory</b></span>${S.units.map((u) => chk("obs", u)).join("")}` +
        (S.brain ? `<span style="margin-left:10px"><b>monkeybrain</b></span>${S.brainUnits.length ? S.brainUnits.map((u) => chk("brain", u)).join("") : `<span class="muted">${esc(S.notes.brain || "loading…")}</span>`}` : "");
    }
    function draw(keepScroll) {
      const list = $("lg-list"), atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
      const ask = !!S.brain;
      list.innerHTML = S.rows.length ? S.rows.map((e, i) => `<div class="lg-row p${e.prio}"><span class="t">${esc(new Date(e.t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit"}))}</span>
          <span class="u" title="${esc(e.host)} · ${esc(e.unit)}">${esc(e.host)} · ${esc(e.unit.replace(/\.service$/, ""))}</span><span class="lg-l p${e.prio}">${LVNAME[e.prio] || e.prio}</span>
          <span class="m">${esc(e.msg)}</span>${ask ? `<button class="lg-ask" data-ask="${i}" title="Open the Brain drawer with this line attached">Ask the brain</button>` : "<span></span>"}</div>`).join("")
        : `<p class="muted" style="padding:12px;font-family:system-ui">No lines match.</p>`;
      if (!keepScroll || atBottom) list.scrollTop = list.scrollHeight;
      const notes = Object.values(S.notes).filter(Boolean);
      $("lg-note").textContent = notes.join(" ");
    }
    async function fetchSide(host, after) {
      const units = [...S.sel].filter((k) => k.startsWith(host + ":")).map((k) => k.slice(host.length + 1));
      if (!units.length) return [];
      try {
        const q = params(units, after);
        const d = host === "obs" ? await obsGet("/v1/logs?" + q) : await brainGet("/api/logs?" + q);
        S.cur[host] = d.cursor || S.cur[host];
        S.notes[host] = d.note || (d.truncated && !after ? `Showing the newest ${d.entries.length} matching lines from ${host === "obs" ? "observatory" : "monkeybrain"}; narrow the time range or filters for older ones.` : "");
        return d.entries.map((e) => ({...e, host: host === "obs" ? "observatory" : "monkeybrain"}));
      } catch (e) {
        S.notes[host] = `${host === "obs" ? "observatory" : "monkeybrain"} logs: ${e.message}${host === "brain" ? " (the brain's logs are read from monkeybrain directly; this browser has to reach it over Tailscale as you)" : ""}`;
        return [];
      }
    }
    async function reload() {
      S.cur = {obs: null, brain: null};
      const [a, b] = await Promise.all([fetchSide("obs"), fetchSide("brain")]);
      S.rows = [...a, ...b].sort((x, y) => x.t - y.t).slice(-2000);
      draw(false);
    }
    async function tail() {
      if (!S.live || document.hidden) return;
      const [a, b] = await Promise.all([S.cur.obs ? fetchSide("obs", S.cur.obs) : [], S.cur.brain ? fetchSide("brain", S.cur.brain) : []]);
      if (a.length || b.length) { S.rows = [...S.rows, ...a, ...b].sort((x, y) => x.t - y.t).slice(-2000); draw(true); }
    }

    $("lg-level").onchange = (e) => { S.level = e.target.value; reload(); };
    $("lg-range").onchange = (e) => { S.range = e.target.value; $("lg-custom").hidden = S.range !== "custom"; if (S.range !== "custom") reload(); };
    $("lg-since").onchange = (e) => { S.since = e.target.value; reload(); };
    $("lg-until").onchange = (e) => { S.until = e.target.value; reload(); };
    let gt = null;
    $("lg-grep").oninput = (e) => { clearTimeout(gt); gt = setTimeout(() => { S.grep = e.target.value.trim(); reload(); }, 400); };
    $("lg-go").onclick = reload;
    $("lg-live").onchange = (e) => {
      S.live = e.target.checked; clearInterval(S.timer);
      if (S.live) S.timer = setInterval(tail, 3000);
    };
    $("lg-units").onchange = (e) => {
      const k = e.target.dataset && e.target.dataset.u; if (!k) return;
      e.target.checked ? S.sel.add(k) : S.sel.delete(k); reload();
    };
    $("lg-list").onclick = (e) => {
      const b = e.target.closest("[data-ask]"); if (!b) return;
      const r = S.rows[+b.dataset.ask];
      document.dispatchEvent(new CustomEvent("starlab-ask", {detail: {log: {host: r.host, unit: r.unit, level: LVNAME[r.prio] || String(r.prio),
        time: new Date(r.t * 1000).toISOString(), message: r.msg}}}));
    };

    (async () => {
      try {
        const d = await obsGet("/v1/logs/units");
        S.units = d.units; S.brain = d.brain_url;
        S.sel = new Set(S.units.filter((u) => !opts.units || opts.units.includes(u)).map((u) => "obs:" + u));
      } catch (e) { S.notes.obs = "observatory logs: " + e.message; }
      drawUnits();
      if (S.brain) {
        try { S.brainUnits = (await brainGet("/api/logs/units")).units; if (!opts.units) S.brainUnits.forEach((u) => S.sel.add("brain:" + u)); }
        catch (e) { S.notes.brain = "not reachable from this browser"; }
        drawUnits();
      }
      reload();
    })();
    return () => clearInterval(S.timer);           // unmount
  }
  window.StarlabLogs = {mount};
})();
