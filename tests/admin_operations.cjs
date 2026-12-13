const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const read = file => readFileSync(join(__dirname, "..", file), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, status = 200) => ({ok: status < 400, status, json: async () => data});

async function reports() {
  const reportRows = new Map();
  function node() {
    const children = new Map();
    return {
      children: [], handlers: {}, dataset: {}, value: "", classList: {add() {}, toggle() {}},
      addEventListener(type, handler) { this.handlers[type] = handler; },
      setAttribute(name, value) { this[name] = value; },
      replaceChildren() { this.children = []; reportRows.clear(); },
      append(...items) { this.children.push(...items); },
      appendChild(item) { this.children.push(item); reportRows.set(item.id, item); },
      querySelector(selector) {
        if (!children.has(selector)) children.set(selector, node());
        return children.get(selector);
      },
      querySelectorAll() { return [this.querySelector(".note-submit")]; },
      focus() {},
    };
  }
  const nodes = Object.fromEntries(["reportList", "reportStatus", "retryReports", "toast"].map(id => [id, node()]));
  const tabs = ["open", "reviewed", "dismissed", "all"].map(status => Object.assign(node(), {dataset: {status}}));
  const calls = [];
  const doc = {
    getElementById(id) {
      if (nodes[id]) return nodes[id];
      if (id.startsWith("rpt-")) return reportRows.get(id);
      const card = reportRows.get("rpt-" + id.split("-").at(-1));
      return id.startsWith("nw-") ? card.querySelector(".admin-note-wrap")
        : card.querySelector(".admin-note-wrap").querySelector(id.startsWith("note-") ? ".note-input" : ".note-submit");
    },
    querySelectorAll: () => tabs,
    querySelector: () => ({content: "test-csrf"}),
    createElement: node,
  };
  const source = read("Frontend/templates/admin/reports.html").match(/<script>\s*([\s\S]*?)<\/script>/)[1];
  runInNewContext(source, {
    document: doc, setTimeout() {},
    fetch: (url, options) => new Promise(resolve => calls.push({url, options, resolve})),
  });
  const switchTo = index => tabs[index].handlers.click.call(tabs[index]);
  const row = (id, status) => ({id, status, reason: "Fixture report", appointment_id: 17});
  switchTo(1);
  calls[1].resolve(reply({ok: true, reports: [row(2, "reviewed")]}));
  await flush();
  calls[0].resolve(reply({ok: true, reports: [row(1, "open")]}));
  await flush();
  assert.deepEqual([...reportRows.keys()], ["rpt-2"]);
  assert.equal(tabs[1]["aria-pressed"], "true");

  switchTo(0);
  calls[2].resolve(reply({ok: false}, 503));
  await flush();
  assert.match(nodes.reportStatus.textContent, /could not be loaded/i);
  assert.equal(nodes.retryReports.hidden, false);
  assert.equal(nodes.reportList["aria-busy"], "false");
  nodes.retryReports.handlers.click();
  calls[3].resolve(reply({ok: true, reports: [row(1, "open"), row(1, "open")]}));
  await flush();
  assert.match(nodes.reportStatus.textContent, /could not be loaded/i);
  assert.equal(reportRows.size, 0);
  nodes.retryReports.handlers.click();
  calls[4].resolve(reply({ok: true, reports: [row(1, "open")]}));
  await flush();
  const card = reportRows.get("rpt-1");
  assert.equal(card.querySelector(".report-booking").textContent, "Booking #17");
  card.querySelector(".report-actions").children[0].handlers.click();
  const confirm = doc.getElementById("nsub-1");
  const action = confirm.onclick();
  await confirm.onclick();
  assert.equal(calls.length, 6);
  assert.equal(calls[5].options.headers["X-CSRFToken"], "test-csrf");
  switchTo(3);
  calls[6].resolve(reply({ok: true, reports: [row(1, "open"), row(2, "reviewed")]}));
  await flush();
  assert.equal(reportRows.get("rpt-1").querySelector(".report-actions").children[0].disabled, true);
  calls[5].resolve(reply({ok: false, message: "The saved decision was kept."}, 409));
  await flush();
  assert.match(nodes.toast.textContent, /saved decision was kept/);
  assert.match(calls[7].url, /status=all$/);
  calls[7].resolve(reply({ok: true, reports: [row(1, "dismissed"), row(2, "reviewed")]}));
  await action;
  assert.equal(reportRows.get("rpt-1").querySelector(".report-status-badge").textContent, "Dismissed");
  assert.equal(reportRows.size, 2);
}

async function attendance() {
  const reopen = {value: "reopen", disabled: true};
  const close = {value: "close_without_xp", disabled: false};
  const form = {dataset: {id: "3"}, elements: {reason: {value: "Fixture reason"}}, querySelectorAll: () => [reopen, close]};
  const feedback = {};
  let handler;
  let requests = 0;
  form.addEventListener = (_, fn) => { handler = fn; };
  runInNewContext(read("Frontend/static/js/attendance-admin.js"), {
    document: {
      getElementById: () => feedback, querySelectorAll: () => [form],
      querySelector: () => ({content: "fixture-csrf"}),
    },
    window: {location: {reload() { assert.fail("Failed resolution should stay visible"); }}},
    fetch: async () => { requests++; return reply({ok: false, message: "The dispute is no longer unresolved."}, 409); },
  });
  await handler({preventDefault() {}, submitter: reopen});
  assert.equal(requests, 0);
  const attempt = handler({preventDefault() {}, submitter: close});
  await handler({preventDefault() {}, submitter: close});
  await attempt;
  assert.equal(requests, 1);
  assert.match(feedback.textContent, /no longer unresolved/);
  assert.equal(reopen.disabled, true);
  assert.equal(close.disabled, false);
}

(async () => { await reports(); await attendance(); })().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
