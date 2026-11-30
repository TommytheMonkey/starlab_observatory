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
  tab.onclick = () => toggle(true);
  dock.querySelector(".bh button").onclick = () => toggle(false);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && dock.classList.contains("open")) toggle(false); });
})();
