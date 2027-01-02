import assert from "node:assert/strict";
import test from "node:test";
import { runnerImport } from "vite";

const { module: lib } = await runnerImport("./src/lib/companion.ts", { configFile: false });
const { COMPANION_KEY, initialCompanion, withSuccessfulSwitch, activitySummary, reminders } = lib;
const AUTO_CHECK_KEY = "wb-switch:comet:check-on-start";
const settle = () => new Promise(resolve => setImmediate(resolve));
const switched = { ok: true, account: "private-account", sessionCopy: { copied: [{ id: "private-session" }] }, sessionShare: { shared: 2 } };

test("local weeks cross the new year and annual totals restart on January 1", () => {
  const now = new Date(2026, 0, 1, 0, 1);
  let state = initialCompanion();
  for (const day of [28, 29, 31]) {
    state = withSuccessfulSwitch(state, switched, new Date(2025, 11, day, 23, 59));
  }
  state = withSuccessfulSwitch(state, switched, now);
  const week = activitySummary(state, now, "week");
  assert.deepEqual([week.days, week.switches, week.copied, week.shared], [3, 3, 3, 6]);
  assert.equal(activitySummary(state, now, "lastWeek").switches, 1);
  assert.equal(activitySummary(state, now, "year").switches, 1);
  assert.equal(JSON.stringify(state).includes("private-"), false);
});

test("invalid, future and old records cannot contribute to reports", () => {
  const now = new Date(2026, 2, 2, 9);
  assert.deepEqual(lib.parseCompanion("{", now), initialCompanion());
  const clean = lib.parseCompanion(JSON.stringify({
    enabled: false, scarf: -1, accessory: "invalid", days: {
      "2025-11-01": { switches: 1, shared: -1, copied: 1.5, note: "private" },
      "2026-03-03": { switches: 4 }, "2024-12-31": { switches: 3 },
      "2026-02-29": { switches: 1 }, "2026-03-02": { switches: -2 },
    },
  }), now);
  assert.deepEqual(clean, { ...initialCompanion(), enabled: false,
    days: { "2025-11-01": { switches: 1, shared: 0, copied: 0 } } });
  assert.equal(withSuccessfulSwitch(clean, switched, now), clean);
});

test("reminders prioritize spendable credits due today, counting each account once", () => {
  const now = new Date(2026, 11, 31, 23, 30);
  const due = (minute, remaining = 1) => ({ expireAt: new Date(2026, 11, 31, 23, minute).getTime(), remaining });
  const credits = { a: { ok: true, resources: [
    due(59, 2.5), due(41), due(60), due(30), due(40, 0), { ...due(54), expired: true },
    { expireAt: null, remaining: 50 }, { expireAt: new Date(2027, 0, 7).getTime(), remaining: 100 },
  ] } };
  const today = reminders([{ id: "a" }], credits, {}, now);
  assert.deepEqual([today.today, today.amount, today.accountCount], [true, 3.5, 1]);
  assert.deepEqual(today.items.map(row => row.amount), [1, 2.5]);
  const later = reminders([{ id: "a" }], credits, {}, new Date(2026, 11, 31, 23, 59));
  assert.deepEqual([later.today, later.amount], [false, 1]);
});

test("unavailable, encrypted or mismatched balances are never reported as expiring", () => {
  const now = new Date(2026, 5, 5, 12);
  const cached = { ok: true, resources: [{ expireAt: now.getTime() + 60_000, remaining: 20 }] };
  const accounts = [
    { id: "pending", sessionRevoked: true }, { id: "encrypted", credentialsEncrypted: true },
    { id: "failed", needsRelogin: true }, { id: "missing", apiRefreshRejected: true },
    { id: "mixed" }, { id: "malformed" }, { id: "unlimited" },
  ];
  const data = reminders(accounts, {
    pending: cached, encrypted: cached, failed: { ...cached, ok: false }, mixed: { ...cached, accountId: "other" },
    malformed: { ok: true, resources: [null] }, unlimited: { ...cached, unlimited: true },
  }, { pending: true }, now);
  assert.deepEqual([data.amount, data.pending, data.unknown], [0, 1, 5]);
  assert.deepEqual(data.warnings.map(a => a.id), ["pending", "failed", "missing"]);
});

function mockBrowser(t, initial = initialCompanion()) {
  const values = new Map([[COMPANION_KEY, JSON.stringify(initial)]]);
  const storage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  const browser = { localStorage: storage, navigator: {}, window: new EventTarget(), document: new EventTarget() };
  let internals;
  Object.defineProperty(browser.window, "__TAURI_INTERNALS__", { configurable: true,
    get: () => internals,
    set: value => {
      internals = { ...value, invoke: (command, args) => command === "companion_star_expires_at"
        ? Promise.resolve(value.expiresAt ?? null) : value.invoke(command, args) };
    },
  });
  browser.window.setInterval = () => 1;
  browser.window.clearInterval = () => {};
  for (const [name, value] of Object.entries(browser)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, value });
    t.after(() => {
      if (original) Object.defineProperty(globalThis, name, original);
      else delete globalThis[name];
    });
  }
  return { values, storage, saved: () => JSON.parse(values.get(COMPANION_KEY)) };
}

async function loadStore(demo = false) {
  const result = await runnerImport("./src/stores/companion.ts", {
    configFile: false, envFile: false,
    define: { "import.meta.env.VITE_DEMO_MODE": demo ? '"1"' : '"0"' },
  });
  return result.module;
}

async function verifiedStore() {
  const store = await loadStore();
  window.__TAURI_INTERNALS__ = { invoke: async () => "starred" };
  await store.checkCompanionStar();
  return store;
}

test("two tabs serialize recording, disable, and clear even without storage events", async t => {
  const now = new Date();
  const { saved } = mockBrowser(t, lib.demoCompanion(now));
  let queue = Promise.resolve();
  navigator.locks = { request(name, run) {
    assert.equal(name, COMPANION_KEY);
    return queue = queue.then(run);
  } };
  const a = await verifiedStore();
  const b = await verifiedStore();
  const before = activitySummary(saved(), now, "week").switches;
  const writes = [a.recordSwitch(switched), b.recordSwitch(switched), b.recordSwitch({ ok: false })];
  assert.equal(activitySummary(saved(), now, "week").switches, before);
  await Promise.all(writes);
  assert.equal(activitySummary(saved(), now, "week").switches, before + 2);
  await Promise.all([a.changeCompanion({ enabled: false }), b.clearActivity(), a.recordSwitch(switched)]);
  assert.deepEqual(saved(), { ...initialCompanion(), enabled: false });
  assert.equal(a.useCompanion.getState().celebration, 1);
});

test("a failed write never restores another tab's cleared counts", async t => {
  const now = new Date();
  const { storage, saved } = mockBrowser(t, lib.demoCompanion(now));
  const a = await verifiedStore();
  const b = await verifiedStore();
  const write = storage.setItem;
  storage.setItem = () => { throw new Error("storage full"); };
  await a.recordSwitch(switched);
  assert.equal(a.useCompanion.getState().temporary, true);
  storage.setItem = write;
  await b.clearActivity();
  await a.changeCompanion({ scarf: 1 });
  assert.deepEqual(saved(), { ...initialCompanion(), scarf: 1 });
});

test("lock denial falls back once and a rejection after execution never replays the write", async t => {
  const { saved } = mockBrowser(t);
  const store = await verifiedStore();
  navigator.locks = { request: async () => { throw new Error("denied"); } };
  await store.recordSwitch(switched);
  navigator.locks.request = async (_, write) => { write(); throw new Error("released"); };
  await store.recordSwitch(switched);
  assert.equal(activitySummary(saved(), new Date(), "week").switches, 2);
});

test("a delayed event cannot undo a local clear when storage temporarily rejects writes", async t => {
  const { storage, saved } = mockBrowser(t, lib.demoCompanion(new Date()));
  const a = await loadStore();
  const stop = a.watchCompanion();
  const write = storage.setItem;
  storage.setItem = () => { throw new Error("storage full"); };
  assert.equal(await a.clearActivity(), false);
  window.dispatchEvent(Object.assign(new Event("storage"), { key: COMPANION_KEY }));
  assert.deepEqual(a.useCompanion.getState().companion.days, {});
  assert.equal(a.useCompanion.getState().temporary, true);
  storage.setItem = write;
  await a.changeCompanion({ enabled: false });
  assert.deepEqual(saved(), { ...initialCompanion(), enabled: false });
  storage.setItem(COMPANION_KEY, JSON.stringify({ ...saved(), scarf: 2 }));
  window.dispatchEvent(Object.assign(new Event("storage"), { key: COMPANION_KEY }));
  assert.equal(a.useCompanion.getState().companion.scarf, 2);
  stop();
});

const petKey = "wb-switch:desktop-pet:v1";
async function desktopFixture(t) {
  let stop;
  t.after(async () => { stop?.(); await settle(); });
  const { values } = mockBrowser(t);
  values.set(petKey, JSON.stringify({ enabled: true, size: 224, pinned: false }));
  values.set(AUTO_CHECK_KEY, "1");
  const commands = [];
  const listeners = new Map();
  let timer, status = "starred", checks = 0, now = Date.now();
  t.mock.method(Date, "now", () => now);
  window.setInterval = callback => { timer = callback; return 1; };
  window.__TAURI_INTERNALS__ = {
    transformCallback: fn => fn,
    invoke: async (cmd, args) => {
      if (cmd === "plugin:event|listen") { listeners.set(args.event, args.handler); return 1; }
      if (cmd === "check_companion_star") { checks++; return status; }
      if (cmd === "sync_desktop_pet") commands.push(args.options);
    },
  };
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
  document.hidden = true;
  const store = await loadStore();
  return {
    store, values, commands, listeners, checks: () => checks,
    next: async result => { now += 15 * 24 * 60 * 60_000; status = result; timer(); await settle(); },
    start: async (result = "starred") => {
      status = result;
      stop = store.watchCompanion();
      await settle();
    },
  };
}

