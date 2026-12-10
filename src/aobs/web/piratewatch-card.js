/* Pirate watch on / off for the receiver card of whichever receiver the watch uses (its piratewatch.toml `receiver`,
   read from /v1/piratewatch: nothing here names a receiver). Receiver cards carry <div data-pw-slot="SERIAL" hidden>;
   StarlabPirateCard.mount(el) fills the one whose serial is the watch's and leaves the others hidden.
   Off = release until turned back on (/v1/piratewatch/release, 0 minutes); on = resume. Scheduled recordings on the
   receiver always come first either way (the broker ends the watch's lease for them).
   Served at /ui/piratewatch-card.js by web/piratewatch_proxy.py. */
"use strict";
window.StarlabPirateCard = (() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  async function api(method, path, body) {
    const r = await fetch(path, {method, credentials: "same-origin",
      headers: {"X-AOBS-RF": "1", ...(body ? {"Content-Type": "application/json"} : {})},
      body: body ? JSON.stringify(body) : undefined});
    let d = {};
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    return {ok: r.ok, status: r.status, d};
  }

  function render(el, st, msg, busy) {
    const mine = !!st && !st.watch_down && st.receiver && el.dataset.pwSlot === st.receiver;
    el.hidden = !mine;
    if (!mine) { el.innerHTML = ""; return; }
    const on = !st.released;
    el.innerHTML = `
      <div style="margin-top:10px;padding-top:8px;border-top:1px solid var(--line, #ddd)"><b>Pirate watch</b>
        <label style="display:inline-flex;gap:6px;align-items:center;margin-left:12px;cursor:pointer">
          <input type="checkbox" data-pw-toggle ${on ? "checked" : ""} ${busy ? "disabled" : ""}> ${on ? "on" : "off"}</label>
        <span class="muted small">${esc(st.state || "?")}${st.detail ? ` · ${esc(st.detail)}` : ""}</span>
        <p class="muted small" style="margin:4px 0 0">Satcom 243-270 MHz on ${esc(st.receiver)}. Scheduled recordings on it
          always come first. <a href="/watches/piratewatch/live">Pirate Watch</a></p>
        ${msg ? `<p class="small" style="margin:4px 0 0">${esc(msg)}</p>` : ""}</div>`;
  }

  let last = null, busy = false, msg = "", timer = null;
  const els = new Set();
  const draw = () => { for (const el of [...els]) { if (!el.isConnected) els.delete(el); else render(el, last, msg, busy); } };
  async function load(note) {
    const r = await api("GET", "/v1/piratewatch");
    if (note !== undefined) msg = note;
    last = r.ok ? r.d : null;
    draw();
  }
  async function onChange(ev) {
    if (!ev.target.matches("[data-pw-toggle]") || busy) return;
    const on = ev.target.checked;
    busy = true; msg = on ? "Turning the pirate watch on…" : "Turning the pirate watch off…"; draw();
    const r = on ? await api("POST", "/v1/piratewatch/resume", {})
                 : await api("POST", "/v1/piratewatch/release", {minutes: 0});
    busy = false;
    await load(r.ok ? (r.d.note || "Done.") : `Not changed: ${r.d.detail || r.d.error || r.status}`);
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
