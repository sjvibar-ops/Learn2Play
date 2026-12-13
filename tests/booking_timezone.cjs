const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

function loadDashboard(script, now, bookings, elementIds, tabs = [], options = {}) {
  const elements = new Map(elementIds.map(id => [id, { textContent: "" }]));
  for (const element of elements.values()) {
    element.addEventListener = (event, handler) => { element[event] = handler; };
    element.replaceChildren = text => { element.textContent = text; };
  }
  const document = {
    body: { dataset: {} },
    getElementById: id => elements.get(id) || null,
    querySelector: selector => selector === 'meta[name="csrf-token"]' ? {content: "test-csrf"} : null,
    querySelectorAll: selector => selector === ".session-tab" ? tabs : [],
    addEventListener(event, handler) { if (options.handlers) options.handlers[event] = handler; },
  };
  class FixedDate extends Date {
    static now() { return Date.parse(now); }
  }
  runInNewContext(readFileSync(join(__dirname, "../Frontend/static/js", script), "utf8"), {
    document,
    window: { L2UserId: 42, setInterval() {}, confirm: options.confirm, alert: options.alert },
    Date: FixedDate,
    fetch: options.fetch || (async url => ({
      ok: true,
      json: async () => ({
        "/api/bookings": { ok: true, bookings },
        "/api/me": { user: { roles: ["student"] } },
        "/api/availability": { ok: true, availability: [] },
        "/api/bookings/reschedule-proposals": {ok: true, proposals: {}},
      })[url],
    })),
    console,
  });
  return elements;
}

function booking(id, start_time, status = "accepted") {
  return { id, start_time, status, student_id: 42, provider_id: 42, topic: id, formatted: "PHT display" };
}

async function checkSessionFilters() {
  const fixtures = [
    booking("previous week", "2026-11-15T15:59:59Z"),
    booking("Monday midnight", "2026-11-15T16:00:00+00:00"),
    booking("before UTC midnight", "2026-11-15T23:59:59Z"),
    booking("after UTC midnight", "2026-11-16T00:00:00Z"),
    booking("last instant today", "2026-11-16T15:59:59Z"),
    booking("Tuesday midnight", "2026-11-16T16:00:00Z"),
    booking("last instant this week", "2026-11-22T15:59:59Z"),
    booking("next Monday midnight", "2026-11-22T16:00:00Z"),
    booking("cancelled today", "2026-11-16T01:00:00Z", "cancelled"),
  ];
  const cards = fixtures.map(b => ({
    dataset: { bookingStatus: b.status, startTime: b.start_time },
    textContent: b.topic,
  }));
  const tabs = ["upcoming", "today", "this-week"].map(status => ({
    dataset: { status },
    addEventListener(_, handler) { this.click = handler; },
    classList: { toggle() {} },
    setAttribute() {},
  }));
  const elements = loadDashboard("sessions.js", "2026-11-15T23:59:59Z", fixtures,
    ["sessionList", "upcomingCount", "thisWeekCount"], tabs);
  elements.get("sessionList").querySelectorAll = () => cards;
  await new Promise(resolve => setImmediate(resolve));

  const visible = () => cards.filter(card => !card.hidden).map(card => card.textContent);
  assert.deepEqual(visible(), [
    "before UTC midnight", "after UTC midnight", "last instant today", "Tuesday midnight",
    "last instant this week", "next Monday midnight",
  ]);
  assert.equal(elements.get("upcomingCount").textContent, "6");
  tabs[1].click();
  assert.deepEqual(visible(), [
    "Monday midnight", "before UTC midnight", "after UTC midnight", "last instant today",
  ]);
  tabs[2].click();
  assert.deepEqual(visible(), [
    "Monday midnight", "before UTC midnight", "after UTC midnight", "last instant today",
    "Tuesday midnight", "last instant this week",
  ]);
  assert.equal(elements.get("thisWeekCount").textContent, "6");
}

async function checkEducatorNextSession() {
  const ids = ["mentorHome", "mentorDashRequestList", "mentorDashNextSession", "mentorDashAvailability",
    "mentorDashPendingCount", "mentorDashUpcomingCount", "mentorDashCompletedCount"];
  const past = booking("Past session", "2026-11-15T15:59:58Z");
  const near = booking("Near session", "2026-11-15T16:00:00+00:00");
  const later = booking("Later session", "2026-11-16T00:00:00Z", "scheduled");
  const upcoming = loadDashboard("mentor-dashboard.js", "2026-11-15T15:59:59Z", [past, near, later], ids);
  const atStart = loadDashboard("mentor-dashboard.js", "2026-11-15T16:00:00Z", [near, later], ids);
  const afterStart = loadDashboard("mentor-dashboard.js", "2026-11-15T16:00:01Z", [near, later], ids);
  const pastOnly = loadDashboard("mentor-dashboard.js", "2026-11-15T15:59:59Z", [past], ids);
  await new Promise(resolve => setImmediate(resolve));

  const next = upcoming.get("mentorDashNextSession").innerHTML;
  assert.match(next, /Near session/);
  assert.match(next, /PHT display/);
  assert.doesNotMatch(next, /Past session|Later session/);
  assert.equal(upcoming.get("mentorDashUpcomingCount").textContent, 2);
  for (const page of [atStart, afterStart]) {
    const card = page.get("mentorDashNextSession").innerHTML;
    assert.match(card, /Later session/);
    assert.doesNotMatch(card, /Near session/);
  }
  assert.match(pastOnly.get("mentorDashNextSession").innerHTML, /No upcoming sessions/);
  assert.equal(pastOnly.get("mentorDashUpcomingCount").textContent, 0);
}

async function checkJoinVisibilityAroundStartAndEnd() {
  const session = {
    ...booking(91, "2026-11-15T16:00:00+00:00", "scheduled"),
    duration: 30,
    meeting_room: true,
  };
  const ids = ["sessionList", "upcomingCount", "mentorUpcomingList", "mentorUpcomingCount"];
  for (const [now, visible] of [
    ["2026-11-15T15:59:59Z", true],
    ["2026-11-15T16:00:01Z", true],
    ["2026-11-15T16:29:59Z", true],
    ["2026-11-15T16:30:00Z", false],
  ]) {
    const page = loadDashboard("sessions.js", now, [{...session, jaas_join: {available: visible, message: "The scheduled meeting has ended."}}], ids);
    const learnerList = page.get("sessionList");
    const cards = [];
    learnerList.querySelectorAll = () => cards;
    Object.defineProperty(learnerList, "innerHTML", {
      set(html) {
        for (const match of html.matchAll(/<article[^>]*data-booking-status="([^"]+)" data-start-time="([^"]+)" data-duration="([^"]*)" data-attendance-due="([^"]*)"[^>]*>([\s\S]*?)<\/article>/g)) {
          const [, bookingStatus, startTime, duration, attendanceDue, contents] = match;
          cards.push({ dataset: { bookingStatus, startTime, duration, attendanceDue }, contents });
        }
      },
    });
    await new Promise(resolve => setImmediate(resolve));

    assert.equal(cards.length, 1);
    assert.equal(cards[0].hidden, !visible, now);
    assert.equal(/join-session" data-id="91"/.test(cards[0].contents), visible, now);
    assert.equal(page.get("upcomingCount").textContent, visible ? "1" : "0", now);
    const educatorList = page.get("mentorUpcomingList").innerHTML;
    assert.equal(/join-session" data-id="91"/.test(educatorList), visible, now);
    assert.equal(page.get("mentorUpcomingCount").textContent, visible ? "1" : "0", now);
  }
}

async function checkEndedBookingMessages() {
  for (const status of ["cancelled", "rejected"]) {
    const ended = {...booking(92, "2026-11-15T16:00:00Z", status),
      payment_satisfied:false, payment_status:"SUBMITTED", reconciliation_state:"NEEDS_REVIEW",
      payment_url:"/payments/bookings/92", provider_confirmed:true, duration:60};
    const page = loadDashboard("sessions.js", "2026-11-16T16:00:00Z", [ended],
      ["sessionList", "mentorUpcomingList"]);
    page.get("sessionList").querySelectorAll = () => [];
    await new Promise(resolve => setImmediate(resolve));
    const html = page.get("sessionList").innerHTML;
    assert.match(html, /Booking ended\. Attendance confirmation and XP are unavailable/);
    assert.match(html, /Booking-end reconciliation: NEEDS_REVIEW/);
    assert.match(html, /No refund is implied/);
    assert.doesNotMatch(html, /please confirm attendance|join-session|cancel-booking|data-action="confirm-attendance"/);
    assert.doesNotMatch(page.get("mentorUpcomingList").innerHTML, /join-session|data-action="complete"/);
  }
}

async function checkProviderCancellationAndReschedulingFeedback() {
  const session = {...booking(94, "2026-11-16T16:00:00Z"), student_id: 23, duration: 60,
    jaas_join: {available: false, message: "Video opens 10 minutes before start."}};
  const handlers = {};
  const posts = [];
  let confirmed = false;
  let cancelled = false;
  let failCancel = true;
  let scheduleMode = "unavailable";
  const respond = (data, ok = true) => ({ok, json: async () => data});
  const page = loadDashboard("sessions.js", "2026-11-15T16:00:00Z", [],
    ["mentorUpcomingList", "sessionActionStatus"], [], {
      handlers, confirm: () => confirmed, alert: message => assert.fail(message),
      fetch: async (url, options) => {
        if (url === "/api/me") return respond({user: {roles: ["mentor"]}});
        if (url === "/api/bookings") return respond({ok: true, bookings: cancelled ? [] : [session]});
        if (url === "/api/bookings/reschedule-proposals") {
          if (scheduleMode === "unavailable") return respond({ok: false}, false);
          if (scheduleMode === "missing") return respond({ok: true});
          if (scheduleMode === "pending") return respond({ok: true, proposals: {
            94: {id: 5, requested_by: 23, proposed_start: "2026-11-17T16:00:00Z"},
          }});
          return respond({ok: true, proposals: {}, rejected: {94: {id: 5}}});
        }
        posts.push({url, options});
        if (url.endsWith("/reschedule")) {
          return respond({ok: false, message: "The appointment or proposed time is no longer available."}, false);
        }
        if (failCancel) return respond({ok: false, message: "You cannot cancel this booking."}, false);
        cancelled = true;
        return respond({ok: true, status: "cancelled"});
      },
    });
  await new Promise(resolve => setImmediate(resolve));
  const card = page.get("mentorUpcomingList");
  const status = page.get("sessionActionStatus");
  const click = async (className, dataset = {}) => handlers.click({target: {closest: () => ({
    dataset: {id: "94", ...dataset},
    classList: {contains: name => name === className},
    setAttribute() {}, removeAttribute() {},
  })}});
  assert.match(card.innerHTML, /Cancel booking/);
  assert.match(card.innerHTML, /Rescheduling is temporarily unavailable/);
  assert.match(card.innerHTML, /Video opens 10 minutes/);
  await click("cancel-booking");
  assert.equal(posts.length, 0);
  scheduleMode = "missing";
  await click("retry-rescheduling");
  assert.match(card.innerHTML, /Rescheduling is temporarily unavailable/);
  scheduleMode = "pending";
  await click("retry-rescheduling");
  assert.match(card.innerHTML, /Accept new time/);
  await click("booking-action", {action: "accept-time", proposal: "5"});
  assert.equal(posts[0].url, "/api/bookings/94/reschedule");
  assert.deepEqual(JSON.parse(posts[0].options.body), {action: "accept", proposal_id: 5});
  assert.match(status.textContent, /no longer available/);
  assert.match(card.innerHTML, /Accept new time/);
  scheduleMode = "rejected";
  await click("retry-rescheduling");
  assert.match(card.innerHTML, /Your proposed time was declined/);
  confirmed = true;
  await click("cancel-booking");
  assert.equal(posts[1].url, "/api/bookings/94/cancel");
  assert.equal(posts[1].options.method, "POST");
  assert.equal(posts[1].options.headers["X-CSRFToken"], "test-csrf");
  assert.match(status.textContent, /cannot cancel/);
  assert.match(card.innerHTML, /Cancel booking/);
  failCancel = false;
  await click("cancel-booking");
  assert.match(status.textContent, /Booking cancelled. No refund was issued/);
  assert.doesNotMatch(card.innerHTML, /Cancel booking/);
}

async function checkBookingRequestReturnsToSessions() {
  const elements = new Map();
  const create = () => ({
    value: "", dataset: {}, children: [], handlers: {}, classList: {toggle() {}},
    replaceChildren() { this.children = []; }, append(child) { this.children.push(child); },
    addEventListener(name, handler) { this.handlers[name] = handler; },
    querySelectorAll() { return this.children; },
  });
  const get = id => {
    if (!elements.has(id)) elements.set(id, create());
    return elements.get(id);
  };
  get("bookingPage").dataset.tutorId = "7";
  get("bookingTopic").value = "Algebra";
  let redirect;
  let request;
  runInNewContext(readFileSync(join(__dirname, "../Frontend/static/js/booking.js"), "utf8"), {
    document: {getElementById: get, createElement: create, querySelectorAll: () => [],
      querySelector: () => ({content: "fixture-csrf"})},
    window: {setTimeout: callback => callback(), location: {assign: url => { redirect = url; }}},
    fetch: async (url, options) => {
      if (url.startsWith("/api/tutors/7/availability?")) {
        return {ok: true, json: async () => ({ok: true, slots: ["10:00"]})};
      }
      request = {url, options};
      return {ok: true, json: async () => ({ok: true, payment_url: "/payments/bookings/8"})};
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  get("slotGrid").children[0].handlers.click();
  await get("submitBooking").handlers.click();
  assert.equal(request.url, "/api/bookings");
  assert.equal(JSON.parse(request.options.body).time, "10:00");
  assert.equal(redirect, "/sessions");
  assert.match(get("bookingFeedback").textContent, /response/);
}

async function checkBookingListFailureAndRetry() {
  let unavailable = true;
  const fixture = {...booking(99, "2026-11-16T16:00:00Z"), student_id: 23};
  const page = loadDashboard("sessions.js", "2026-11-15T18:00:00Z", [],
    ["mentorUpcomingList", "sessionLoadError", "retrySessions"], [], {
      fetch: async url => {
        if (url === "/api/bookings" && unavailable) throw new TypeError("Network unavailable");
        return {ok: true, json: async () => url === "/api/bookings"
          ? {ok: true, bookings: [fixture]} : {ok: true, proposals: {}}};
      },
    });
  const card = page.get("mentorUpcomingList");
  const error = page.get("sessionLoadError");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(error.hidden, false);
  assert.equal(card.innerHTML, undefined);
  unavailable = false;
  await page.get("retrySessions").click();
  assert.equal(error.hidden, true);
  assert.match(card.innerHTML, /Cancel booking/);
}

async function checkJourneyStatuses() {
  const scheduled = "2026-11-15T16:00:00Z";
  const bookingDue = {...booking(95, scheduled), duration: 60, payment_required: true, payment_satisfied: true,
    payment_status: "VERIFIED"};
  const completed = {...booking(96, scheduled, "completed"), xp_awarded: true};
  const reopened = {...booking(97, scheduled), duration: 60, attendance_resolution: "reopen",
    payment_required: true, payment_satisfied: false, payment_status: "SUBMITTED"};
  const pending = {...booking(98, "2026-11-16T16:00:00Z", "pending"), payment_required: true,
    payment_status: "PENDING", payment_satisfied: false, payment_url: "/payments/bookings/98"};
  const page = loadDashboard("sessions.js", "2026-11-15T18:00:00Z", [bookingDue, completed, reopened, pending],
    ["sessionList", "mentorUpcomingList", "mentorOutcomeList", "upcomingCount"]);
  const learner = page.get("sessionList");
  const cards = [];
  learner.querySelectorAll = () => cards;
  let markup;
  Object.defineProperty(learner, "innerHTML", {
    set(html) {
      markup = html;
      for (const m of html.matchAll(/data-booking-status="([^"]+)" data-start-time="([^"]+)" data-duration="([^"]*)" data-attendance-due="([^"]+)"/g)) {
        const [, bookingStatus, startTime, duration, attendanceDue] = m;
        cards.push({dataset: {bookingStatus, startTime, duration, attendanceDue}});
      }
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(cards.length, 4);
  assert.equal(cards[0].hidden, false);
  assert.equal(cards[2].hidden, true);
  assert.equal(page.get("upcomingCount").textContent, "2");
  assert.match(markup, /data-id="95" data-action="confirm-attendance"/);
  assert.match(markup, /Do not send payment yet/);
  assert.match(markup, /Payment proof is awaiting verification/);
  assert.match(page.get("mentorUpcomingList").innerHTML, /Required payment verified/);
  assert.match(page.get("mentorUpcomingList").innerHTML, /Attendance review reopened/);
  assert.match(page.get("mentorOutcomeList").innerHTML, /Booking status: completed/);
  assert.match(page.get("mentorOutcomeList").innerHTML, /Both participants confirmed attendance/);
}

(async () => {
  await checkBookingRequestReturnsToSessions();
  await checkJourneyStatuses();
  await checkBookingListFailureAndRetry();
  await checkEndedBookingMessages();
  await checkProviderCancellationAndReschedulingFeedback();
  await checkSessionFilters();
  await checkJoinVisibilityAroundStartAndEnd();
  await checkEducatorNextSession();
})().catch(error => { console.error(error); process.exitCode = 1; });
