// Hardware › Stations (served as /ui/stations.js): field stations, the Pis and Macs with receivers of their own.
// Add one by its Tailscale name, run the one command Starlab shows on it, then watch its health here (every 30 s).
// A station that is off is normal (field machines are off a lot); it's only a problem during a session.
(function () {
  "use strict";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const CSS = `.st-add{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
  .st-add input{font:inherit;font-size:13px;padding:6px 9px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink)}
  .st-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
  .st-card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;font-size:13px}
  .st-card h4{margin:0 0 2px;font-size:15px;display:flex;gap:8px;align-items:center}.st-card .sub{color:var(--ink-2);font-size:12px;margin-bottom:8px}
  .st-card dl{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;margin:6px 0}.st-card dt{color:var(--ink-2)}.st-card dd{margin:0}
  .st-dot{width:9px;height:9px;border-radius:50%;background:var(--unk);display:inline-block}.st-dot.on{background:var(--ok)}
  .st-pill{font-size:11px;font-weight:600;border-radius:8px;padding:1px 7px;border:1px solid var(--line);color:var(--ink-2)}
  .st-cmd{margin:8px 0;padding:9px 10px;background:var(--panel-2);border-radius:8px;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
  .st-acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}.st-note{font-size:12.5px;color:var(--ink-2);margin:4px 0}
  .st-warn{color:var(--warn)}`;

  function mount(root) {
    if (!document.getElementById("st-style")) { const st = document.createElement("style"); st.id = "st-style"; st.textContent = CSS; document.head.appendChild(st); }
    const S = {list: [], cmds: {}, err: "", timer: null};
    root.innerHTML = `<p class="st-note">A field station is a Pi or a Mac with receivers of its own. Type its Tailscale name, then run the
      command Starlab shows on that machine once. Linux stations are dedicated radio machines (the brain gets logged sudo
      there); Macs are personal, so the brain gets no sudo on them.</p>
      <form class="st-add" id="st-add"><input id="st-host" placeholder="Tailscale name, e.g. comet-1" size="26" required>
        <input id="st-name" placeholder="Display name (optional)" size="20"><button class="btn small" type="submit">Add station</button></form>
      <div class="st-note st-warn" id="st-err"></div><div class="st-grid" id="st-grid"></div>`;
    const $ = (id) => root.querySelector("#" + id);
    const api = async (method, path, body) => {
      const r = await fetch(path, {method, credentials: "same-origin", headers: {"X-AOBS-RF": "1", "Content-Type": "application/json"},
                                   body: body ? JSON.stringify(body) : undefined});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || d.detail || r.statusText);
      return d;
    };
    const ago = (iso) => { if (!iso) return "never"; const s = (Date.now() - new Date(iso)) / 1000;
      return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 * 2 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`; };
    const gb = (b) => b == null ? "?" : `${(b / 1e9).toFixed(b > 1e11 ? 0 : 1)} GB`;

    function card(s) {
      const h = s.online ? (s.health || {}) : null, last = !s.online && s.health ? s.health.last : null;
      const cmd = S.cmds[s.id];
      const rows = [];
      if (h) {
        if (h.cpu_temp_c != null) rows.push(["CPU", `${h.cpu_temp_c} °C${h.load ? ` · load ${h.load[0].toFixed(2)}` : ""}`]);
        else if (h.load) rows.push(["Load", h.load[0].toFixed(2)]);
        if (h.disk) rows.push(["Disk", `${gb(h.disk.free_bytes)} free of ${gb(h.disk.total_bytes)}`]);
        rows.push(["Clock", h.clock && h.clock.synced === true ? "synced" : h.clock && h.clock.synced === false ? `<span class="st-warn">not synced</span>` : "unknown"]);
        rows.push(["SDRs", (h.sdrs || []).length ? h.sdrs.map((x) => esc(`${x.kind}${x.serial ? " " + x.serial : ""}${x.connection === "network" ? " (network)" : ""}`)).join("<br>") : "none found"]);
        if (h.battery) rows.push(["Power", h.battery.on_battery ? `<span class="${h.hold && h.hold.active ? "st-warn" : ""}">battery ${h.battery.percent ?? "?"}%</span>` : "plugged in"]);
        if (h.hold && h.hold.active) rows.push(["Session", `kept awake: ${esc(h.hold.reason || "a session")}`]);
        if (h.outbox && h.outbox.files) rows.push(["Products", `${h.outbox.files} waiting (${gb(h.outbox.bytes)})`]);
      } else if (last && last.sdrs) {
        rows.push(["Last SDRs", last.sdrs.map((x) => esc(x.kind)).join(", ") || "none"]);
      }
      const state = s.state === "enrolled" ? (s.online ? "online" : "off") : s.state === "installing" ? "installing…" : "waiting for install";
      return `<div class="st-card" data-id="${esc(s.id)}">
        <h4><span class="st-dot${s.online ? " on" : ""}"></span>${esc(s.name)} <span class="st-pill">${s.kind === "mac" ? "Mac · no sudo" : "Linux · brain has sudo"}</span></h4>
        <div class="sub">${esc(s.hostname)}${s.tailscale_ip ? " · " + esc(s.tailscale_ip) : ""} · ${esc(s.os || "")} · ${state}${s.state === "enrolled" ? " · seen " + ago(s.last_seen) : ""}</div>
        ${rows.length ? `<dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>` : ""}
        ${(h && h.warnings || []).map((w) => `<div class="st-note st-warn">⚠ ${esc(w)}</div>`).join("")}
        ${(s.notes || []).map((n) => `<div class="st-note">• ${esc(n)}</div>`).join("")}
        ${cmd ? `<div class="st-note">Run this ${esc(cmd.run_as)}. It works once, until ${new Date(cmd.station.code_expires).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"})}:</div>
          <div class="st-cmd">${esc(cmd.command)}</div>` : ""}
        <div class="st-acts">${cmd ? `<button class="btn small" data-copy="${esc(s.id)}">Copy command</button>` : ""}
          ${s.state === "enrolled" ? `<button class="btn small" data-check="${esc(s.id)}">Check now</button>` : ""}
          <button class="btn small" data-code="${esc(s.id)}">${s.state === "enrolled" ? "Reinstall command" : "New install command"}</button>
          <button class="btn small" data-remove="${esc(s.id)}">Remove</button></div></div>`;
    }
    function draw() {
      $("st-err").textContent = S.err;
      $("st-grid").innerHTML = S.list.length ? S.list.map(card).join("") : `<p class="muted">No field stations yet.</p>`;
    }
    async function load() {
      try { S.list = (await api("GET", "/v1/stations")).stations; S.err = ""; } catch (e) { S.err = e.message; }
      for (const st of S.list) {            // an install command made before enrollment is used up once it's enrolled
        const c = S.cmds[st.id];
        if (c && st.state === "enrolled" && c.station.state !== "enrolled") delete S.cmds[st.id];
      }
      draw();
    }
    $("st-add").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const d = await api("POST", "/v1/stations", {hostname: $("st-host").value.trim(), name: $("st-name").value.trim()});
        S.cmds[d.station.id] = d; $("st-host").value = ""; $("st-name").value = ""; S.err = d.online === false ? `${d.station.hostname} is offline on the tailnet right now; run the command when it's back.` : "";
      } catch (err) { S.err = err.message; }
      load();
    };
    $("st-grid").onclick = async (e) => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.copy) { await navigator.clipboard.writeText(S.cmds[b.dataset.copy].command); b.textContent = "Copied"; return; }
        if (b.dataset.check) { b.textContent = "Checking…"; await api("POST", `/v1/stations/${b.dataset.check}/check`); }
        if (b.dataset.code) S.cmds[b.dataset.code] = await api("POST", `/v1/stations/${b.dataset.code}/code`);
        if (b.dataset.remove) {
          if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = "Press again to remove"; return; }
          const d = await api("DELETE", `/v1/stations/${b.dataset.remove}`); delete S.cmds[b.dataset.remove];
          S.err = `Removed from Starlab. To remove the agent from the machine too: ${d.on_the_station}`;
        }
      } catch (err) { S.err = err.message; }
      load();
    };
    load();
    S.timer = setInterval(() => { if (!document.hidden) load(); }, 15000);
    return () => clearInterval(S.timer);
  }
  window.StarlabStations = {mount};
})();
