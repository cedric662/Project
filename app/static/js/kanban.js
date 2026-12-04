// Member 3: drag a card to another column -> PATCH /board/tasks/<id>/status
(function () {
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let dragged = null;

  document.querySelectorAll(".th-task-card").forEach((card) => {
    card.addEventListener("dragstart", () => { dragged = card; });
  });

  document.querySelectorAll(".th-column[data-status]").forEach((column) => {
    column.addEventListener("dragover", (e) => { e.preventDefault(); column.classList.add("th-drop-target"); });
    column.addEventListener("dragleave", () => column.classList.remove("th-drop-target"));
    column.addEventListener("drop", async (e) => {
      e.preventDefault();
      column.classList.remove("th-drop-target");
      if (!dragged || dragged.parentElement === column.querySelector(".th-column-body")) return;
      const status = column.dataset.status;
      const body = { status: status, column_id: column.dataset.columnId || null };

      // Review gate: sending for review needs a link to the work.
      if (status === "with_reviewer" && !dragged.closest('[data-status="with_reviewer"]')) {
        const link = window.prompt("Paste a link to your work (required to send for review):");
        if (!link) return;
        body.review_link = link;
      }

      const res = await fetch("/board/tasks/" + dragged.dataset.taskId + "/status", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify(body),
      });
      if (res.ok) {
        window.location.reload();          // reload so holder, counts and order are all fresh
      } else {
        const data = await res.json().catch(() => ({}));
        window.alert(data.message || "That move is not allowed.");
      }
    });
  });
})();
