const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const paymentsSource = readFileSync(join(__dirname, "../Frontend/static/js/payments.js"), "utf8");
const sessionsSource = readFileSync(join(__dirname, "../Frontend/static/js/sessions.js"), "utf8");

function makeForm(dataset, elements) {
  const inline = { textContent: "", hidden: true, dataset: {}, removeAttribute(name) { delete this[name]; } };
  const approveBtn = { value: "approve", disabled: true, textContent: "Approve payment" };
  const rejectBtn = { value: "reject", disabled: false, textContent: "Reject payment" };
  const listeners = {};
  return {
    dataset,
    elements,
    inline,
    approveBtn,
    rejectBtn,
    listeners,
    setAttribute() {},
    removeAttribute() {},
    addEventListener(name, cb) { listeners[name] = cb; },
    querySelector: sel => sel === ".payment-card-feedback" ? inline : null,
    querySelectorAll: () => [approveBtn, rejectBtn],
  };
}

async function testPaymentsValidationAndNonJson() {
  const review = makeForm(
    { id: "9", revision: "1" },
    { reason: { value: "bad", focus() {} }, confirmed: { checked: false } }
  );
  const feedback = { textContent: "", dataset: {}, removeAttribute() {} };
  const requests = [];
  let reloads = 0;
  let mode = "ok";

  runInNewContext(paymentsSource, {
    document: {
      getElementById: id => id === "paymentFeedback" ? feedback : null,
      querySelector: sel => sel === 'meta[name="csrf-token"]' ? { content: "CSRF-TEST" } : null,
      querySelectorAll: sel => sel === ".payment-review" ? [review] : [],
    },
    window: { location: { reload() { reloads++; } } },
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (mode === "html") {
        return { ok: false, status: 502, text: async () => "<html>Bad Gateway</html>" };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, message: "Payment rejected." }) };
    },
  });

  // 1. Short reason (< 5 chars) stops client-side without calling fetch
  review.listeners.submit({ preventDefault() {}, submitter: review.rejectBtn });
  assert.equal(requests.length, 0);
  assert.equal(review.inline.hidden, false);
  assert.equal(review.inline.dataset.tone, "error");
  assert.match(review.inline.textContent, /5–500 characters/);

  // 2. HTML 502 response restores button states cleanly without SyntaxError
  mode = "html";
  review.elements.reason.value = "Duplicate reference";
  review.listeners.submit({ preventDefault() {}, submitter: review.rejectBtn });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 1);
  assert.equal(review.approveBtn.disabled, true);
  assert.equal(review.rejectBtn.disabled, false);
  assert.equal(review.rejectBtn.textContent, "Reject payment");
  assert.match(review.inline.textContent, /Unexpected server response \(HTTP 502\)/);
  assert.equal(reloads, 0);

  // 3. Valid rejection succeeds independently of confirmed checkbox & triggers reload
  mode = "ok";
  review.listeners.submit({ preventDefault() {}, submitter: review.rejectBtn });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, "/api/admin/payments/9/reject");
  assert.deepEqual(JSON.parse(requests[1].options.body), {
    reason: "Duplicate reference",
    confirmed: false,
    expected_revision: 1,
  });
  assert.equal(reloads, 1);
}

async function testEducatorSessionPaymentStates() {
  const start = "2026-11-16T16:00:00Z";
  const bookings = [
    { id: 1, student_id: 10, provider_id: 42, student: "Ana", topic: "Math", status: "accepted", start_time: start, formatted: "Nov 17, 2026 at 12:00 AM", duration: 60, payment_required: true, payment_satisfied: false, educator_payment_state: "AWAITING_STUDENT" },
    { id: 2, student_id: 11, provider_id: 42, student: "Ben", topic: "Science", status: "accepted", start_time: start, formatted: "Nov 17, 2026 at 12:00 AM", duration: 60, payment_required: true, payment_satisfied: false, educator_payment_state: "AWAITING_ADMIN" },
    { id: 3, student_id: 12, provider_id: 42, student: "Cal", topic: "Valorant", status: "accepted", start_time: start, formatted: "Nov 17, 2026 at 12:00 AM", duration: 60, payment_required: true, payment_satisfied: false, educator_payment_state: "REJECTED" },
    { id: 4, student_id: 13, provider_id: 42, student: "Dan", topic: "Physics", status: "scheduled", start_time: start, formatted: "Nov 17, 2026 at 12:00 AM", duration: 90, payment_required: true, payment_satisfied: true, educator_payment_state: "VERIFIED" },
    { id: 5, student_id: 14, provider_id: 42, student: "Eli", topic: "Intro", status: "accepted", start_time: start, formatted: "Nov 17, 2026 at 12:00 AM", duration: 30, payment_required: false, payment_satisfied: true, educator_payment_state: "FREE" },
  ];
  const upcomingList = { innerHTML: "", dataset: {}, setAttribute() {}, removeAttribute() {} };
  class FixedDate extends Date {
    static now() { return Date.parse("2026-11-15T12:00:00Z"); }
  }
  runInNewContext(sessionsSource, {
    document: {
      getElementById: id => id === "mentorUpcomingList" ? upcomingList : null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    window: { L2UserId: 42, setInterval() {} },
    Date: FixedDate,
    console,
    fetch: async url => ({
      ok: true,
      json: async () => url === "/api/bookings"
        ? { ok: true, bookings }
        : url === "/api/me"
        ? { user: { roles: ["mentor"] } }
        : { ok: true, proposals: {} },
    }),
  });
  await new Promise(resolve => setImmediate(resolve));

  const html = upcomingList.innerHTML;
  for (const expected of [
    "AWAITING STUDENT PAYMENT",
    "The student has not submitted payment proof yet.",
    "AWAITING ADMIN VERIFICATION",
    "Payment proof has been submitted and is awaiting administrator verification.",
    "PAYMENT REJECTED",
    "The student needs to resubmit payment proof.",
    "PAYMENT VERIFIED",
    "Required payment verified.",
    "FREE SESSION",
    "No payment is required.",
    "90 minutes",
    'class="reschedule-summary">Propose a new time</summary>',
  ]) {
    assert.ok(html.includes(expected), `Expected educator UI to include: ${expected}`);
  }
  assert.ok(!html.includes("Payment pending verification; confirmation and XP are blocked."));
  assert.ok(!html.includes("Required payment is awaiting student submission or verification."));
}

(async () => {
  await testPaymentsValidationAndNonJson();
  await testEducatorSessionPaymentStates();
  console.log("Admin payment rejection and educator session UI checks passed.");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
