/* 2m Sats on / off for the card of whichever receiver the watch uses (its sats2m.toml `receiver`, read from
   /v1/sats2m: nothing here names a receiver). Receiver cards carry <div data-s2-slot="SERIAL" hidden>;
   StarlabSats2m.mount(el) fills the one whose serial is the watch's and leaves the others hidden.
   Off = the watch lets the receiver go and books no new passes (passes it already booked stay booked: cancel those on
   the Scheduler page). On = planning, booking and idle APRS again. Served at /ui/sats2m-card.js by web/sats2m_proxy.py. */
"use strict";
window.StarlabSats2m = (() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  async function api(method, path, body) {
    const r = await fetch(path, {method, credentials: "same-origin",
      headers: {"X-AOBS-RF": "1", ...(body ? {"Content-Type": "application/json"} : {})},
      body: body ? JSON.stringify(body) : undefined});
    let d = {};
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    return {ok: r.ok, status: r.status, d};
  }
  const hhmm = (iso) => iso ? String(iso).slice(11, 16) + "Z" : "";

  function render(el, st, msg, busy) {
    const mine = !!st && !st.watch_down && st.receiver && el.dataset.s2Slot === st.receiver;
    el.hidden = !mine;
    if (!mine) { el.innerHTML = ""; return; }
    const on = !(st.settings && st.settings.enabled === false);
    const nx = st.next_pass;
    el.innerHTML = `
      <div style="margin-top:10px;padding-top:8px;border-top:1px solid var(--line, #ddd)"><b>2m Sats</b>
        <label style="display:inline-flex;gap:6px;align-items:center;margin-left:12px;cursor:pointer">
          <input type="checkbox" data-s2-toggle ${on ? "checked" : ""} ${busy ? "disabled" : ""}> ${on ? "on" : "off"}</label>
        <span class="muted small">${esc(st.state || "?")}${st.detail ? ` · ${esc(st.detail)}` : ""}</span>
        <p class="muted small" style="margin:4px 0 0">Satellite passes at ${esc(st.gain_db)} dB, APRS ${esc((st.aprs_hz / 1e6).toFixed(3))} MHz
          between them, bias tee ${esc(st.bias_tee)}.${nx ? ` Next: ${esc(nx.name)} ${esc(hhmm(nx.aos))}, max ${esc(nx.max_elevation_deg)}°.` : ""}
          <a href="/watches/sats2m/passes">2m Sats</a></p>
        ${st.usb_note ? `<p class="small" style="margin:4px 0 0">USB: ${esc(st.usb_note)}</p>` : ""}
        ${msg ? `<p class="small" style="margin:4px 0 0">${esc(msg)}</p>` : ""}</div>`;
  }

  let last = null, busy = false, msg = "", timer = null;
  const els = new Set();
  const draw = () => { for (const el of [...els]) { if (!el.isConnected) els.delete(el); else render(el, last, msg, busy); } };
  async function load(note) {
    const r = await api("GET", "/v1/sats2m");
    if (note !== undefined) msg = note;
    last = r.ok ? r.d : null;
    draw();
  }
  async function onChange(ev) {
    if (!ev.target.matches("[data-s2-toggle]") || busy) return;
    const on = ev.target.checked;
    busy = true; msg = on ? "Turning 2m Sats on…" : "Turning 2m Sats off…"; draw();
    const r = await api("POST", on ? "/v1/sats2m/on" : "/v1/sats2m/off", {});
    busy = false;
    await load(r.ok ? (on ? "On." : "Off: no new bookings; passes already booked stay on the Scheduler.")
                    : `Not changed: ${r.d.error || r.status}`);
  }
  function mount(el) {
    if (!el || els.has(el)) return;
    els.add(el);
    el.addEventListener("change", onChange);
    render(el, last, msg, busy);
    if (!timer) {
      load();
      timer = setInterval(() => { if (!document.hidden && !busy) load(); }, 15000);
    }
  }
  return {mount};
})();
