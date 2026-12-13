(() => {
  const feedback = document.getElementById("paymentFeedback");
  const qr = document.getElementById("paymentQr");
  if (qr) {
    const stage = document.getElementById("paymentQrStage");
    const loading = document.getElementById("paymentQrLoading");
    const image = document.getElementById("paymentQrImage");
    const unavailable = document.getElementById("paymentQrUnavailable");
    const instructions = document.getElementById("paymentQrInstructions");
    const retry = document.getElementById("paymentQrRetry");

    const setQrState = state => {
      const isLoading = state === "loading";
      const isLoaded = state === "loaded";
      const isError = state === "error";
      if (stage && stage.dataset) stage.dataset.qrState = state;
      if (loading) loading.hidden = !isLoading;
      if (image) image.hidden = !isLoaded;
      if (instructions) instructions.hidden = !isLoaded;
      if (unavailable) unavailable.hidden = !isError;
      if (retry) retry.disabled = isLoading;
    };

    const handleLoad = () => {
      setQrState(qr.naturalWidth > 0 ? "loaded" : "error");
    };
    const handleError = () => {
      setQrState("error");
    };

    qr.addEventListener("load", handleLoad);
    qr.addEventListener("error", handleError);

    if (retry) {
      retry.addEventListener("click", () => {
        const baseSrc = (qr.dataset && qr.dataset.qrSrc) || qr.getAttribute?.("src") || qr.src || "";
        if (!baseSrc) return;
        setQrState("loading");
        const separator = baseSrc.includes("?") ? "&" : "?";
        qr.src = `${baseSrc}${separator}_retry=${Date.now()}`;
      });
    }

    if (qr.complete) {
      setQrState(qr.naturalWidth > 0 ? "loaded" : "error");
    } else {
      setQrState(loading ? "loading" : "error");
    }
  }
  function clearFeedback(form) {
    const inline = form?.querySelector?.(".payment-card-feedback");
    if (inline) {
      inline.textContent = "";
      inline.hidden = true;
      inline.removeAttribute?.("data-tone");
    }
    if (feedback) {
      feedback.textContent = "";
      feedback.removeAttribute?.("data-tone");
    }
  }

  function showFeedback(form, message, tone = "error") {
    const inline = form?.querySelector?.(".payment-card-feedback");
    if (inline) {
      inline.textContent = message;
      if (inline.dataset) inline.dataset.tone = tone;
      inline.hidden = false;
    }
    if (feedback) {
      feedback.textContent = message;
      if (feedback.dataset) feedback.dataset.tone = tone;
    }
  }

  async function send(form, url, body, json = false, submitter = null) {
    if (form.dataset?.submitting === "true") return;
    if (form.dataset) form.dataset.submitting = "true";
    form.setAttribute?.("aria-busy", "true");
    clearFeedback(form);

    const buttons = [...form.querySelectorAll("button")];
    const disabledBefore = buttons.map(b => b.disabled);
    const originalLabel = submitter ? submitter.textContent : null;
    buttons.forEach(b => { b.disabled = true; });
    if (submitter && "textContent" in submitter) submitter.textContent = "Submitting…";

    try {
      const csrfMeta = document.querySelector('meta[name="csrf-token"]');
      const csrfToken = csrfMeta?.content || "";
      if (!csrfToken) {
        throw new Error("Security token is missing. Reload the page and try again.");
      }
      const headers = {
        "X-CSRFToken": csrfToken,
        "Accept": "application/json",
      };
      if (json) headers["Content-Type"] = "application/json";
      const response = await fetch(url, {method:"POST", credentials:"same-origin", headers, body});
      let result = null;
      if (typeof response.text === "function") {
        const rawText = await response.text();
        if (rawText) {
          try {
            result = JSON.parse(rawText);
          } catch {
            result = null;
          }
        }
      } else if (typeof response.json === "function") {
        try {
          result = await response.json();
        } catch {
          result = null;
        }
      }
      if (!result || typeof result !== "object") {
        throw new Error(
          response.status === 401 || response.status === 403
            ? "Your administrator session may have expired. Reload the page and sign in again."
            : `Unexpected server response (HTTP ${response.status}). Reload the page and try again.`
        );
      }
      if (!response.ok || !result.ok) {
        throw new Error(result.message || `Request failed (HTTP ${response.status}).`);
      }
      if (result.already_approved) {
        showFeedback(form, "This receipt revision was already approved. Reload to see the saved decision.", "success");
        buttons.forEach((b, i) => { b.disabled = disabledBefore[i]; });
        if (submitter && originalLabel !== null) submitter.textContent = originalLabel;
        return;
      }
      showFeedback(form, result.message || "Decision saved. Refreshing queue…", "success");
      window.location.reload();
    } catch (error) {
      showFeedback(form, error?.message || "Request failed. Please try again.", "error");
      buttons.forEach((b, i) => { b.disabled = disabledBefore[i]; });
      if (submitter && originalLabel !== null) submitter.textContent = originalLabel;
    } finally {
      if (form.dataset) delete form.dataset.submitting;
      form.removeAttribute?.("aria-busy");
    }
  }

  document.getElementById("paymentSubmission")?.addEventListener("submit", event => {
    event.preventDefault();
    const form = event.target;
    const file = form.elements.receipt?.files?.[0];
    if (file && file.size > 5 * 1024 * 1024) {
      showFeedback(form, "Receipt must be no larger than 5 MB.", "error");
      return;
    }
    send(form, form.action, new FormData(form), false, event.submitter || null);
  });

  document.querySelectorAll(".payment-review").forEach(form => form.addEventListener("submit", event => {
    event.preventDefault();
    const submitter = event.submitter || form.querySelector?.('button[type="submit"]:focus');
    const action = submitter?.value;
    if (action !== "approve" && action !== "reject") {
      showFeedback(form, "Select Approve payment or Reject payment to submit.", "error");
      return;
    }
    const confirmed = Boolean(form.elements.confirmed?.checked);
    const reason = (form.elements.reason?.value || "").trim();
    if (action === "approve" && !confirmed) {
      showFeedback(form, "Check the receiving account records before approving.", "error");
      form.elements.confirmed?.focus?.();
      return;
    }
    if (action === "reject" && (reason.length < 5 || reason.length > 500)) {
      showFeedback(form, "Enter a meaningful rejection reason of 5–500 characters before rejecting.", "error");
      form.elements.reason?.focus?.();
      return;
    }
    const review = {
      reason,
      confirmed,
      expected_revision: Number(form.dataset.revision),
    };
    send(form, `/api/admin/payments/${form.dataset.id}/${action}`, JSON.stringify(review), true, submitter);
  }));

  document.querySelectorAll(".payment-reconciliation-form").forEach(form => form.addEventListener("submit", event => {
    event.preventDefault();
    const fields = form.elements;
    const data = {state: fields.state.value, expected_version: Number(form.dataset.version),
      reason: fields.reason.value, student_explanation: fields.student_explanation.value,
      confirmation_notes: fields.confirmation_notes.value, evidence_reference: fields.evidence_reference.value,
      authority_name: fields.authority_name.value, authority_capacity: fields.authority_capacity.value};
    for (const name of ["independent_check_confirmed", "funds_received_confirmed", "authorized_refund_confirmed", "account_holder_refund_confirmed", "authorized_retention_confirmed"]) {
      data[name] = fields[name].checked;
    }
    send(form, `/api/admin/payments/${form.dataset.id}/reconcile`, JSON.stringify(data), true, event.submitter || null);
  }));

  document.querySelectorAll(".admin-booking-end").forEach(form => form.addEventListener("submit", event => {
    event.preventDefault();
    const submitter = event.submitter || form.querySelector?.('button[type="submit"]:focus');
    if (!submitter || (submitter.value !== "cancel" && submitter.value !== "reject")) return;
    const reason = (form.elements.reason?.value || "").trim();
    if (reason.length < 5 || reason.length > 500) {
      showFeedback(form, "Enter a booking ending reason of 5–500 characters before ending this booking.", "error");
      form.elements.reason?.focus?.();
      return;
    }
    send(form, `/api/admin/bookings/${form.dataset.bookingId}/${submitter.value}`, JSON.stringify({reason}), true, submitter);
  }));
})();
