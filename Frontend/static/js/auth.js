"use strict";

// Learn2Play: login only. Registration lives on /register (register.js).
(() => {
  const $ = (id) => document.getElementById(id);

  const form = $("form");
  const email = $("email");
  const password = $("password");
  const submit = $("submit");
  const btnLabel = $("btnLabel");
  const note = $("note");
  const eyeBtn = $("eyeBtn");
  const googleSignIn = $("googleSignIn");
  const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

  // ---------- helpers ----------
  async function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;

    const response = await fetch("/api/csrf-token", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.csrf_token) {
      throw new Error("Unable to start a secure request. Please reload the page.");
    }
    return data.csrf_token;
  }

  async function apiPost(url, payload) {
    const csrfToken = await getCsrfToken();
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRFToken": csrfToken,
      },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.message || `Request failed (${response.status}). Please try again.`);
    }
    return data;
  }

  function showNote(message, type = "error") {
    note.textContent = message;
    note.style.color = type === "error" ? "var(--danger)" : "var(--green)";
  }

  const clearNote = () => (note.textContent = "");

  // ---------- password visibility ----------
  eyeBtn.addEventListener("click", () => {
    const show = password.type === "password";
    password.type = show ? "text" : "password";
    $("eyeOpen").classList.toggle("hidden-svg", show);
    $("eyeClosed").classList.toggle("hidden-svg", !show);
    eyeBtn.setAttribute("aria-label", show ? "Hide password" : "Show password");
    eyeBtn.setAttribute("aria-pressed", String(show));
  });

  // ---------- Google sign-in ----------
  if (googleSignIn) {
    googleSignIn.addEventListener("click", () => {
      googleSignIn.disabled = true;
      googleSignIn.setAttribute("aria-busy", "true");
      showNote("Connecting to Google...", "success");
      window.location.assign("/api/auth/google/start");
    });
  }

  // ---------- password login ----------
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    clearNote();

    if (!EMAIL_RE.test(email.value.trim())) {
      return showNote("Please enter a valid email address.");
    }

    if (!password.value) {
      return showNote("Please enter your password.");
    }

    submit.disabled = true;
    form.setAttribute("aria-busy", "true");
    submit.setAttribute("aria-busy", "true");
    btnLabel.textContent = "Logging in…";
    showNote("Logging in…", "success");

    try {
      const result = await apiPost("/api/auth/login", {
        email: email.value.trim(),
        password: password.value,
        remember: $("remember").checked,
      });

      if (result.user) {
        try {
          const accountEmail = String(result.user.email || email.value).trim().toLowerCase();
          const savedChoices = localStorage.getItem(`l2_participation_${encodeURIComponent(accountEmail)}`);
          let registrationChoices = null;
          try { registrationChoices = savedChoices ? JSON.parse(savedChoices) : null; } catch (e) { /* ignore damaged local preferences */ }
          const userForFrontend = registrationChoices?.locked
            ? { ...result.user, participation: registrationChoices.participation, participation_locked: true }
            : result.user;
          localStorage.setItem("l2_user", JSON.stringify(userForFrontend));
        } catch (e) {
          // The Flask session still works if localStorage is unavailable.
        }
      }

      showNote("Logged in successfully!", "success");
      window.location.assign("/dashboard");
    } catch (error) {
      showNote(error.message || "Something went wrong. Please try again.");
      submit.disabled = false;
      btnLabel.textContent = "Log in";
    } finally {
      form.removeAttribute("aria-busy");
      submit.removeAttribute("aria-busy");
    }
  });

  // ---------- forgot password ----------
  $("forgot").addEventListener("click", (event) => {
    event.preventDefault();
    showNote("Password reset isn't available yet.");
  });
})();
