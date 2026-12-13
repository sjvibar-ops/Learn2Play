const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const fullSource = readFileSync(join(__dirname, "../Frontend/static/js/settings.js"), "utf8");
const marker = 'const panel = document.getElementById("discordAccountPanel");';
const startIdx = fullSource.lastIndexOf("(() => {", fullSource.indexOf(marker));
assert.ok(startIdx >= 0, "Could not locate Discord settings IIFE");
const discordCode = fullSource.slice(startIdx);

function makeElement(extra = {}) {
  const listeners = {};
  return {
    textContent: "",
    hidden: false,
    disabled: false,
    dataset: {},
    listeners,
    addEventListener(name, fn) { listeners[name] = fn; },
    querySelector() { return null; },
    ...extra,
  };
}

async function runDiscordPanel({ href, statusPayload }) {
  let nowMs = 1_700_000_000_000;
  let intervalFn = null;
  let clearedIntervals = 0;
  let replacedUrl = null;
  let requestSubmits = 0;

  const connectBtn = makeElement({ textContent: "Link Discord" });
  const disconnectBtn = makeElement({ textContent: "Unlink Discord" });
  const connectForm = makeElement({
    hidden: false,
    querySelector(sel) {
      if (sel === "button") return connectBtn;
      if (sel === '[name="csrf_token"]') return { value: "TEST-CSRF" };
      return null;
    },
    requestSubmit() { requestSubmits++; },
  });
  const disconnectForm = makeElement({
    hidden: true,
    action: "/api/me/discord/disconnect",
    querySelector(sel) {
      if (sel === "button") return disconnectBtn;
      if (sel === '[name="csrf_token"]') return { value: "TEST-CSRF" };
      return null;
    },
  });

  const elements = {
    discordAccountPanel: makeElement({
      dataset: {
        statusUrl: "/api/me/discord",
        guildStatusUrl: "/api/me/discord/guild-status",
      },
    }),
    discordAccountStatus: makeElement(),
    discordStatusBadge: makeElement(),
    discordAccountUsername: makeElement({ hidden: true }),
    discordCooldownNotice: makeElement({ hidden: true }),
    discordGuildStatus: makeElement(),
    discordConnectForm: connectForm,
    discordDisconnectForm: disconnectForm,
    discordGuildCheck: makeElement({ hidden: true }),
    discordRetryBtn: makeElement({ hidden: true }),
  };

  const sandbox = {
    URL,
    Date: { now: () => nowMs },
    location: { href },
    history: {
      replaceState(_s, _t, nextUrl) { replacedUrl = nextUrl; },
    },
    setInterval(fn) {
      intervalFn = fn;
      return 42;
    },
    clearInterval() {
      clearedIntervals++;
      intervalFn = null;
    },
    document: {
      getElementById: id => elements[id] || null,
    },
    fetch: async () => ({
      ok: true,
      json: async () => statusPayload,
    }),
  };

  runInNewContext(discordCode, sandbox);
  await new Promise(resolve => setImmediate(resolve));

  return {
    elements,
    connectBtn,
    connectForm,
    get replacedUrl() { return replacedUrl; },
    get requestSubmits() { return requestSubmits; },
    get clearedIntervals() { return clearedIntervals; },
    tick(advanceSeconds) {
      nowMs += advanceSeconds * 1000;
      if (intervalFn) intervalFn();
    },
  };
}

(async () => {
  // 1. HTTP 429 redirect shows dedicated rate-limit message (48 minutes), disables button, hides Retry
  const rateLimited = await runDiscordPanel({
    href: "https://learn2play.test/settings?discord_link=rate_limited&discord_retry_after=2880&discord_ref=a1b2c3d4#roles",
    statusPayload: { ok: true, linked: false, cooldown: { active: true, retry_after: 2880, retry_at: 1700002880, scope: "user" } },
  });
  assert.match(
    rateLimited.elements.discordAccountStatus.textContent,
    /Discord is temporarily limiting connection requests\. Please try again in 48 minutes\./
  );
  assert.ok(!rateLimited.elements.discordAccountStatus.textContent.includes("Check the configuration"));
  assert.equal(rateLimited.elements.discordStatusBadge.textContent, "Rate limited");
  assert.equal(rateLimited.elements.discordStatusBadge.dataset.state, "cooldown");
  assert.equal(rateLimited.connectBtn.disabled, true);
  assert.equal(rateLimited.connectBtn.dataset.cooldown, "true");
  assert.equal(rateLimited.elements.discordCooldownNotice.hidden, false);
  assert.equal(rateLimited.elements.discordRetryBtn.hidden, true);
  assert.equal(rateLimited.replacedUrl, "/settings#roles");

  // Attempting to submit during cooldown is blocked
  let prevented = false;
  rateLimited.connectForm.listeners.submit({ preventDefault() { prevented = true; } });
  assert.equal(prevented, true);

  // 2. Refresh persistence (no query params, server returns remaining cooldown) + expiration re-enables without auto-initiating
  const refreshed = await runDiscordPanel({
    href: "https://learn2play.test/settings#roles",
    statusPayload: { ok: true, linked: false, cooldown: { active: true, retry_after: 10, retry_at: 1700000010, scope: "user" } },
  });
  assert.equal(refreshed.connectBtn.disabled, true);
  assert.match(refreshed.elements.discordAccountStatus.textContent, /10 seconds/);
  refreshed.tick(5);
  assert.match(refreshed.elements.discordAccountStatus.textContent, /5 seconds/);
  assert.equal(refreshed.connectBtn.disabled, true);

  // Expire cooldown: button re-enables automatically, ZERO automatic authorization request
  refreshed.tick(6);
  assert.equal(refreshed.connectBtn.disabled, false);
  assert.equal(refreshed.connectBtn.textContent, "Link Discord");
  assert.equal(refreshed.elements.discordCooldownNotice.hidden, true);
  assert.equal(refreshed.elements.discordStatusBadge.dataset.state, "unlinked");
  assert.equal(refreshed.requestSubmits, 0);
  assert.ok(refreshed.clearedIntervals >= 1);

  // 3. Configuration error remains clearly distinct from rate limiting
  const configErr = await runDiscordPanel({
    href: "https://learn2play.test/settings?discord_link=unavailable&discord_ref=deadbeef#roles",
    statusPayload: { ok: true, linked: false },
  });
  assert.match(configErr.elements.discordAccountStatus.textContent, /Check the configuration/);
  assert.equal(configErr.elements.discordStatusBadge.dataset.state, "error");
  assert.equal(configErr.connectBtn.disabled, false);
  assert.equal(configErr.elements.discordRetryBtn.hidden, false);
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
