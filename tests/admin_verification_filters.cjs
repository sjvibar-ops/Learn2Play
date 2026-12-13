const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");

const html = readFileSync(join(__dirname, "../Frontend/templates/admin/verification.html"), "utf8");
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
const tick = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, status = 200) => ({status, ok: status < 400, json: async () => data});

function fixture() {
  function element() {
    const selectors = new Map();
    return {
      children: [], events: {}, classList: {add() {}, remove() {}, toggle() {}},
      addEventListener(event, callback) { this.events[event] = callback; },
      setAttribute(name, value) { this[name] = value; },
      appendChild(child) { this.children.push(child); },
      append(...children) { this.children.push(...children); },
      replaceChildren() { this.children.length = 0; },
      querySelector(selector) {
        if (!selectors.has(selector)) selectors.set(selector, element());
        return selectors.get(selector);
      },
      querySelectorAll() {
        const actions = this.querySelector(".app-actions").children;
        return actions.flatMap(child => child.children.length ? child.children : [child]);
      },
    };
  }
  const ids = Object.fromEntries(["appList", "applicationStatus", "retryApplications", "toast"].map(id => [id, element()]));
  const filters = ["pending", "approved", "rejected", "revision_required"].map(status =>
    Object.assign(element(), {dataset: {status}}));
  const requests = [];
  const document = {
    getElementById: id => ids[id] || ids.appList.children.find(card => card.id === id),
    querySelectorAll: () => filters,
    createElement: element,
  };
  runInNewContext(script, {
    document, clearTimeout() {}, setTimeout() {},
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})),
  });
  return {ids, filters, requests};
}

const row = (id, status, submitted_at = "2026-12-01T00:00:00") => ({id, status, submitted_at});

async function queueStates() {
  const {ids, filters, requests} = fixture();
  assert.match(ids.applicationStatus.textContent, /Loading/);
  assert.equal(ids.appList["aria-busy"], "true");
  filters[1].events.click();
  filters[2].events.click();
  requests[2].resolve(reply({ok: true, applications: [row(8, "rejected")]}));
  requests[0].resolve(reply({ok: true, applications: [row(3, "pending")]}));
  requests[1].reject(new Error("old failure"));
  await tick();
  assert.equal(ids.appList.children[0].id, "app-8");
  assert.equal(filters[2]["aria-pressed"], "true");
  assert.equal(ids.retryApplications.hidden, true);
  filters[0].events.click();
  requests[3].resolve(reply({ok: true, applications: [row(3, "approved")]}));
  await tick();
  assert.match(ids.applicationStatus.textContent, /could not be loaded/i);
  assert.equal(ids.retryApplications.hidden, false);
  assert.equal(ids.appList["aria-busy"], "false");
  ids.retryApplications.events.click();
  requests[4].resolve(reply({ok: true, applications: []}));
  await tick();
  assert.match(ids.applicationStatus.textContent, /No applications/);
}

async function review(action, responseCode) {
  const {ids, filters, requests} = fixture();
  const serve = async (request, items) => {
    requests[request].resolve(reply({ok: true, applications: items}));
    await tick();
  };
  await serve(0, [row(3, "pending")]);
  const controls = () => ids.appList.children[0].querySelector(".app-actions").children;
  const trigger = () => {
    const [approve, , , rejectWrap, revisionWrap] = controls();
    if (action === "approve") return approve.events.click();
    if (action === "reject") {
      rejectWrap.children[0].value = "Reviewed reason";
      return rejectWrap.children[1].events.click();
    }
    revisionWrap.children[0].value = "Please update the application.";
    return revisionWrap.children[2].events.click();
  };
  const first = trigger();
  trigger();
  assert.equal(requests.length, 2);
  requests[1].resolve(reply({ok: false}, 503));
  await first;
  assert.match(ids.toast.textContent, /security token/);
  assert.equal(controls()[0].disabled, false);
  const second = trigger();
  requests[2].resolve(reply({csrf_token: "fixture-csrf"}));
  await tick();
  assert.match(requests[3].url, new RegExp("/3/" + action + "$"));
  assert.equal(requests[3].options.headers["X-CSRFToken"], "fixture-csrf");
  filters[1].events.click();
  await serve(4, []);
  filters[0].events.click();
  await serve(5, [row(3, "pending")]);
  assert.equal(controls()[0].disabled, true);
  trigger();
  assert.equal(requests.length, 6);
  requests[3].resolve(reply({ok: responseCode === 200, message: "Already reviewed."}, responseCode));
  await tick();
  assert.match(requests[6].url, /status=pending$/);
  await serve(6, action === "approve" ? [] : [row(3, "pending", "2026-12-02T00:00:00")]);
  await second;
  if (responseCode === 409) assert.match(ids.toast.textContent, /Already reviewed/);
  if (action === "request-revision") assert.match(ids.toast.textContent, /Revision requested/);
  assert.equal(ids.appList.children.length, action === "approve" ? 0 : 1);
}

(async () => {
  await queueStates();
  await review("approve", 200);
  await review("reject", 409);
  await review("request-revision", 200);
})().catch(error => { console.error(error); process.exitCode = 1; });
