const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

function node() {
  return {
    children: [], handlers: {}, textContent: "", hidden: false, disabled: false,
    attributes: {}, classList: {toggle(name, active) { this[name] = active; }},
    addEventListener(type, handler) { this.handlers[type] = handler; },
    setAttribute(name, value) { this.attributes[name] = value; },
    replaceChildren(...children) { this.children = children; this.textContent = ""; },
    append(...children) { this.children.push(...children); },
    appendChild(child) { this.children.push(child); },
  };
}

async function main() {
  const template = readFileSync(join(__dirname, "..", "Frontend/templates/admin/dashboard.html"), "utf8");
  const match = template.match(/<script>\s*([\s\S]*?)<\/script>/);
  assert.ok(match, "admin dashboard production script is present");
  const ids = ["dashboardStatus", "retryDashboard", "activityList", "sTotal", "sMentors", "sStudents",
    "sCoaches", "sSessions", "sBookingPending", "sUpcoming", "sPending", "sReports",
    "pendingBadge", "reportsBadge", "pendingCard", "reportsCard"];
  const elements = Object.fromEntries(ids.map(id => [id, node()]));
  elements.retryDashboard.hidden = true;
  const calls = [];
  const document = {
    getElementById(id) { assert.ok(elements[id], `unexpected element ${id}`); return elements[id]; },
    createElement() { return node(); },
  };
  runInNewContext(match[1], {
    document,
    fetch: (url, options) => new Promise((resolve, reject) => calls.push({url, options, resolve, reject})),
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/admin/stats");
  assert.equal(calls[0].options.credentials, "same-origin");
  calls[0].reject(new Error("network unavailable"));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(elements.dashboardStatus.textContent, /could not be loaded/i);
  assert.equal(elements.retryDashboard.hidden, false);
  assert.match(elements.activityList.textContent, /could not be loaded/i);
  assert.equal(elements.activityList.attributes["aria-busy"], "false");

  const retry = elements.retryDashboard.handlers.click();
  assert.equal(calls.length, 2);
  calls[1].resolve({ok: false, json: async () => ({ok: false})});
  await retry;
  assert.match(elements.dashboardStatus.textContent, /could not be loaded/i);
  assert.equal(elements.retryDashboard.hidden, false);

  const nextRetry = elements.retryDashboard.handlers.click();
  const payload = {
    ok: true, total_users: 4, total_mentors: 1, total_students: 2, total_coaches: 1,
    total_sessions: 3, pending_bookings: 1, upcoming_sessions: 1,
    pending_verifications: 2, open_reports: 1,
    recent_activity: [{student: "Learner", topic: "Math", mentor: "Teacher", status: "accepted", created_at: "today"}],
  };
  calls[2].resolve({ok: true, json: async () => payload});
  await nextRetry;
  assert.equal(elements.sTotal.textContent, 4);
  assert.equal(elements.sPending.textContent, 2);
  assert.equal(elements.pendingBadge.textContent, "2 pending");
  assert.equal(elements.activityList.children.length, 1);
  assert.match(elements.activityList.children[0].children[0].textContent, /Learner requested Math with Teacher/);
  assert.match(elements.dashboardStatus.textContent, /up to date/i);
  assert.equal(elements.retryDashboard.hidden, true);
  assert.equal(elements.activityList.attributes["aria-busy"], "false");
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
