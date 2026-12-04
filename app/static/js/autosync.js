// Member 1: auto sync. While the site is open, asks the server to sync Outlook email,
// Outlook Calendar and the inbox folder every few minutes (AUTO_SYNC_SECONDS in config.py).
// The server skips the run if another tab synced recently, so many open tabs are fine.
(function () {
  const seconds = parseInt(document.body.dataset.autosync || "0", 10);
  if (!seconds) return;
  const token = document.querySelector('meta[name="csrf-token"]').content;

  function label(text) {
    const el = document.getElementById("last-sync");
    if (el) el.textContent = text;
  }

  function toast(message, link) {
    const area = document.getElementById("toast-area");
    if (!area || !window.bootstrap) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.innerHTML = '<div class="toast-header"><strong class="me-auto">Auto sync</strong>' +
      '<button type="button" class="btn-close" data-bs-dismiss="toast"></button></div><div class="toast-body"></div>';
    el.querySelector(".toast-body").textContent = message;
    if (link) el.querySelector(".toast-body").addEventListener("click", () => { window.location = link; });
    area.appendChild(el);
    new bootstrap.Toast(el, { delay: 8000 }).show();
  }

  function busyTyping() {
    const a = document.activeElement;
    return a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT") && a.value;
  }

  async function sync() {
    try {
      const res = await fetch("/capture/sync/auto.json", { method: "POST", headers: { "X-CSRF-Token": token } });
      if (!res.ok) return;
      const d = await res.json();
      if (!d.enabled) return;
      if (d.last) label("Auto sync every " + Math.round(seconds / 60) + " min · last " + d.last);
      if (d.skipped) return;
      const parts = [];
      if (d.messages) parts.push(d.messages + " new message" + (d.messages > 1 ? "s" : ""));
      if (d.tasks) parts.push(d.tasks + " suggested task" + (d.tasks > 1 ? "s" : ""));
      if (d.meetings) parts.push(d.meetings + " calendar change" + (d.meetings > 1 ? "s" : ""));
      if (!parts.length) return;
      toast(parts.join(", ") + ".", d.tasks ? "/review/" : "/inbox/");
      // On the inbox, show the new items straight away (unless the user is typing).
      if (location.pathname.startsWith("/inbox") && !busyTyping()) setTimeout(() => location.reload(), 1500);
    } catch (e) { /* offline: try again next time */ }
  }

  sync();                                   // the server skips this if a sync ran in the last few minutes
  setInterval(sync, seconds * 1000);
})();
