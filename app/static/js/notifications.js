// Member 3: pop-up notifications. Asks the server every 30 seconds for unread ones.
(function () {
  const shown = new Set();
  let firstRun = true;

  async function poll() {
    try {
      const res = await fetch("/board/notifications/unread.json");
      if (!res.ok) return;
      const data = await res.json();
      const badge = document.getElementById("unread-badge");
      if (badge) { badge.textContent = data.count; badge.hidden = data.count === 0; }
      for (const n of data.items) {
        if (shown.has(n.id)) continue;
        shown.add(n.id);
        if (!firstRun) showToast(n);      // don't replay old ones on every page load
      }
      firstRun = false;
    } catch (e) { /* offline: try again next time */ }
  }

  function showToast(n) {
    const area = document.getElementById("toast-area");
    const el = document.createElement("div");
    el.className = "toast";
    el.innerHTML = '<div class="toast-header"><strong class="me-auto">Task Hub</strong>' +
      '<button type="button" class="btn-close" data-bs-dismiss="toast"></button></div>' +
      '<div class="toast-body"></div>';
    el.querySelector(".toast-body").textContent = n.message;
    if (n.link) el.querySelector(".toast-body").addEventListener("click", () => { window.location = n.link; });
    area.appendChild(el);
    new bootstrap.Toast(el, { delay: 8000 }).show();
  }

  // Outlook Calendar: pop-up 15 minutes before a meeting (only for users who connected Microsoft).
  const alerted = new Set();
  async function pollMeetings() {
    try {
      const res = await fetch("/board/meetings/soon.json");
      if (!res.ok) return;
      const data = await res.json();
      for (const m of data.items) {
        if (alerted.has(m.id)) continue;
        alerted.add(m.id);
        showToast({ message: "Meeting in " + m.minutes + " min: " + m.subject + (m.link ? " (open the brief)" : ""), link: m.link || null });
      }
    } catch (e) { /* try again next time */ }
  }

  poll();
  setInterval(poll, 30000);
  pollMeetings();
  setInterval(pollMeetings, 60000);
})();
