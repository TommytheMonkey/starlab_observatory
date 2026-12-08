// Starlab Brain chat drawer, on every Starlab page (served as /ui/brain.js with the brain's address filled in).
// It embeds the brain's own chat page from monkeybrain (through monkeybrain's Tailscale Serve, which identifies you;
// Starlab's sign-in plays no part in it), and tells it what you are looking at so "why is this one noisy?" works.
(function () {
  "use strict";
  const BRAIN = __BRAIN_URL__;
  if (!BRAIN || window.top !== window) return;
  const origin = new URL(BRAIN).origin;
  const css = `#brain-tab{position:fixed;right:14px;bottom:14px;z-index:9000;border:0;border-radius:22px;padding:9px 14px;
    font:600 13px system-ui,sans-serif;background:#2f6fdf;color:#fff;box-shadow:0 2px 10px rgba(0,0,0,.25);cursor:pointer}
    #brain-tab.away{display:none}
    #brain-dock{position:fixed;top:0;right:0;bottom:0;width:min(460px,100vw);z-index:9001;background:#fff;
    box-shadow:-4px 0 18px rgba(0,0,0,.25);transform:translateX(105%);transition:transform .18s;display:flex;flex-direction:column}
    #brain-dock.open{transform:none}#brain-dock iframe{flex:1;border:0;width:100%}
    #brain-dock .bh{display:flex;justify-content:space-between;align-items:center;padding:4px 8px;font:12px system-ui,sans-serif;
    color:#667085;border-bottom:1px solid #e3e6ea}#brain-dock .bh button{border:0;background:none;font-size:16px;cursor:pointer;color:inherit}
    @media (prefers-color-scheme:dark){#brain-dock{background:#0f1216}#brain-dock .bh{border-color:#2a313a;color:#98a2b3}}`;
  const style = document.createElement("style"); style.textContent = css; document.head.appendChild(style);
  const tab = document.createElement("button"); tab.id = "brain-tab"; tab.type = "button"; tab.textContent = "Brain";
  tab.title = "Chat with the Starlab Brain";
  const dock = document.createElement("aside"); dock.id = "brain-dock"; dock.setAttribute("aria-hidden", "true");
  dock.innerHTML = '<div class="bh"><span>Starlab Brain (on monkeybrain)</span><button type="button" title="Close">✕</button></div>';
  let frame = null, lastRx = "", ready = false, pending = null;
  document.body.append(tab, dock);

  function context() {
    const names = {"/rf": "Station page", "/setup": "Setup wizard", "/piratewatch": "Pirate Watch",
                   "/sstvwatch": "SSTV Watch", "/stratolink": "Stratolink"};
    const shell = window.StarlabShell && window.StarlabShell.context();   // "Observe › Scheduler › Calendar"
    const parts = [shell || names[location.pathname] || location.pathname];
    const lab = document.getElementById("lab"), labT = document.getElementById("lab-title");
    if (!shell && lab && labT && (lab.classList.contains("open") || lab.getAttribute("aria-hidden") === "false") && labT.textContent.trim())
      parts.push(labT.textContent.trim());
    const dr = document.getElementById("drawer"), drT = document.getElementById("d-title");
    if (dr && drT && dr.getAttribute("aria-hidden") === "false" && drT.textContent.trim()) parts.push("details: " + drT.textContent.trim());
    if (lastRx) parts.push("receiver " + lastRx);
    if (location.hash) parts.push(location.hash);
    return parts.join(" > ");
  }
  function tell() { if (frame && frame.contentWindow) frame.contentWindow.postMessage({type: "starlab-context", page: context()}, origin); }
  document.addEventListener("click", e => {
    const el = e.target.closest && e.target.closest("[data-rx-lane],[data-open-rx],[data-rx]");
    if (el) lastRx = el.getAttribute("data-rx-lane") || el.getAttribute("data-open-rx") || el.getAttribute("data-rx") || lastRx;
    setTimeout(tell, 50);
  }, true);
  window.addEventListener("hashchange", tell);
  document.addEventListener("starlab-navigate", tell);           // the sidebar/tabs changed page or tab
  window.addEventListener("message", e => {
    if (e.origin !== origin || !e.data || e.data.type !== "brain-ready") return;
    ready = true; tell();
    if (pending) { frame.contentWindow.postMessage(pending, origin); pending = null; }
  });
  // System › Logs: "Ask the brain" on a line opens the drawer with that line attached (sent as data, not as words)
  document.addEventListener("starlab-ask", e => {
    const msg = {type: "starlab-ask", log: e.detail && e.detail.log};
    toggle(true);
    if (ready) frame.contentWindow.postMessage(msg, origin); else pending = msg;
  });
  function toggle(open) {
    if (open && !frame) {
      frame = document.createElement("iframe"); frame.src = BRAIN.replace(/\/$/, "") + "/?embed=1";
      frame.title = "Starlab Brain chat"; frame.allow = "clipboard-write"; dock.appendChild(frame);
    }
    dock.classList.toggle("open", open); dock.setAttribute("aria-hidden", String(!open)); tab.style.display = open ? "none" : "";
    if (open) tell();
  }
  // Keep the tab off other panels' buttons (e.g. a drawer's Save in its bottom-right corner): beside an open drawer,
  // dialog or lab panel it moves to that panel's left; with no room there (phone width, full-screen dialogs) it hides
  // until the panel closes.
  const PANELS = ".drawer.open, .lab.open, .pkd.open, .lbox.open, .dlg > .box, dialog[open], [aria-modal='true']";
  const GAP = 14;
  let size = null;
  function dodge() {
    let away = false, right = "";
    if (!dock.classList.contains("open")) {
      if (tab.offsetWidth) size = {w: tab.offsetWidth, h: tab.offsetHeight};
      if (size) {
        // where the tab sits when nothing is open (right:14px; bottom:14px)
        const t = {left: innerWidth - GAP - size.w, right: innerWidth - GAP, top: innerHeight - GAP - size.h, bottom: innerHeight - GAP};
        let edge = null;
        for (const p of document.querySelectorAll(PANELS)) {
          if (dock.contains(p)) continue;
          const r = p.getBoundingClientRect();
          if (!r.width || !r.height || r.left >= innerWidth || r.right <= 0) continue;     // closed or slid off screen
          if (r.left < t.right + GAP && r.right > t.left - GAP && r.top < t.bottom + GAP && r.bottom > t.top - GAP)
            edge = edge === null ? r.left : Math.min(edge, r.left);
        }
        if (edge !== null) {
          if (edge - size.w - 2 * GAP < 0 || edge < innerWidth * 0.25) away = true;
          else right = Math.round(innerWidth - edge + GAP) + "px";
        }
      }
    }
    if (tab.classList.contains("away") !== away) tab.classList.toggle("away", away);
    if (tab.style.right !== right) tab.style.right = right;
  }
  let queued = false;
  const later = () => { if (!queued) { queued = true; setTimeout(() => { queued = false; dodge(); }, 0); } };
  new MutationObserver(ms => { if (ms.some(m => m.target !== tab)) later(); }).observe(document.body, {subtree: true, childList: true, attributes: true,
    attributeFilter: ["class", "open", "aria-hidden", "aria-modal", "hidden", "style"]});
  window.addEventListener("resize", later);
  document.addEventListener("transitionend", later, true);   // drawers slide in; measure again once they have arrived
  later();                                                    // a panel may already be open (a link straight to one)
  tab.onclick = () => toggle(true);
  dock.querySelector(".bh button").onclick = () => toggle(false);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && dock.classList.contains("open")) toggle(false); });
})();
