// Starlab's page shell (served as /ui/shell.js): the grouped left sidebar with live badges, the per-tool tab bar,
// and one URL per tab. Layout only: every view, form and action is still the page's own.
//
// A page calls StarlabShell.init({page, here, navigate}) once:
//   page      "rf" (the station app), "piratewatch", "sstv" or "stratolink"
//   here      the current location key, e.g. "observe/scheduler" (marks the sidebar item)
//   navigate  optional (path) => bool: the station app opens its own views without a reload and returns true
// and StarlabShell.tabs(mount, {crumb, title, tabs: [[key, label]], tab, base, onTab}) to draw a tab bar.
(function () {
  "use strict";
  const NAV = [
    {label: "Observe", items: [
      {key: "observe/recordings", name: "Recordings", href: "/observe/recordings/library", badge: "rec", icon: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6"},
      {key: "observe/scheduler", name: "Scheduler", href: "/observe/scheduler/calendar", icon: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4"},
      {key: "observe/archive", name: "Archive", href: "/observe/archive", soon: true, icon: "M3 5h18v4H3zM5 9v10h14V9M10 13h4"}]},
    {label: "Hardware", items: [
      {key: "hardware/receivers", name: "Receivers", href: "/hardware/receivers/receivers", badge: "offline", icon: "M4 10h16v9H4zM8 14h2M14 14h2M8 10l8-6"},
      {key: "hardware/antennas", name: "Antennas & chains", href: "/hardware/antennas/signal-paths", icon: "M12 21V9M7 4l5 5 5-5M5 13a9 9 0 0 1 14 0"},
      {key: "hardware/stations", name: "Stations", href: "/hardware/stations", icon: "M12 21s-6-6-6-11a6 6 0 0 1 12 0c0 5-6 11-6 11zM12 8v4"}]},
    {label: "Watches", items: [
      {key: "watches/piratewatch", name: "Pirate Watch", href: "/watches/piratewatch/live", badge: "pw", probe: "/v1/piratewatch", icon: "M5 21V4M5 4h11l-2 4 2 4H5"},
      {key: "watches/sstv", name: "SSTV", href: "/watches/sstv/status", badge: "sw", probe: "/v1/sstvwatch", icon: "M4 5h16v14H4zM4 15l5-5 4 4 3-3 4 4"},
      {key: "watches/bluetooth", name: "Bluetooth", href: "/watches/bluetooth/status", badge: "bw", probe: "/v1/bluetooth", icon: "M7 7l10 10-5 5V2l5 5L7 17"},
      {key: "watches/rf", name: "RF devices", href: "/watches/rf/overview", badge: "ro", probe: "/v1/rfobs", icon: "M12 20v-8M8.5 8.5a5 5 0 0 1 7 0M5.6 5.6a9 9 0 0 1 12.8 0M12 12h.01"},
      {key: "watches/aircraft", name: "Aircraft Tracker", href: "/watches/aircraft/live", badge: "ac", probe: "/v1/adsb", icon: "M12 2l2 7 7 4v2l-7-2-1 6 3 2v1l-4-1-4 1v-1l3-2-1-6-7 2v-2l7-4z"},
      {key: "watches/sats2m", name: "2m Sats", href: "/watches/sats2m/passes", badge: "s2", probe: "/v1/sats2m", icon: "M5 19l14-14M8 5a3 3 0 1 0 0 .01M16 19a3 3 0 1 0 0 .01M12 3v3M21 12h-3"},
      {key: "watches/sonde", name: "Sonde Watch", href: "/watches/sonde/live", badge: "sd", probe: "/v1/sonde", icon: "M12 2a5 5 0 0 1 5 5c0 3-3 5-5 6c-2-1-5-3-5-6a5 5 0 0 1 5-5zM12 13v4M9 17h6v4H9z"},
      {key: "watches/subghz", name: "Sub-GHz", href: "/watches/subghz/live", badge: "sg", probe: "/v1/subghz", icon: "M3 17h3l2-8 3 12 3-16 2 12h5"},
      {key: "watches/world", name: "World", href: "/watches/world/status", badge: "ww", probe: "/v1/world", icon: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M3 12h18M12 3c-3 3-3 15 0 18M12 3c3 3 3 15 0 18"},
      {key: "watches/stratolink", name: "Stratolink", href: "/watches/stratolink/mission", badge: "sl", probe: "/v1/stratolink", icon: "M12 3a5 5 0 0 1 5 5c0 4-5 7-5 7s-5-3-5-7a5 5 0 0 1 5-5zM12 15v6"}]},
    {label: "System", items: [
      {key: "system/settings", name: "Settings", href: "/system/settings/observatory", icon: "M12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"},
      {key: "system/logs", name: "Logs", href: "/system/logs", icon: "M5 5h14M5 10h14M5 15h10M5 20h7"}]},
  ];
  const CSS = `
  body.sl-shell{padding-left:var(--sl-w,236px);transition:padding-left .12s}
  body.sl-shell.sl-collapsed{--sl-w:60px}
  #sl-nav{position:fixed;z-index:80;top:0;left:0;bottom:0;width:var(--sl-w,236px);box-sizing:border-box;background:var(--panel,#fff);
    border-right:1px solid var(--line,#dde1e6);display:flex;flex-direction:column;gap:12px;padding:12px 10px;overflow-y:auto;font:14px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
  #sl-nav .sl-head{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:0 4px;min-height:36px}
  #sl-nav .sl-brand{font-weight:700;font-size:15px;color:var(--ink,#16191d);text-decoration:none;white-space:nowrap;overflow:hidden}
  #sl-nav .sl-btn{width:34px;height:34px;flex:0 0 34px;border:1px solid var(--line,#dde1e6);border-radius:8px;background:var(--panel,#fff);color:var(--ink-2,#5b6470);cursor:pointer;display:flex;align-items:center;justify-content:center}
  #sl-nav .sl-g{display:flex;flex-direction:column;gap:2px}
  #sl-nav .sl-gl{font-size:11px;font-weight:600;letter-spacing:.6px;text-transform:uppercase;color:var(--ink-2,#5b6470);padding:0 8px 3px}
  #sl-nav a.sl-i{position:relative;display:flex;align-items:center;gap:10px;min-height:36px;padding:0 8px;border-radius:8px;text-decoration:none;color:var(--ink,#16191d)}
  #sl-nav a.sl-i:hover{background:var(--panel-2,#f0f2f5)}
  #sl-nav a.sl-i.on{background:color-mix(in srgb,var(--accent,#2f6fdb) 14%,transparent);color:var(--accent,#2f6fdb);font-weight:600}
  #sl-nav a.sl-i svg{flex:0 0 18px}
  #sl-nav .sl-n{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #sl-nav .sl-b{font-size:11px;font-weight:700;padding:1px 7px;border-radius:99px;white-space:nowrap}
  #sl-nav .sl-b.red{background:var(--bad-bg,#fbe7e7);color:var(--bad,#d64545)}#sl-nav .sl-b.warn{background:var(--warn-bg,#fdf3dc);color:#8a5d00}
  #sl-nav .sl-b.ok{background:var(--ok-bg,#e5f6ec);color:var(--ok,#1f9d55)}#sl-nav .sl-b.mute{background:var(--unk-bg,#eef0f3);color:var(--ink-2,#5b6470);font-weight:500}
  #sl-nav .sl-foot{margin-top:auto;font-size:12px;color:var(--ink-2,#5b6470);padding:4px 8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  body.sl-collapsed #sl-nav .sl-gl,body.sl-collapsed #sl-nav .sl-n,body.sl-collapsed #sl-nav .sl-brand,body.sl-collapsed #sl-nav .sl-foot{display:none}
  body.sl-collapsed #sl-nav .sl-head{justify-content:center}
  body.sl-collapsed #sl-nav a.sl-i{justify-content:center;padding:0}
  body.sl-collapsed #sl-nav .sl-b{position:absolute;top:4px;right:4px;width:8px;height:8px;padding:0;font-size:0;border:2px solid var(--panel,#fff)}
  body.sl-collapsed #sl-nav .sl-b.mute{display:none}
  body.sl-collapsed #sl-nav .sl-g+.sl-g{border-top:1px solid var(--line,#dde1e6);padding-top:8px}
  #sl-menu{display:none}
  .sl-tabs{display:flex;gap:22px;flex-wrap:nowrap;overflow-x:auto;padding:0 16px;background:var(--panel,#fff);border-bottom:1px solid var(--line,#dde1e6)}
  .sl-tabs a{padding:10px 0 9px;text-decoration:none;color:var(--ink-2,#5b6470);border-bottom:2px solid transparent;white-space:nowrap;font-size:14px}
  .sl-tabs a.on{color:var(--ink,#16191d);font-weight:600;border-bottom-color:var(--accent,#2f6fdb)}
  .sl-crumb{font-size:12px;color:var(--ink-2,#5b6470);margin-right:4px;white-space:nowrap}
  body.sl-shell header.top a.home{display:none}
  .sl-soon{max-width:560px;margin:40px auto;text-align:center;color:var(--ink-2,#5b6470)}
  .sl-soon h2{color:var(--ink,#16191d);margin:0 0 8px}
  @media (max-width:820px){
    body.sl-shell,body.sl-shell.sl-collapsed{padding-left:0;--sl-w:280px}
    #sl-nav{transform:translateX(-105%);transition:transform .15s;box-shadow:4px 0 18px rgba(0,0,0,.2);z-index:9100}
    body.sl-open #sl-nav{transform:none}
    body.sl-collapsed #sl-nav .sl-gl,body.sl-collapsed #sl-nav .sl-n,body.sl-collapsed #sl-nav .sl-brand,body.sl-collapsed #sl-nav .sl-foot{display:revert}
    body.sl-collapsed #sl-nav a.sl-i{justify-content:flex-start;padding:0 8px}
    body.sl-collapsed #sl-nav .sl-b{position:static;width:auto;height:auto;padding:1px 7px;font-size:11px;border:0}
    #sl-nav .sl-collapse{display:none}
    #sl-menu{display:flex;position:fixed;z-index:9050;top:8px;left:8px;width:44px;height:44px;border:1px solid var(--line,#dde1e6);border-radius:10px;
      background:var(--panel,#fff);color:var(--ink,#16191d);align-items:center;justify-content:center;box-shadow:0 1px 4px rgba(0,0,0,.12)}
    body.sl-shell .top,body.sl-shell header.top,body.sl-shell .lab-h{padding-left:62px}
    #sl-scrim{position:fixed;inset:0;z-index:9090;background:rgba(17,20,24,.45);display:none}
    body.sl-open #sl-scrim{display:block}
  }`;
  const svg = (d, size = 18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"></path></svg>`;
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const store = {get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
                 set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }};
  let cfg = {page: "", here: "", navigate: null}, ctx = {crumb: "", title: "", tab: ""}, inited = false;
  const badges = {};

  function itemFor(path) {
    for (const g of NAV) for (const it of g.items) if (path === "/" + it.key || path.startsWith("/" + it.key + "/")) return [g, it];
    return [null, null];
  }

  function draw() {
    const nav = document.getElementById("sl-nav");
    if (!nav) return;
    nav.innerHTML = `<div class="sl-head"><a class="sl-brand" href="/hardware/antennas/signal-paths">Starlab Observatory</a>
      <button type="button" class="sl-btn sl-collapse" aria-label="Collapse or expand the sidebar">${svg(document.body.classList.contains("sl-collapsed") ? "M9 6l6 6-6 6" : "M15 6l-6 6 6 6", 16)}</button></div>` +
      NAV.map((g) => ({g, items: g.items.filter((it) => !it.probe || badges["has_" + it.badge] === true || cfg.here === it.key)}))
        .filter(({items}) => items.length).map(({g, items}) => `<div class="sl-g"><div class="sl-gl">${esc(g.label)}</div>${items.map((it) => {
        const b = it.soon ? {text: "soon", kind: "mute"} : badges[it.badge];
        return `<a class="sl-i${cfg.here === it.key ? " on" : ""}" href="${it.href}" title="${esc(it.name)}${b && b.title ? " · " + esc(b.title) : ""}" data-sl-key="${it.key}">${svg(it.icon)}<span class="sl-n">${esc(it.name)}</span>${b && b.text ? `<span class="sl-b ${b.kind}">${esc(b.text)}</span>` : ""}</a>`;
      }).join("")}</div>`).join("") +
      `<div class="sl-foot" id="sl-foot">${esc(document.getElementById("ver")?.textContent || "")}</div>`;
    nav.querySelector(".sl-collapse").onclick = () => {
      const c = !document.body.classList.contains("sl-collapsed");
      document.body.classList.toggle("sl-collapsed", c); store.set("starlab.sidebar", c ? "collapsed" : "open"); draw();
    };
  }

  function go(e) {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || a.target) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin) return;
    if (cfg.navigate && cfg.navigate(url.pathname + url.search)) {
      e.preventDefault();
      history.pushState(null, "", url.pathname + url.search);
      document.body.classList.remove("sl-open");
    }
  }

  async function probe(path) {
    try {
      const r = await fetch(path, {credentials: "same-origin", headers: {"X-AOBS-RF": "1"}});
      return r.ok ? await r.json() : null;
    } catch (e) { return null; }
  }
  async function poll(all) {
    const rf = await probe("/v1/rf");
    if (rf && rf.status) {
      const st = Object.values(rf.status);
      const rec = st.filter((s) => s && s.state === "RECORDING").length;
      const off = st.filter((s) => s && (s.connected === false || (s.presence && s.presence.state && s.presence.state !== "present"))).length;
      badges.rec = rec ? {text: `● ${rec} REC`, kind: "red", title: `${rec} recording now`} : null;
      badges.offline = off ? {text: `${off} offline`, kind: "warn", title: `${off} receiver(s) not on USB or not reachable`} : null;
    }
    if (all) {
      const [pw, sw, sl, bw, ro, ww, sg, ac, sd, s2] = await Promise.all([probe("/v1/piratewatch"), probe("/v1/sstvwatch"), probe("/v1/stratolink"),
                                                              probe("/v1/bluetooth"), probe("/v1/rfobs"), probe("/v1/world"), probe("/v1/subghz"),
                                                              probe("/v1/adsb"), probe("/v1/sonde"), probe("/v1/sats2m")]);
      // 2m Sats: PASS while a booked pass has R05, APRS while Direwolf listens between passes, OFF when turned off
      const S2 = {pass: ["PASS", "red"], aprs: ["APRS", "ok"], waiting: ["WAIT", "mute"], off: ["OFF", "mute"]};
      const s2b = s2 && (S2[s2.badge] || (s2.state === "error" ? ["ERR", "warn"] : null));
      badges.has_s2 = !!s2; badges.s2 = s2b ? {text: s2b[0], kind: s2b[1], title: s2.detail || s2.state} : null;
      // Sonde Watch: LIVE while a sonde is being decoded, SCAN while it holds R07, WAIT outside the windows or while the
      // ISS has R07, OFF when turned off or stopped
      const SD = {live: ["LIVE", "red"], scanning: ["SCAN", "ok"], waiting: ["WAIT", "mute"], yielding: ["ISS", "mute"], off: ["OFF", "mute"]};
      const sdb = sd && (SD[sd.badge] || (sd.state === "error" ? ["ERR", "warn"] : null));
      badges.has_sd = !!sd; badges.sd = sdb ? {text: sd.badge === "live" ? `LIVE ${(sd.live || []).length}` : sdb[0], kind: sdb[1],
        title: sd.detail || sd.state} : null;
      // Sub-GHz: a quiet green badge for a burst in the last minute; unplugged or off is normal and shows nothing
      const sgLast = sg && sg.last_burst && (Date.now() - new Date(sg.last_burst.at).getTime()) < 60000;
      badges.has_sg = !!sg; badges.sg = sgLast ? {text: "BURST", kind: "ok", title: `burst on ${(sg.last_burst.freq_hz / 1e6).toFixed(3)} MHz`} : null;
      // Aircraft Tracker: shown once installed; a quiet badge while it has R09 (someone has the page open)
      badges.has_ac = !!ac; badges.ac = ac && ac.state === "running"
        ? {text: `${(ac.now && ac.now.aircraft_now) || 0} ✈`, kind: "ok", title: `tracking on ${ac.receiver}`} : null;
      badges.has_pw = !!pw; badges.pw = pw && pw.state === "recording" ? {text: "LIVE", kind: "red", title: "recording now"} : null;
      const rx = sw && (sw.watchers || []).find((w) => w.state === "receiving");
      badges.has_sw = !!sw; badges.sw = rx ? {text: "RX", kind: "red", title: "receiving now"} : null;
      const fl = sl && (sl.active_flights || []).find((f) => f.mode === "flight");
      badges.has_bw = !!bw; badges.bw = bw && bw.summary && bw.summary.watched_present
        ? {text: String(bw.summary.watched_present), kind: "ok", title: `${bw.summary.watched_present} watched device(s) here`} : null;
      badges.has_ro = !!ro; badges.ro = ro && (ro.down || []).length
        ? {text: "DOWN", kind: "warn", title: `receiver feed down: ${ro.down.join(", ")}`} : null;
      badges.has_ww = !!ww; badges.ww = ww && ww.backend && !ww.backend.up ? {text: "DOWN", kind: "warn", title: "World Watch's backend is not answering"}
        : ww && ww.stale && ww.stale.length ? {text: `${ww.stale.length} stale`, kind: "warn", title: `stale feeds: ${ww.stale.join(", ")}`} : null;
      badges.has_sl = !!sl; badges.sl = fl ? {text: "FLIGHT", kind: "ok", title: `flight ${fl.name}`} : null;
    }
    draw();
  }

  function init(options) {
    cfg = Object.assign(cfg, options || {});
    if (inited) { draw(); return; }
    inited = true;
    const style = document.createElement("style"); style.id = "sl-style"; style.textContent = CSS; document.head.appendChild(style);
    document.body.classList.add("sl-shell");
    if (store.get("starlab.sidebar") === "collapsed") document.body.classList.add("sl-collapsed");
    const nav = document.createElement("nav"); nav.id = "sl-nav"; nav.setAttribute("aria-label", "Starlab");
    const menu = document.createElement("button"); menu.id = "sl-menu"; menu.type = "button"; menu.setAttribute("aria-label", "Menu");
    menu.innerHTML = svg("M4 7h16M4 12h16M4 17h16", 20);
    const scrim = document.createElement("div"); scrim.id = "sl-scrim";
    document.body.prepend(nav, menu, scrim);
    menu.onclick = () => document.body.classList.add("sl-open");
    scrim.onclick = () => document.body.classList.remove("sl-open");
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.body.classList.remove("sl-open"); });
    document.addEventListener("click", go);
    draw();
    poll(true);
    setInterval(() => { if (!document.hidden) poll(false); }, 30000);
    setInterval(() => { if (!document.hidden) poll(true); }, 15000);
  }

  // A tab bar under the page's header. Clicking a tab changes the URL to base/<key> and calls onTab(key).
  function tabs(mount, o) {
    let bar = mount.querySelector(":scope > .sl-tabs") || (mount.nextElementSibling && mount.nextElementSibling.classList.contains("sl-tabs") ? mount.nextElementSibling : null);
    if (!o || !o.tabs || !o.tabs.length) { if (bar) bar.remove(); setContext(o || {}); return; }
    if (!bar) { bar = document.createElement("div"); bar.className = "sl-tabs"; bar.setAttribute("role", "tablist"); mount.after(bar); }
    bar.innerHTML = o.tabs.map(([k, label]) => `<a role="tab" href="${o.base}/${k}" data-sl-tab="${k}" class="${k === o.tab ? "on" : ""}" aria-selected="${k === o.tab}">${esc(label)}</a>`).join("");
    bar.onclick = (e) => {
      const a = e.target.closest("a[data-sl-tab]");
      if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault(); e.stopPropagation();
      const k = a.dataset.slTab;
      history.pushState(null, "", `${o.base}/${k}`);
      bar.querySelectorAll("a").forEach((x) => { x.classList.toggle("on", x === a); x.setAttribute("aria-selected", String(x === a)); });
      setContext({...o, tab: k});
      o.onTab(k);
    };
    setContext(o);
  }

  function setContext(o) {
    const t = (o.tabs || []).find(([k]) => k === o.tab);
    ctx = {crumb: o.crumb || "", title: o.title || "", tab: t ? t[1] : ""};
    document.dispatchEvent(new CustomEvent("starlab-navigate", {detail: context()}));
  }
  function context() { return [ctx.crumb, ctx.title, ctx.tab].filter(Boolean).join(" › "); }
  function soon(title, what) {
    return `<div class="sl-soon"><h2>${esc(title)}: coming soon</h2><p>${esc(what)}</p></div>`;
  }

  // A watch page in one call: tabs under its header, one address per tab, and each tab showing the page's top-level
  // sections that belong to it (sections(el) -> tab key, or "" to keep it on every tab).
  function page(o) {
    const keys = o.tabs.map(([k]) => k);
    const fromPath = (p) => { const m = new RegExp("^" + o.base + "/([a-z-]+)/?$").exec(p); return m && keys.includes(m[1]) ? m[1] : null; };
    let tab = fromPath(location.pathname);
    if (!tab) { tab = (o.legacy && o.legacy()) || keys[0]; history.replaceState(null, "", `${o.base}/${tab}`); }
    const apply = () => {
      for (const root of document.querySelectorAll(o.root)) for (const el of root.children) {
        const k = o.sections(el);
        if (k) el.style.display = k === tab ? "" : "none";
      }
      if (o.onShow) o.onShow(tab);
    };
    const bar = () => tabs(document.querySelector(o.header), {crumb: o.crumb, title: o.title, base: o.base, tabs: o.tabs, tab,
                                                             onTab: (k) => { tab = k; apply(); }});
    init({page: o.page, here: o.here, navigate: (pq) => {
      const k = fromPath(new URL(pq, location.origin).pathname);
      if (!k) return false;
      tab = k; bar(); apply(); return true;
    }});
    bar();
    new MutationObserver(apply).observe(document.querySelector(o.watch || "body"), {childList: true, subtree: true});
    apply();
  }

  // Scheduler warnings name receivers one at a time ("R02 is not connected; R03 is busy ..."). Unplugged receivers are
  // normal (not all fit at once), so they are never a warning: a pass that only failed for that is one quiet grey line.
  // The rest are grouped per problem ("2 receivers busy: R04, R07"); every warning in full is under Details.
  const RXID = "([A-Za-z][\\w.-]*\\d[\\w.-]*)";
  const UNPLUGGED = new RegExp(RXID + " is not (?:connected|on USB)", "g");
  const GROUPS = [["not verified", new RegExp(RXID + " is not verified", "g")],
                  ["busy", new RegExp(RXID + " is busy", "g")],
                  ["removed", new RegExp(RXID + " no longer exists", "g")]];
  function groupWarnings(ws, o = {}) {
    ws = [...new Set((ws || []).map(String))];
    if (!ws.length) return "";
    const nat = (a, b) => a.localeCompare(b, undefined, {numeric: true});
    const reasons = (w) => w.replace(/^.*?no receiver can take this pass:\s*/, "").split(/;\s+/);
    const onlyUnplugged = (w) => /no receiver can take this pass:/.test(w) && reasons(w).every((r) => new RegExp("^" + RXID + " is not (?:connected|on USB)$").test(r.trim()));
    const quiet = ws.filter(onlyUnplugged), real = ws.filter((w) => !onlyUnplugged(w));
    const found = GROUPS.map(([what, re]) => {
      const ids = new Set();
      for (const w of real) for (const m of w.matchAll(re)) ids.add(m[1]);
      return {what, ids: [...ids].sort(nat)};
    }).filter((g) => g.ids.length);
    const other = real.filter((w) => !GROUPS.some(([, re]) => new RegExp(re.source).test(w)));
    const names = (ids) => ids.slice(0, 8).join(", ") + (ids.length > 8 ? ", …" : "");
    const details = (list) => `<details><summary>Details (${list.length})</summary><ul>${list.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details>`;
    let html = "";
    if (real.length) {
      const lines = [...found.map((g) => `<b>${g.ids.length} receiver${g.ids.length === 1 ? "" : "s"} ${g.what}:</b> ${esc(names(g.ids))}`),
                     ...other.slice(0, 3).map((w) => esc(w.length > 220 ? w.slice(0, 220) + "…" : w))];
      const more = other.length > 3 ? ` <span class="muted">(+${other.length - 3} more)</span>` : "";
      html += `<div class="banner warn sl-wg">${o.prefix ? `<b>${esc(o.prefix)}</b> ` : ""}${lines.join("<br>")}${more}${o.link || ""}${details(real)}</div>`;
    }
    if (quiet.length) {
      const ids = new Set();
      for (const w of quiet) for (const m of w.matchAll(UNPLUGGED)) ids.add(m[1]);
      html += `<div class="muted sl-wg sl-quiet">${quiet.length} pass${quiet.length === 1 ? "" : "es"} not booked because ${ids.size === 1 ? "its receiver is" : "their receivers are"} unplugged (${esc(names([...ids].sort(nat)))}).${details(quiet)}</div>`;
    }
    return html;
  }

  window.addEventListener("popstate", () => { if (cfg.navigate) cfg.navigate(location.pathname + location.search); });
  window.StarlabShell = {init, tabs, page, context, setContext, soon, itemFor, groupWarnings, refresh: () => poll(true), NAV};
})();
