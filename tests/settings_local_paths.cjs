const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");

const source = readFileSync(join(__dirname, "../Frontend/static/js/settings.js"), "utf8");
const code = source.slice(source.indexOf("(function setupPathActivation"), source.indexOf("// ---------- 1. Tab"));
const email = "learner@example.test";
const prefKey = "l2_participation_" + encodeURIComponent(email);
const pref = JSON.stringify({locked: true, participation: {academic: {roles: ["learn"], enabled: false}}});

function fixture(preference, cache, failedKey) {
  const host = new Map([["settingsEmail", {textContent: email}]]);
  const values = new Map([[prefKey, preference], ["l2_user", cache]]);
  const writes = [];
  const messages = [];
  const node = key => {
    if (!host.has(key)) {
      host.set(key, {
        dataset: {activatePath: "academic"},
        classList: {add() {}, remove() {}, toggle() {}},
        addEventListener(_, fn) { this.click = fn; },
      });
    }
    return host.get(key);
  };
  const button = node('[data-activate-path="academic"]');
  runInNewContext(code, {
    document: {getElementById: node, querySelector: node,
      querySelectorAll: key => key === "[data-activate-path]" ? [button] : [], dispatchEvent() {}},
    localStorage: {
      getItem: key => values.get(key),
      setItem(key, value) {
        if (key === failedKey) throw new Error("Storage write failed");
        writes.push(key);
        values.set(key, value);
      },
    },
    CustomEvent: class {},
    showSettingsToast: (message, error) => messages.push({message, error}),
  });
  return {button, node, values, writes, messages};
}

for (const malformed of [null, "{bad", '{"locked":true,"participation":{"academic":42}}']) {
  const test = fixture(malformed);
  test.button.click();
  assert.match(test.node("academicPathActivationText").textContent, /not.*available|aren.t available/i);
  assert.deepEqual(test.writes, []);
}
const blocked = fixture(pref, null, prefKey);
blocked.button.click();
assert.equal(blocked.values.get(prefKey), pref);
assert.match(blocked.node("academicPathActivationText").textContent, /Not active/);
assert.equal(blocked.messages.at(-1).error, true);

for (const cache of [null, "{bad", '{"email":"different@example.test"}', JSON.stringify({email})]) {
  const test = fixture(pref, cache, "l2_user");
  test.button.click();
  assert.deepEqual(test.writes, [prefKey]);
  assert.equal(test.values.get("l2_user"), cache);
  assert.equal(JSON.parse(test.values.get(prefKey)).participation.academic.enabled, true);
  assert.match(test.node("academicPathActivationText").textContent, /^Active/);
  assert.equal(test.messages.at(-1).error, undefined);
}
const sameUser = fixture(pref, JSON.stringify({email}));
sameUser.button.click();
assert.deepEqual(sameUser.writes, [prefKey, "l2_user"]);
assert.equal(JSON.parse(sameUser.values.get("l2_user")).participation.academic.enabled, true);
