// Starlab: the Google Calendar setup card, shared by the setup wizard (/setup) and Settings.
// Each page passes its own api() helper (same-origin fetch with the X-AOBS-RF header). Credentials go to the server
// write-only: nothing secret is ever sent back to the page.
"use strict";
(function () {
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const when = (iso) => iso ? new Date(iso).toLocaleString("en-US", {timeZone: "America/New_York", hour12: true, month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"}) : "";
  if (!document.getElementById("si-style")) {
    const st = document.createElement("style"); st.id = "si-style";
    st.textContent = `.si-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}.si-row input[type=text],.si-row input[type=password]{flex:1;min-width:200px;border:1px solid var(--line);background:var(--bg);color:var(--ink);border-radius:7px;padding:6px 9px;font:inherit}
.si-ok{color:var(--ok)}.si-bad{color:var(--bad)}.si-tbl{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}.si-tbl td{padding:4px 6px;border-bottom:1px solid var(--line);vertical-align:top}
.si-steps{font-size:13.5px;padding-left:20px;margin:6px 0 10px}.si-steps li{margin-bottom:6px}.si-pre{max-height:240px;overflow:auto;background:var(--panel-2);padding:10px;border-radius:8px;font-size:11.5px;white-space:pre}
.si-card label.si-l{display:block;font-size:12.5px;font-weight:600;color:var(--ink-2);margin:8px 0 3px}.si-card select{border:1px solid var(--line);background:var(--bg);color:var(--ink);border-radius:7px;padding:6px 9px;font:inherit}`;
    document.head.appendChild(st);
  }
  const checks = (c) => c ? `<table class="si-tbl">${c.checks.map((x) => `<tr><td>${x.ok ? "✅" : "❌"}</td><td><b>${esc(x.check)}</b></td><td>${esc(x.detail)}</td></tr>`).join("")}</table>` : "";
  const note = (m) => m ? `<p style="font-size:13px;margin:6px 0" class="${m.bad ? "si-bad" : "si-ok"}">${esc(m.text)}</p>` : "";

  // ---------------------------------------------------------------- Google Calendar
  function mountCalendar(el, {api}) {
    const C = {st: null, test: null, msg: null, err: null, id: null};
    async function load() {
      try { C.st = await api("/v1/integrations/calendar"); C.err = null; if (C.id == null) C.id = C.st.calendar_id || ""; }
      catch (e) { C.st = null; C.err = e.message; }
      render();
    }
    function render() {
      if (!C.st) { el.innerHTML = `<div class="si-card"><b>Google Calendar</b><div class="banner err">${esc(C.err || "Loading…")}</div></div>`; return; }
      const s = C.st, k = s.key || {}, on = s.enabled && s.publish;
      const state = !on ? `<span class="tag">off</span>` : s.running ? `<span class="tag ok">on</span>` : `<span class="tag fault">on, not publishing</span>`;
      const last = s.last_sync ? (s.last_sync.error ? `<span class="si-bad">last sync failed ${esc(when(s.last_sync.at))}: ${esc(s.last_sync.error)}</span>` : `last sync ${esc(when(s.last_sync.at))}`) : "";
      const email = k.client_email ? `<code>${esc(k.client_email)}</code> <button class="btn small" data-sc="copy-email">Copy</button>` : "the service account's e-mail address (shown after you upload the key)";
      const keyStep = s.credentials_in_config_file
        ? `<div class="banner info">This Starlab's calendar credentials are set in its configuration file (<code>${esc(s.config_file)}</code>, ${s.auth_mode === "oauth" ? "a Google account sign-in" : "a key file named there"}). They keep working; enter the calendar ID and test.</div>`
        : `<ol class="si-steps">
            <li>In <a href="https://console.cloud.google.com/" target="_blank" rel="noopener">Google Cloud</a>, pick or create a project and <a href="https://console.cloud.google.com/apis/library/calendar-json.googleapis.com" target="_blank" rel="noopener">enable the Google Calendar API</a>.</li>
            <li><a href="https://console.cloud.google.com/iam-admin/serviceaccounts" target="_blank" rel="noopener">Service accounts</a> → <i>Create service account</i> (no roles needed) → open it → <i>Keys</i> → <i>Add key</i> → <i>Create new key</i> → <i>JSON</i>. Your browser downloads a key file.</li>
            <li>Upload that file here:
              <div class="si-row">${k.present ? `<span class="tag ok">key uploaded</span>` : `<span class="tag warn">needed</span>`}
                <input type="file" accept=".json,application/json" data-sc-file style="max-width:260px">
                ${k.present ? `<button class="btn small" data-sc="remove-key">Remove key</button>` : ""}</div>
              ${k.error ? `<div class="banner err">${esc(k.error)}</div>` : ""}
              <div class="muted" style="font-size:12.5px">Stored in the server's secrets folder (readable only by Starlab). The key is never shown again or exported.</div></li>
            <li>In <a href="https://calendar.google.com/calendar/r/settings" target="_blank" rel="noopener">Google Calendar</a>, open the calendar's <i>Settings and sharing</i> → <i>Share with specific people</i> → add ${email} with <b>Make changes to events</b>.</li>
          </ol>`;
      el.innerHTML = `<div class="si-card"><div class="h" style="display:flex;gap:8px;align-items:center"><b>Google Calendar</b> ${state} <span class="muted" style="font-size:12.5px">${last}</span></div>
        <p class="muted" style="font-size:13px;margin:4px 0">Puts every booked recording on a Google calendar, kept up to date as plans change.</p>
        ${s.client_error ? `<div class="banner err">${esc(s.client_error)}</div>` : ""}
        ${keyStep}
        <label class="si-l">Calendar ID</label>
        <div class="si-row" style="margin:0"><input type="text" data-sc-id value="${esc(C.id)}" placeholder="…@group.calendar.google.com, or your Gmail address for your main calendar"></div>
        <div class="muted" style="font-size:12.5px">In the calendar's <i>Settings and sharing</i> → <i>Integrate calendar</i> → <i>Calendar ID</i>.</div>
        <div class="si-row"><button class="btn small" data-sc="test">Test connection</button>
          ${on ? `<button class="btn small" data-sc="enable">Save calendar ID</button><button class="btn small" data-sc="disable">Turn off</button>` : `<button class="btn small primary" data-sc="enable">Turn on</button>`}</div>
        <div class="muted" style="font-size:12.5px">Test connection adds a test event (dated 1 January 2000) and removes it again. Turn on tests first and takes effect at once.</div>
        ${note(C.msg)}${checks(C.test)}</div>`;
    }
    el.addEventListener("change", async (e) => {
      const f = e.target.closest("[data-sc-file]");
      if (!f || !f.files.length) return;
      C.msg = null;
      try {
        const text = await f.files[0].text();
        C.st = await api("/v1/integrations/calendar/key", {method: "PUT", body: JSON.stringify({key_json: text})});
        C.msg = {text: `Key saved for ${C.st.key.client_email}. Share the calendar with it next.`};
      } catch (err) { C.msg = {text: err.message, bad: true}; }
      render();
    });
    el.addEventListener("input", (e) => { if (e.target.matches("[data-sc-id]")) C.id = e.target.value; });
    el.addEventListener("click", async (e) => {
      const a = e.target.closest("[data-sc]");
      if (!a || !el.contains(a)) return;
      const act = a.dataset.sc; C.msg = null;
      try {
        if (act === "copy-email") { await navigator.clipboard.writeText(C.st.key.client_email); C.msg = {text: "E-mail address copied."}; }
        else if (act === "remove-key") {
          if (!a.dataset.armed) { a.dataset.armed = "1"; a.textContent = "Click again to remove"; return; }
          C.st = await api("/v1/integrations/calendar/key", {method: "DELETE"}); C.test = null; C.msg = {text: "Key removed."};
        } else if (act === "test") {
          a.disabled = true; a.textContent = "Testing…";
          C.test = await api("/v1/integrations/calendar/test", {method: "POST", body: JSON.stringify({calendar_id: C.id})});
          C.msg = C.test.ok ? {text: "Starlab can add events to this calendar."} : {text: "The test failed; see below.", bad: true};
        } else if (act === "enable") {
          a.disabled = true; a.textContent = "Testing…";
          const r = await api("/v1/integrations/calendar/enable", {method: "POST", body: JSON.stringify({calendar_id: C.id})});
          C.test = r.test; C.st = r.status;
          C.msg = r.ok ? {text: "Google Calendar is on. Booked recordings appear within a few minutes."} : {text: "Not turned on: the test failed; see below.", bad: true};
        } else if (act === "disable") {
          const r = await api("/v1/integrations/calendar/disable", {method: "POST", body: "{}"}); C.st = r.status;
          C.msg = {text: "Google Calendar is off. Events already on the calendar stay there."};
        }
        if (act !== "enable" && act !== "disable" && act !== "remove-key") C.st = await api("/v1/integrations/calendar");
      } catch (err) { C.msg = {text: err.message, bad: true}; }
      render();
    });
    load();
    return {reload: load};
  }

  window.StarlabIntegrations = {mountCalendar};
})();
