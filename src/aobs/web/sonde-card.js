/* OBS-R07's receiver card: Sonde Watch's IQ check of 400-406 MHz (the noise floor the eggbeater › bandstop › LaNA chain
   gives the sondes) and who has R07. StarlabSonde.mount(element) shows it; one poller per page (/v1/sonde/iq every
   30 s). "Run now" sweeps only while R07 is free; otherwise the watch runs one each time it takes R07. Served at
   /ui/sonde-card.js by web/sonde_proxy.py. */
"use strict";
window.StarlabSonde = (() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const ago = (iso) => {
    if (!iso) return "never";
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!isFinite(s)) return esc(iso);
    if (s < 90) return "just now";
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 172800) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  };
  async function api(method, path) {
    const r = await fetch(path, {method, credentials: "same-origin",
      headers: {"X-AOBS-RF": "1", ...(method === "POST" ? {"Content-Type": "application/json"} : {})},
      body: method === "POST" ? "{}" : undefined});
    let d = {};
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    return {ok: r.ok, status: r.status, d};
  }
  function spark(c) {
    const b = c.bins || [];
    if (b.length < 2) return "";
    const W = 300, H = 60, lo = Math.min(...b), hi = Math.max(...b, lo + 1);
    const y = (v) => (H - 4 - (v - lo) / (hi - lo) * (H - 8)).toFixed(1);
    const pts = b.map((v, i) => `${(i / (b.length - 1) * W).toFixed(1)},${y(v)}`).join(" ");
    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:420px;height:auto;display:block;margin:4px 0" role="img"
        aria-label="400 to 406 MHz, ${esc(lo)} to ${esc(hi)} dB">
      <line x1="0" x2="${W}" y1="${y(c.floor_db)}" y2="${y(c.floor_db)}" stroke="currentColor" stroke-dasharray="3 3" opacity=".35"/>
      <polyline points="${pts}" fill="none" stroke="var(--accent, #2f6fdb)" stroke-width="1.3"/></svg>
      <div class="muted small" style="display:flex;justify-content:space-between;max-width:420px"><span>400 MHz</span><span>403</span><span>406 MHz</span></div>`;
  }
  function render(el, st, iq, msg, busy) {
    if (!iq) { el.innerHTML = `<p class="muted">${esc(msg || "Loading…")}</p>`; return; }
    if (iq.watch_down || iq.installed === false) {
      el.innerHTML = `<p class="muted">${esc(iq.error || "Sonde Watch is not installed.")}</p>`; return;
    }
    const c = (iq.checks || [])[0], prev = (iq.checks || [])[1];
    const trend = c && prev ? ` (${c.floor_db - prev.floor_db >= 0 ? "+" : ""}${(c.floor_db - prev.floor_db).toFixed(1)} dB since the one before)` : "";
    el.innerHTML = `
      <p style="margin:0 0 6px">${st ? `<b>${esc(st.badge === "live" ? "Decoding a sonde" : st.badge === "scanning" ? "Sonde Watch has R07, scanning"
        : st.badge === "yielding" ? "With the ISS pass (Sonde Watch waits)" : "Sonde Watch is not using R07")}</b> <span class="muted small">${esc(st.detail || "")}</span>` : ""}</p>
      ${c ? `<dl class="kv"><dt>Noise floor</dt><dd><b>${esc(c.floor_db)} dB</b>${esc(trend)}</dd>
        <dt>Strongest</dt><dd>${esc(c.peak_db)} dB at ${esc(c.peak_mhz)} MHz</dd>
        <dt>Checked</dt><dd>${ago(c.t)} · ${esc(c.why || "")}</dd></dl>${spark(c)}`
        : `<p class="muted small">No IQ check yet: Sonde Watch runs one each time it takes R07.</p>`}
      <div style="margin-top:6px"><button class="btn small" data-sonde="iq" ${busy || iq.running ? "disabled" : ""}
        title="${iq.running ? "R07 is decoding: the next check runs when Sonde Watch next takes it" : "A 10 s rtl_power sweep, bias tee on (LaNA powered)"}">Run IQ check now</button>
        <a class="small" href="/watches/sonde/live" style="margin-left:10px">Sonde Watch</a></div>
      ${iq.note ? `<p class="small" style="margin:6px 0 0">${esc(iq.note)}</p>` : ""}
      ${msg ? `<p class="small" style="margin:6px 0 0">${esc(msg)}</p>` : ""}`;
  }
  const els = new Set();
  let st = null, iq = null, msg = "", busy = false, timer = null;
  const draw = () => { for (const el of [...els]) { if (!el.isConnected) els.delete(el); else render(el, st, iq, msg, busy); } };
  async function poll() {
    const [a, b] = await Promise.all([api("GET", "/v1/sonde"), api("GET", "/v1/sonde/iq")]);
    st = a.ok ? a.d : null;
    iq = b.ok ? b.d : (a.status === 404 ? {installed: false, error: a.d.error} : {watch_down: true, error: b.d.error || a.d.error});
    draw();
  }
  async function runNow() {
    busy = true; msg = "Sweeping 400-406 MHz (about 20 s)…"; draw();
    const r = await api("POST", "/v1/sonde/iq-check");
    if (!r.ok) { msg = r.d.error || `HTTP ${r.status}`; busy = false; draw(); return; }
    setTimeout(async () => { await poll(); busy = false; msg = ""; draw(); }, 25000);
  }
  document.addEventListener("click", (e) => { if (e.target.closest("[data-sonde='iq']")) runNow(); });
  function mount(el) {
    els.add(el);
    render(el, st, iq, msg, busy);
    if (!timer) { poll().catch(() => {}); timer = setInterval(() => { if (!document.hidden && els.size) poll().catch(() => {}); }, 30000); }
    else draw();
  }
  return {mount};
})();
