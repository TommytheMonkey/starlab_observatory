/* OBS-R09: RF log / pirate watch handover and the RF log's antenna and gain, for the Bluetooth page and R09's receiver card.
   StarlabRflog.mount(element) shows it there; one poller per page (/v1/rflog every 15 s). Writes go through Starlab's
   sign-in (same-origin cookie + X-AOBS-RF). Served at /ui/rflog.js by web/rflog_proxy.py. */
"use strict";
window.StarlabRflog = (() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const ago = (iso) => {
    if (!iso) return "never";
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!isFinite(s)) return esc(iso);
    if (s < 90) return "just now";
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    return `${Math.round(s / 3600)} h ago`;
  };
  async function api(method, path, body) {
    const r = await fetch(path, {method, credentials: "same-origin",
      headers: {"X-AOBS-RF": "1", ...(body ? {"Content-Type": "application/json"} : {})},
      body: body ? JSON.stringify(body) : undefined});
    let d = {};
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    return {ok: r.ok, status: r.status, d};
  }
  const toggle = (id, on, label, busy) =>
    `<label style="display:inline-flex;gap:6px;align-items:center;margin-right:14px;cursor:pointer">
       <input type="checkbox" data-rflog="${id}" ${on ? "checked" : ""} ${busy ? "disabled" : ""}> ${esc(label)}</label>`;

  function render(el, d, msg, busy) {
    if (!d) { el.innerHTML = `<p class="muted">${esc(msg || "Loading…")}</p>`; return; }
    if (d.watch_down) {
      el.innerHTML = `<p><span class="tag bad">RF log watch not answering</span> ${esc(d.error || "")}</p>`;
      return;
    }
    const st = d.status || {}, p = d.pirate || {};
    const owner = d.owner, port = st.antenna_port;
    const pirateTxt = !p.reachable ? "not answering" : p.released ? "off (released until turned on)" : (p.state || "?");
    el.innerHTML = `
      <p style="margin:0 0 8px"><b>${esc(d.who_has)}</b></p>
      <div>${toggle("rflog", owner === "rflog", "RF log (rtl_433 → BlueWatch)", busy)}
           ${toggle("piratewatch", owner === "piratewatch", "Pirate watch", busy)}</div>
      <p class="muted small" style="margin:6px 0">Turning one on turns the other off: the one giving R09 up stops first.
        Scheduled recordings on R09 always come first; the RF log waits for them.</p>
      <dl class="kv">
        <dt>RF log</dt><dd>${esc(st.state || "?")}${st.detail ? ` · ${esc(st.detail)}` : ""}</dd>
        <dt>Decodes</dt><dd>${esc(st.decodes ?? 0)} since start · last ${ago(st.last_decode_at)} · BlueWatch
          ${st.feed_clients ? `<span class="tag ok">connected</span>` : `<span class="tag">not connected</span>`}</dd>
        <dt>Hopping</dt><dd>${esc((st.plan || []).join(" → "))} · ${esc(st.hop_s)} s each</dd>
        <dt>Pirate watch</dt><dd>${esc(pirateTxt)}</dd>
        <dt>Antenna</dt><dd>${st.antenna_direct ? `${esc(st.antenna || "")} <span class="muted small">(wired directly, no antenna switch)</span>` : `<select data-rflog="antenna" ${busy || owner === "piratewatch" ? "disabled" : ""}>
            ${Object.entries(d.antennas || {}).map(([k, v]) => `<option value="${esc(k)}" ${+k === port ? "selected" : ""}>ANTSW-01 port ${esc(k)}: ${esc(v)}</option>`).join("")}
          </select>${owner === "piratewatch" ? ` <span class="muted small">the pirate watch uses its own antenna setting</span>` : ""}`}</dd>
        <dt>Gain</dt><dd><select data-rflog="gain" ${busy || owner === "piratewatch" ? "disabled" : ""}>
            ${(d.gains || ["auto"]).map((g) => `<option value="${esc(g)}" ${g === st.gain ? "selected" : ""}>${g === "auto" ? "auto (AGC)" : `${esc(g)} dB`}</option>`).join("")}
          </select> <span class="muted small">R09's tuner gain; changing it restarts rtl_433 (about 2 s)</span></dd>
      </dl>
      <p class="muted small" style="margin:4px 0 0">${esc(d.coverage_note || "")}${!st.antenna_direct && port !== 2 ? ` <span class="tag bad">port ${esc(port)} hears little on these bands</span>` : ""}</p>
      ${msg ? `<p class="small" style="margin:6px 0 0">${esc(msg)}</p>` : ""}`;
  }

  // One poller for the page; any number of places show it (the Bluetooth panel, R09's card). Cards are re-rendered
  // by their page, so mount() may be called again with a fresh element: elements that left the page are dropped.
  let last = null, busy = false, msg = "", timer = null;
  const els = new Set();
  const draw = () => { for (const el of [...els]) { if (!el.isConnected) els.delete(el); else render(el, last, msg, busy); } };
  async function load(note) {
    const r = await api("GET", "/v1/rflog");
    if (note !== undefined) msg = note;
    if (r.status === 401) { for (const el of els) el.innerHTML = `<p class="muted">Sign in to Starlab to see the RF log.</p>`; return; }
    last = r.d;
    draw();
  }
  async function onChange(ev) {
    const what = ev.target.dataset.rflog;
    if (!what || busy) return;
    busy = true;
    let r;
    if (what === "antenna") {
      msg = "Switching the antenna…"; draw();
      r = await api("POST", "/v1/rflog/antenna", {port: +ev.target.value});
    } else if (what === "gain") {
      msg = "Setting the gain…"; draw();
      r = await api("POST", "/v1/rflog/gain", {gain: ev.target.value});
    } else {
      const owner = ev.target.checked ? what : "none";
      msg = owner === "none" ? "Turning off…" : `Handing OBS-R09 to the ${what === "rflog" ? "RF log" : "pirate watch"}…`;
      draw();
      r = await api("POST", "/v1/rflog/owner", {owner});
    }
    busy = false;
    await load(r.ok ? (r.d.warning || (r.d.notes || []).join("; ") || "Done.") : `Not changed: ${r.d.detail || r.d.error || r.status}`);
  }
  function mount(el) {
    if (!el || els.has(el)) return;
    els.add(el);
    el.addEventListener("change", onChange);
    if (last) render(el, last, msg, busy); else render(el, null, "Loading…", false);
    if (!timer) {
      load();
      timer = setInterval(() => { if (!document.hidden && !busy) load(); }, 15000);
    }
  }
  return {mount};
})();
