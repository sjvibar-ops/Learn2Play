"use strict";

(function setupSessionManager() {
    const studentView = document.getElementById("studentSessionsView");
    const mentorView = document.getElementById("mentorSessionsView");
    const sessionList = document.getElementById("sessionList");
    const emptyBox = document.getElementById("sessionsEmpty");
    const tabs = document.querySelectorAll(".session-tab");

    // 1. Role-based view switching (Student vs Mentor/Coach workspace)
    function setRoleView(mode) {
        const isMentor = mode === "mentor" || mode === "coach";
        if (studentView) studentView.classList.toggle("hidden", isMentor);
        if (mentorView) mentorView.classList.toggle("hidden", !isMentor);
    }

    const initialMode = window.L2?.getMode?.() || "student";
    setRoleView(initialMode);

    fetch("/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(res => res.ok ? res.json() : null)
        .then(data => {
            if (!data?.user) return;
            const roles = data.user.roles || [];
            const mode = roles.includes(initialMode)
                ? initialMode
                : (roles.includes("mentor") ? "mentor" : (roles.includes("coach") ? "coach" : "student"));
            setRoleView(mode);
        })
        .catch(() => setRoleView(initialMode));

    // 2. Filter and search learner bookings.
    let activeFilter = "upcoming";
    const searchInput = document.getElementById("sessionSearch");
    const dayMs = 24 * 60 * 60 * 1000;
    const phtOffsetMs = 8 * 60 * 60 * 1000;
    const confirmedStatuses = ["accepted", "scheduled"];
    const activeStatuses = ["pending", ...confirmedStatuses];

    function sessionDateRanges(now) {
        // Shift the clock for Philippine calendar arithmetic, then return UTC boundaries.
        const pht = new Date(now + phtOffsetMs);
        const today = Date.UTC(pht.getUTCFullYear(), pht.getUTCMonth(), pht.getUTCDate()) - phtOffsetMs;
        const weekStart = today - ((pht.getUTCDay() + 6) % 7) * dayMs;
        return { today, tomorrow: today + dayMs, weekStart, weekEnd: weekStart + 7 * dayMs };
    }

    function studentAttendanceDue(booking, now) {
        return confirmedStatuses.includes(booking.status) && booking.payment_satisfied === true
            && !booking.student_confirmed && !booking.attendance_disputed && !booking.attendance_closed
            && Date.parse(booking.start_time) + (Number(booking.duration) || 60) * 60000 <= now;
    }

    function attendanceOutcome(booking) {
        if (booking.attendance_closed) return "Attendance closed by an administrator without XP.";
        if (booking.attendance_disputed) return "Attendance is under administrator review.";
        if (booking.status === "completed") {
            return booking.xp_awarded ? "Both participants confirmed attendance. Session completed."
                : "Session completed without an attendance XP award.";
        }
        if (booking.attendance_resolution === "reopen" && !booking.student_confirmed && !booking.provider_confirmed) {
            return "Attendance review reopened. Both participants must confirm again.";
        }
        return "";
    }

    const inRange = (start, from, until) => start >= from && start < until;

    function isUpcomingOrInProgress(status, start, duration, now) {
        if (confirmedStatuses.includes(status)) {
            return now < start + (Number(duration) || 60) * 60 * 1000;
        }
        return status === "pending" && start >= now;
    }

    tabs.forEach(tab => {
        tab.addEventListener("click", () => {
            tabs.forEach(item => {
                const selected = item === tab;
                item.classList.toggle("active", selected);
                item.setAttribute("aria-selected", String(selected));
            });
            filterSessions(tab.dataset.status);
        });
    });

    searchInput?.addEventListener("input", () => filterSessions(activeFilter));

    function filterSessions(status = activeFilter, now = Date.now()) {
        activeFilter = status;
        const cards = sessionList ? [...sessionList.querySelectorAll(".scheduled-session")] : [];
        const query = (searchInput?.value || "").trim().toLocaleLowerCase();
        const { today, tomorrow, weekStart, weekEnd } = sessionDateRanges(now);
        let visibleCount = 0;

        cards.forEach(card => {
            const state = card.dataset.bookingStatus;
            const start = Date.parse(card.dataset.startTime);
            const isPast = state === "completed" || state === "rejected"
                || (activeStatuses.includes(state) && now >= start + (Number(card.dataset.duration) || 60) * 60 * 1000);
            const isCancelled = state === "cancelled";
            const isActive = activeStatuses.includes(state);
            const matchesFilter = status === "upcoming"
                ? isUpcomingOrInProgress(state, start, card.dataset.duration, now) || card.dataset.attendanceDue === "true"
                : status === "today" ? isActive && inRange(start, today, tomorrow)
                : status === "this-week" ? isActive && inRange(start, weekStart, weekEnd)
                : status === "past" ? isPast
                : status === "cancelled" ? isCancelled : true;
            const matchesSearch = !query || card.textContent.toLocaleLowerCase().includes(query);
            const visible = matchesFilter && matchesSearch;
            card.hidden = !visible;
            if (visible) visibleCount++;
        });

        const noBookings = cards.length === 0;
        if (emptyBox) {
            emptyBox.hidden = visibleCount > 0;
            emptyBox.classList.toggle("sessions-filter-empty", !noBookings);
            const title = emptyBox.querySelector("h3");
            const message = emptyBox.querySelector("p");
            const browseLink = emptyBox.querySelector("a");
            if (title) title.textContent = noBookings ? "No sessions scheduled yet" : "No sessions match this view";
            if (message) message.textContent = noBookings
                ? "Your bookings will appear here. Browse educators to schedule your first lesson."
                : "Try another filter or search term to find a session.";
            if (browseLink) browseLink.hidden = !noBookings;
        }
    }

    // 3. Dropdown Menu & Logout
    const menu = document.getElementById("profileMenu");
    const avatar = document.getElementById("userAvatar");
    const dropdown = document.getElementById("profileDropdown");
    const logoutBtn = document.getElementById("logoutBtn");

    if (avatar && dropdown) {
        avatar.addEventListener("click", (e) => {
            e.stopPropagation();
            const isOpen = !dropdown.classList.contains("hidden");
            dropdown.classList.toggle("hidden", isOpen);
            avatar.setAttribute("aria-expanded", String(!isOpen));
        });

        document.addEventListener("click", (e) => {
            if (menu && !menu.contains(e.target)) {
                dropdown.classList.add("hidden");
                avatar.setAttribute("aria-expanded", "false");
            }
        });
        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && !dropdown.classList.contains("hidden")) {
                dropdown.classList.add("hidden");
                avatar.setAttribute("aria-expanded", "false");
                avatar.focus();
            }
        });
    }

    if (logoutBtn) {
        logoutBtn.addEventListener("click", async (e) => {
            e.preventDefault();
            try {
                const meta = document.querySelector('meta[name="csrf-token"]');
                let csrfToken = meta && meta.content ? meta.content : null;

                if (!csrfToken) {
                    const tokenResp = await fetch("/api/csrf-token", { credentials: "same-origin" });
                    const tokenData = await tokenResp.json();
                    csrfToken = tokenData.csrf_token || "";
                }

                const logoutResponse = await fetch("/api/auth/logout", {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {
                        "X-CSRFToken": csrfToken,
                        Accept: "application/json"
                    }
                });
                if (!logoutResponse.ok) {
                    const data = await logoutResponse.json().catch(() => ({}));
                    throw new Error(data.message || "Logout request was rejected.");
                }
                window.location.href = "/auth";
            } catch (err) {
                window.alert(err.message || "Logout could not be completed. Please try again.");
            }
        });
    }

    const escapeHtml = value => String(value || "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
    let bookingsGeneration = 0;
    const actionStatus = document.getElementById("sessionActionStatus");
    const loadError = document.getElementById("sessionLoadError");

    function showActionStatus(message) {
        if (actionStatus) actionStatus.textContent = message;
    }

    async function sessionResponse(response, fallback) {
        const data = await response.json().catch(() => null);
        if (!response.ok || data?.ok !== true) {
            throw new Error(typeof data?.message === "string" && data.message ? data.message : fallback);
        }
        return data;
    }
    let sessionRequestBusy = false;
    const philippineSchedule = new Intl.DateTimeFormat("en-PH", {
        dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Manila"
    });

    function videoJoinControl(booking) {
        if (!confirmedStatuses.includes(booking.status)) return "";
        if (booking.jaas_join?.available === true) {
            return `<button class="session-action join-session" data-id="${booking.id}">Join session</button>`;
        }
        const message = booking.jaas_join?.message || "Video meeting availability could not be confirmed.";
        return `<span class="attendance-confirmation-note">${escapeHtml(message)}</span>`;
    }

    function coordinationControls(booking, proposal, rejected, scheduleReady, now) {
        if (!["accepted", "scheduled"].includes(booking.status) || booking.attendance_disputed) return "";
        const id = Number(booking.id);
        const future = Date.parse(booking.start_time) > now;
        const discordButton = window.L2DiscordSessions && booking.payment_satisfied !== false
            ? `<button type="button" class="session-action booking-action" data-id="${id}" data-action="discord">Discord voice room</button>` : "";
        if (!scheduleReady) {
            return discordButton + (future ? `<p>Rescheduling is temporarily unavailable. Your current schedule has not changed.
                <button type="button" class="session-action retry-rescheduling">Retry</button></p>` : "");
        }
        if (proposal) {
            const own = proposal.requested_by === window.L2UserId;
            const option = (action, title) => `<button type="button" class="session-action booking-action"
                data-id="${id}" data-action="${action}" data-proposal="${Number(proposal.id)}">${title}</button>`;
            return `${discordButton}<div><p>Proposed for ${escapeHtml(philippineSchedule.format(new Date(proposal.proposed_start)))}
                Philippine time. The current schedule stays in place until acceptance.</p>
                ${own ? option("withdraw", "Withdraw proposal") : (future ? option("accept-time", "Accept new time") : "") + option("reject-time", "Keep current time")}</div>`;
        }
        if (!future) return discordButton;
        const rejection = rejected ? '<p class="reschedule-declined-note">Your proposed time was declined. The current schedule stays in place.</p>' : "";
        return `${discordButton}${rejection}<details class="reschedule-controls"><summary class="reschedule-summary">Propose a new time</summary>
            <form class="reschedule-form" data-id="${id}">
                <p>Use Philippine time. The other participant must accept the change.</p>
                <label>Date <input name="date" type="date" required></label>
                <label>Time <input name="time" type="time" step="3600" required></label>
                <button type="submit" class="session-action">Send proposal</button>
            </form></details>`;
    }

    function educatorPaymentSummary(booking) {
        const state = booking.educator_payment_state
            || (booking.payment_required === false ? "FREE" : (booking.payment_satisfied ? "VERIFIED" : "AWAITING_STUDENT"));
        const map = {
            AWAITING_STUDENT: {
                badge: "AWAITING STUDENT PAYMENT",
                tone: "amber",
                copy: "The student has not submitted payment proof yet.",
            },
            AWAITING_ADMIN: {
                badge: "AWAITING ADMIN VERIFICATION",
                tone: "info",
                copy: "Payment proof has been submitted and is awaiting administrator verification.",
            },
            VERIFIED: {
                badge: "PAYMENT VERIFIED",
                tone: "green",
                copy: "Required payment verified.",
            },
            REJECTED: {
                badge: "PAYMENT REJECTED",
                tone: "red",
                copy: "The student needs to resubmit payment proof.",
            },
            FREE: {
                badge: "FREE SESSION",
                tone: "neutral",
                copy: "No payment is required.",
            },
        };
        return map[state] || map.AWAITING_STUDENT;
    }

    async function loadBookings() {
        const generation = ++bookingsGeneration;
        const requestList = document.getElementById("mentorRequestList");
        const upcomingList = document.getElementById("mentorUpcomingList");
        if (upcomingList && !upcomingList.dataset?.loaded) {
            upcomingList.setAttribute?.("aria-busy", "true");
        }
        if (requestList && !requestList.dataset?.loaded) {
            requestList.setAttribute?.("aria-busy", "true");
        }
        try {
            const response = await fetch("/api/bookings", {credentials:"same-origin"});
            const data = await sessionResponse(response, "Could not load bookings.");
            if (!Array.isArray(data.bookings)) throw new Error("Invalid booking list.");
            const bookings = data.bookings;
            const schedule = await fetch("/api/bookings/reschedule-proposals", {credentials:"same-origin"})
                .then(r => sessionResponse(r, "Rescheduling is temporarily unavailable.")).catch(() => null);
            if (generation !== bookingsGeneration) return;
            if (loadError) loadError.hidden = true;
            const scheduleReady = !!schedule?.proposals && typeof schedule.proposals === "object"
                && !Array.isArray(schedule.proposals);
            const proposals = scheduleReady ? schedule.proposals : {};
            const rejected = scheduleReady ? schedule.rejected || {} : {};
            const now = Date.now();
            if (sessionList) {
                const mine = bookings.filter(b => b.student_id === window.L2UserId);
                const meaningful = mine.filter(b => ["pending", "accepted", "scheduled", "completed", "cancelled", "rejected"].includes(b.status));
                sessionList.innerHTML = meaningful.map(b => {
                    const statusClass = b.status === "accepted" ? "status-accepted" : b.status === "scheduled" ? "status-scheduled" : b.status === "pending" ? "status-pending" : b.status === "completed" ? "status-completed" : "status-cancelled";
                    const ended = Date.parse(b.start_time) + Number(b.duration || 60) * 60000 <= now;
                    const bookingEnded = ["cancelled", "rejected"].includes(b.status);
                    const joinBtn = videoJoinControl(b);
                    const cancelBtn = ["pending", "accepted", "scheduled"].includes(b.status) ? `<button class="session-action cancel-booking" data-id="${b.id}">Cancel booking</button>` : "";
                    const confirmBtn = b.payment_satisfied !== false && ended && ["accepted", "scheduled"].includes(b.status) && !b.student_confirmed && !b.attendance_disputed && !b.attendance_closed
                        ? `<button class="session-action booking-action" data-id="${b.id}" data-action="confirm-attendance">Confirm attendance</button>` : "";
                    const disputeBtn = ended && ["accepted", "scheduled"].includes(b.status) && !b.attendance_disputed && !b.attendance_closed
                        ? `<button class="session-action booking-action" data-id="${b.id}" data-action="dispute-attendance">Report disagreement</button>` : "";
                    const confirmNote = bookingEnded ? "Booking ended. Attendance confirmation and XP are unavailable." : b.attendance_closed ? "Attendance closed by an administrator without XP." : b.attendance_disputed ? "Attendance disputed. XP is on hold; please contact support."
                        : b.status === "completed"
                        ? (b.xp_awarded ? "Attendance confirmed by both. 50 XP awarded." : "Completed before two-sided confirmation; no XP was awarded.")
                        : (b.student_confirmed ? "You confirmed attendance; waiting for your educator." : b.provider_confirmed ? "Your educator confirmed; please confirm attendance." : ended ? "Confirm attendance after your session." : "Both you and your educator confirm after the session.");
                    const refundStatus = ["REFUND_PENDING", "REFUND_REVIEW", "PARTIALLY_REFUNDED", "REFUNDED"].includes(b.reconciliation_state);
                    const paymentNote = refundStatus && b.reconciliation_explanation ? b.reconciliation_explanation : bookingEnded
                        ? (b.reconciliation_state ? `Booking-end reconciliation: ${b.reconciliation_state}. No refund is implied by cancellation; see your payment history for the recorded outcome.` : "Booking ended. No further session access is available.")
                        : b.status === "pending" ? "Waiting for your educator’s response. Do not send payment yet."
                        : b.payment_status === "REJECTED" ? "Payment proof was rejected. Open payment details to see why and resubmit."
                        : b.payment_status === "SUBMITTED" ? "Payment proof is awaiting verification. Joining and attendance confirmation require verified payment."
                        : b.payment_satisfied === false ? "Payment is required. Open payment details to view instructions and submit proof."
                        : b.payment_status === "VERIFIED" ? "Payment verified." : "No payment required.";
                    const paymentLabel = b.status === "pending" || bookingEnded ? "Payment details"
                        : b.payment_status === "REJECTED" ? "Review and resubmit proof"
                        : b.payment_status === "PENDING" ? "View instructions and submit proof" : "Payment details";
                    const attendanceDue = studentAttendanceDue(b, now);
                    const price = b.price === null || b.price === undefined ? "" : `<strong class="session-price">₱${Number(b.price).toLocaleString("en-PH", {minimumFractionDigits: 2, maximumFractionDigits: 2})}<small> session rate</small></strong>`;
                    return `<article class="scheduled-session student-session-card" data-booking-status="${escapeHtml(b.status)}" data-start-time="${escapeHtml(b.start_time)}" data-duration="${escapeHtml(b.duration)}" data-attendance-due="${attendanceDue}">
                        <div class="student-session-top"><span class="session-status ${statusClass}">${escapeHtml(b.status)}</span><span class="session-datetime">${escapeHtml(b.formatted)}</span>${price}</div>
                        <div class="student-educator-row"><div class="student-educator-avatar" aria-hidden="true">${escapeHtml(String(b.mentor || "E").trim().slice(0, 1).toUpperCase())}</div><div class="student-educator-copy"><strong>${escapeHtml(b.mentor)}</strong><span>${escapeHtml(b.topic || "Learning session")}</span></div></div>
                        <div class="student-session-focus"><span>SESSION TOPIC</span><p>${escapeHtml(b.notes || b.topic || "No session notes were added.")}</p></div>
                        <p class="attendance-confirmation-note">${escapeHtml(attendanceOutcome(b) || confirmNote)}</p><p class="attendance-confirmation-note">${escapeHtml(paymentNote)}</p><div class="student-session-actions">${b.payment_url ? `<a class="session-action" href="${escapeHtml(b.payment_url)}">${paymentLabel}</a>` : ""}${joinBtn}${confirmBtn}${disputeBtn}${cancelBtn}</div>
                        ${coordinationControls(b, proposals[b.id], rejected[b.id], scheduleReady, now)}
                    </article>`;
                }).join("");
                filterSessions(document.querySelector(".session-tab.active")?.dataset.status || "upcoming", now);
                const { today, tomorrow, weekStart, weekEnd } = sessionDateRanges(now);
                const activeStarts = meaningful.filter(b => activeStatuses.includes(b.status)).map(b => Date.parse(b.start_time));
                const upcoming = meaningful.filter(b =>
                    isUpcomingOrInProgress(b.status, Date.parse(b.start_time), b.duration, now) || studentAttendanceDue(b, now)).length;
                const todayCount = activeStarts.filter(start => inRange(start, today, tomorrow)).length;
                const weekCount = activeStarts.filter(start => inRange(start, weekStart, weekEnd)).length;
                document.getElementById("upcomingCount")?.replaceChildren(String(upcoming));
                document.getElementById("thisWeekCount")?.replaceChildren(String(weekCount));
                document.getElementById("completedCount")?.replaceChildren(String(meaningful.filter(b => b.status === "completed").length));
                document.querySelector('[data-filter-count="upcoming"]')?.replaceChildren(String(upcoming));
                document.querySelector('[data-filter-count="today"]')?.replaceChildren(String(todayCount));
                document.querySelector('[data-filter-count="this-week"]')?.replaceChildren(String(weekCount));
            }
            const requests = bookings.filter(b => b.provider_id === window.L2UserId && b.status === "pending");
            const upcoming = bookings.filter(b => b.provider_id === window.L2UserId
                && confirmedStatuses.includes(b.status)
                && isUpcomingOrInProgress(b.status, Date.parse(b.start_time), b.duration, now));
            const awaitingProviderConfirmation = bookings.filter(b => b.provider_id === window.L2UserId
                && ["accepted", "scheduled"].includes(b.status)
                && Date.parse(b.start_time) + Number(b.duration || 60) * 60000 <= now);
            if (requestList) {
                requestList.removeAttribute?.("aria-busy");
                if (requestList.dataset) requestList.dataset.loaded = "true";
                requestList.innerHTML = requests.length ? requests.map(b => `<article class="mentor-request-card"><div class="mentor-request-details"><h3>${escapeHtml(b.student)} · ${escapeHtml(b.topic)}</h3><p>${escapeHtml(b.formatted)}</p><span>${escapeHtml(b.notes || "No note provided")}</span></div><div class="mentor-request-actions"><button class="session-action booking-action" data-id="${b.id}" data-action="accept">Accept</button><button class="session-action cancel-session-action booking-action" data-id="${b.id}" data-action="reject">Decline</button></div></article>`).join("") : '<p class="sessions-empty">No pending booking requests.</p>';
            }
            const providerSessions = [...new Map([...upcoming, ...awaitingProviderConfirmation].map(b => [b.id, b])).values()];
            if (upcomingList) {
                upcomingList.removeAttribute?.("aria-busy");
                if (upcomingList.dataset) upcomingList.dataset.loaded = "true";
                upcomingList.innerHTML = providerSessions.length ? providerSessions.map(b => {
                    const ended = Date.parse(b.start_time) + Number(b.duration || 60) * 60000 <= now;
                    const paymentInfo = educatorPaymentSummary(b);
                    const durationMins = Number(b.duration) || 60;
                    const bookingLabel = b.status ? b.status.charAt(0).toUpperCase() + b.status.slice(1) : "Scheduled";
                    const confirm = b.attendance_closed ? `<span class="attendance-confirmation-note">Attendance closed without XP.</span>` : b.attendance_disputed
                        ? `<span class="attendance-confirmation-note">Attendance disputed; XP on hold. Contact support.</span>`
                        : b.payment_satisfied === false ? ""
                        : ended && !b.provider_confirmed
                        ? `<button type="button" class="session-action booking-action" data-id="${b.id}" data-action="complete">Confirm session</button>`
                        : ended ? `<span class="attendance-confirmation-note">You confirmed - ${b.student_confirmed ? "both confirmed; 50 XP awarded" : "waiting for learner"}</span>`
                        : videoJoinControl(b);
                    const outcome = b.attendance_resolution === "reopen" ? attendanceOutcome(b) : "";
                    const dispute = ended && !b.attendance_disputed && !b.attendance_closed ? `<button type="button" class="session-action booking-action" data-id="${b.id}" data-action="dispute-attendance">Report disagreement</button>` : "";
                    const cancel = Date.parse(b.start_time) > now
                        ? `<button type="button" class="session-action cancel-booking" data-id="${Number(b.id)}">Cancel booking</button>` : "";
                    const actionItems = [confirm, dispute, cancel].filter(Boolean).join("");
                    const reschedule = coordinationControls(b, proposals[b.id], rejected[b.id], scheduleReady, now);
                    return `<article class="mentor-upcoming-item">
                        <div class="mentor-upcoming-header">
                            <div class="mentor-upcoming-title">
                                <strong>${escapeHtml(b.student)} · ${escapeHtml(b.topic)}</strong>
                                <span class="mentor-upcoming-schedule">${escapeHtml(b.formatted)} PHT · ${durationMins} minutes</span>
                            </div>
                            <div class="mentor-upcoming-badges">
                                <span class="mentor-booking-badge status-${escapeHtml(b.status)}">${escapeHtml(bookingLabel)}</span>
                                <span class="mentor-payment-badge tone-${paymentInfo.tone}">${paymentInfo.badge}</span>
                            </div>
                        </div>
                        <p class="mentor-payment-copy tone-${paymentInfo.tone}">${escapeHtml(paymentInfo.copy)}</p>
                        ${outcome ? `<p class="mentor-session-outcome">${escapeHtml(outcome)}</p>` : ""}
                        ${actionItems ? `<div class="mentor-upcoming-actions">${actionItems}</div>` : ""}
                        ${reschedule ? `<div class="mentor-upcoming-reschedule">${reschedule}</div>` : ""}
                    </article>`;
                }).join("") : '<div class="sessions-empty-box" style="padding: 24px 12px;"><div class="empty-icon">⏰</div><p>No confirmed sessions scheduled.</p></div>';
            }
            const outcomeList = document.getElementById("mentorOutcomeList");
            if (outcomeList) {
                const outcomes = bookings.filter(b => b.provider_id === window.L2UserId
                    && ["completed", "cancelled", "rejected"].includes(b.status)).slice(-10).reverse();
                outcomeList.innerHTML = outcomes.length ? outcomes.map(b => `<article class="mentor-upcoming-item">
                    <div><strong>${escapeHtml(b.student)} · ${escapeHtml(b.topic)}</strong><span>${escapeHtml(b.formatted)}</span></div>
                    <p>Booking status: ${escapeHtml(b.status)}.</p>
                    ${attendanceOutcome(b) ? `<p>${attendanceOutcome(b)}</p>` : ""}
                    ${b.ending_reason ? `<p>${escapeHtml(b.ending_reason)}</p>` : ""}</article>`).join("")
                    : '<p class="sessions-empty">No completed, cancelled, or declined bookings yet.</p>';
            }
            document.getElementById("mentorPendingCount")?.replaceChildren(String(requests.length));
            document.getElementById("mentorUpcomingCount")?.replaceChildren(String(upcoming.length));
            document.getElementById("mentorRequestCount")?.replaceChildren(`${requests.length} new`);
        } catch (error) {
            if (generation === bookingsGeneration && loadError) loadError.hidden = false;
        } finally {
            requestList?.removeAttribute?.("aria-busy");
            upcomingList?.removeAttribute?.("aria-busy");
        }
    }
    document.getElementById("retrySessions")?.addEventListener("click", loadBookings);
    document.addEventListener("click", async event => {
        const action = event.target.closest(".booking-action, .cancel-booking, .join-session, .retry-rescheduling");
        if (!action || sessionRequestBusy) return;
        const cancelBooking = action.classList.contains("cancel-booking");
        if (cancelBooking && !window.confirm("Cancel this booking? The session will end. Cancelling does not issue a refund.")) return;
        sessionRequestBusy = true;
        action.disabled = true;
        action.setAttribute("aria-busy", "true");
        try {
            if (action.classList.contains("retry-rescheduling")) {
                await loadBookings();
                return;
            }
            if (action.classList.contains("join-session")) {
                const data = await fetch(`/api/sessions/${action.dataset.id}/join`).then(r => r.json());
                if (!data.ok) throw new Error(data.message);
                window.location.assign(data.url); return;
            }
            const meta = document.querySelector('meta[name="csrf-token"]');
            const token = meta && meta.content ? meta.content : await fetch("/api/csrf-token").then(r => r.json()).then(d => d.csrf_token);
            const kind = cancelBooking ? "cancel" : action.dataset.action;
            let body;
            const headers = {"X-CSRFToken":token};
            if (kind === "discord") {
                const result = await fetch(`/api/sessions/${action.dataset.id}/discord-channel`, {method:"POST", headers}).then(r => r.json());
                if (!result.ok) throw new Error(result.message);
                const url = new URL(result.url);
                if (url.origin !== "https://discord.com" || !/^\/channels\/\d+\/\d+$/.test(url.pathname)) throw new Error("Invalid room link.");
                window.location.assign(url.href);
                return;
            }
            const decisions = {"accept-time":"accept", "reject-time":"reject", withdraw:"withdraw"};
            if (Object.hasOwn(decisions, kind)) {
                await sendReschedule(action.dataset.id, {action:decisions[kind], proposal_id:Number(action.dataset.proposal)}, token);
                showActionStatus(kind === "accept-time" ? "New appointment time confirmed."
                    : kind === "reject-time" ? "Proposal declined. The current appointment time was kept."
                    : "Proposal withdrawn. The current appointment time was kept.");
                await loadBookings();
                return;
            }
            if (kind === "dispute-attendance") {
                const reason = window.prompt("Explain the attendance disagreement (5–1,000 characters). Your reason will be recorded for admin review.");
                if (reason === null) return;
                if (reason.trim().length < 5 || reason.trim().length > 1000) throw new Error("Enter a reason of 5–1,000 characters.");
                headers["Content-Type"] = "application/json";
                body = JSON.stringify({note:reason.trim()});
            }
            const response = await fetch(`/api/bookings/${action.dataset.id}/${kind}`, {method:"POST", headers, body});
            const result = await sessionResponse(response, cancelBooking ? "Could not cancel the booking." : "Could not update booking.");
            if (cancelBooking) {
                if (result.status !== "cancelled") throw new Error("Cancellation could not be confirmed. Refresh the booking before trying again.");
                showActionStatus("Booking cancelled. No refund was issued by this action.");
            }
            if (kind === "complete" || kind === "confirm-attendance") {
                showActionStatus(result.status === "completed" ? "Session completed. Both participants have confirmed attendance."
                    : "Attendance confirmed. Waiting for the other participant.");
            } else if (kind === "dispute-attendance") {
                showActionStatus("Attendance disagreement recorded for administrator review.");
            } else if (kind === "accept" || kind === "reject") {
                showActionStatus(kind === "accept" ? "Booking accepted." : "Booking declined.");
            }
            await loadBookings();
        } catch (error) {
            if (cancelBooking || ["accept-time", "reject-time", "withdraw"].includes(action.dataset.action)) {
                showActionStatus(error instanceof TypeError ? "The request could not be confirmed. Refresh My Sessions before trying again." : error.message);
                await loadBookings();
            } else {
                window.alert(error.message || "The requested action could not be completed.");
            }
        }
        finally {
            sessionRequestBusy = false;
            action.disabled = false;
            action.removeAttribute("aria-busy");
        }
    });
    async function sendReschedule(id, payload, token) {
        const response = await fetch(`/api/bookings/${id}/reschedule`, {
            method:"POST", headers:{"X-CSRFToken":token, "Content-Type":"application/json"},
            body:JSON.stringify(payload)
        });
        await sessionResponse(response, "Could not update the appointment time. Check My Sessions before retrying.");
    }
    document.addEventListener("submit", async event => {
        const form = event.target.closest(".reschedule-form");
        if (!form) return;
        event.preventDefault();
        if (sessionRequestBusy) return;
        sessionRequestBusy = true;
        const submit = form.querySelector('button[type="submit"]');
        submit.disabled = true;
        try {
            const fields = new FormData(form);
            const token = document.querySelector('meta[name="csrf-token"]')?.content;
            await sendReschedule(form.dataset.id, {action:"propose", date:fields.get("date"), time:fields.get("time")}, token);
            showActionStatus("Proposal sent. The appointment stays at its current time until the other participant accepts.");
            await loadBookings();
        } catch (error) {
            showActionStatus(error instanceof TypeError ? "The proposal could not be confirmed. Refresh My Sessions before trying again." : error.message);
        } finally {
            submit.disabled = false;
            sessionRequestBusy = false;
        }
    });
    loadBookings();
    window.setInterval(() => {
        if (!sessionRequestBusy && !document.querySelector(".reschedule-controls[open]")) loadBookings();
    }, 10000);

    // Availability button
    document.querySelectorAll(".mentor-availability-btn").forEach(btn => {
        btn.addEventListener("click", () => { window.location.href = "/schedule#availabilityForm"; });
    });
})();
