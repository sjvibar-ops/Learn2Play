(() => {
  const feedback = document.getElementById("attendanceFeedback");
  document.querySelectorAll(".attendance-resolution").forEach(form => form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!event.submitter || event.submitter.disabled || form.dataset.pending === "true") return;
    const outcome = event.submitter.value;
    const buttons = [...form.querySelectorAll("button")];
    const previousDisabled = buttons.map(button => button.disabled);
    form.dataset.pending = "true";
    buttons.forEach(button => button.disabled = true);
    try {
      const response = await fetch(`/api/admin/attendance/${form.dataset.id}/resolve`, {
        method: "POST", credentials: "same-origin",
        headers: {"Content-Type":"application/json", "X-CSRFToken":document.querySelector('meta[name="csrf-token"]').content},
        body: JSON.stringify({outcome, reason:form.elements.reason.value})
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.ok) throw new Error(data?.message || "Could not confirm the decision. Refresh to check the case.");
      feedback.textContent = data.message || "Attendance decision recorded.";
      window.location.reload();
    } catch (error) {
      feedback.textContent = error instanceof TypeError ? "Could not confirm the decision. Refresh to check the case." : error.message;
      buttons.forEach((button, index) => { button.disabled = previousDisabled[index]; });
      delete form.dataset.pending;
    }
  }));
})();
