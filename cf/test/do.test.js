// Drives the real AmoiiContainer class (index.js) against fakes: ack/queue/drain behaviour.
import test from "node:test";
import assert from "node:assert/strict";

const { AmoiiContainer } = await import("../src/index.js");

class FakeStorage {
  constructor() { this.m = new Map(); this.alarm = null; }
  async get(k) { return this.m.get(k); }
  async put(k, v) { if (typeof k === "object") for (const [a, b] of Object.entries(k)) this.m.set(a, b); else this.m.set(k, v); }
  async delete(k) { if (Array.isArray(k)) { k.forEach((x) => this.m.delete(x)); return k.length; } return this.m.delete(k); }
  async list({ prefix = "", limit } = {}) {
    const keys = [...this.m.keys()].filter((k) => k.startsWith(prefix)).sort();
    return new Map((limit ? keys.slice(0, limit) : keys).map((k) => [k, this.m.get(k)]));
  }
  async transaction(fn) { return fn(this); }
  async getAlarm() { return this.alarm; }
  async setAlarm(t) { this.alarm = t; }
  async deleteAlarm() { this.alarm = null; }
}

function make({ coldMs = 0, failUpdate = null } = {}) {
  const storage = new FakeStorage();
  const delivered = [];
  const state = { running: false, starts: 0, posts: 0, failN: 0 };
  const container = {
    get running() { return state.running; },
    start() { state.running = true; state.starts++; state.readyAt = Date.now() + coldMs; },
    monitor: () => new Promise(() => {}),
    images: { amoii: "img" },
    setInactivityTimeout: async () => {},
    getTcpPort: () => ({
      async fetch(url, init = {}) {
        const path = new URL(url).pathname;
        if (!state.running || Date.now() < state.readyAt) throw new Error("container not up");
        if (path === "/health") return new Response("{}");
        if (path === "/session") return Response.json({ ok: true });
        if (path === "/state") return Response.json({});
        if (path === "/update") {
          state.posts++;
          const u = JSON.parse(init.body);
          if (failUpdate && failUpdate(u, state)) return new Response("boom", { status: 500 });
          delivered.push(u.update_id);
          return Response.json({ ok: true });
        }
        return new Response("{}");
      },
    }),
  };
  const ctx = { storage, container, blockConcurrencyWhile: (f) => f() };
  const access = { helloojaja_id: null, allowed: [] };
  storage.m.set("access", access);
  const env = { INTERNAL_SECRET: "s", TELEGRAM_BOT_TOKEN: "t", TELEGRAM_API_ID: "1", TELEGRAM_API_HASH: "h" };
  const obj = new AmoiiContainer(ctx, env);
  return { obj, storage, state, delivered };
}

const owner = (id) => ({ update_id: id, message: { from: { id: 1139859641, username: "iambergs" }, chat: { id: 1139859641, type: "private" }, text: "hi" } });

test("enqueue returns without waiting for the container, even on a slow cold start", async () => {
  const t = make({ coldMs: 400 });
  const t0 = Date.now();
  const r = await t.obj.enqueue(owner(1));
  assert.equal(r.status, "queued");
  assert.ok(Date.now() - t0 < 200, "ack must not wait for the container");
  assert.equal(t.state.running, false, "enqueue itself does not start the container");
  assert.ok(t.storage.alarm !== null, "an alarm is set to drain");
  await t.obj.alarm(); // alarm drains: cold start then deliver
  assert.deepEqual(t.delivered, [1]);
  assert.equal(t.state.starts, 1);
  assert.equal([...(await t.storage.list({ prefix: "q:" })).keys()].length, 0);
});

test("retry from Telegram is a duplicate, never delivered twice", async () => {
  const t = make();
  await t.obj.enqueue(owner(5));
  await t.obj.enqueue(owner(5)); // duplicate while queued
  await t.obj.alarm();
  const again = await t.obj.enqueue(owner(5)); // duplicate after processed
  assert.equal(again.status, "duplicate");
  await t.obj.alarm();
  assert.deepEqual(t.delivered, [5]);
});

test("order is by update_id and nothing is lost when the container is not up yet", async () => {
  const t = make({ coldMs: 250 });
  for (const id of [12, 10, 11]) await t.obj.enqueue(owner(id));
  // first alarm drain waits for readiness inside ensureRunning (polls /health)
  await t.obj.alarm();
  assert.deepEqual(t.delivered, [10, 11, 12]);
});

test("transport failure keeps the update queued and an alarm retry delivers it", async () => {
  const t = make();
  await t.obj.enqueue(owner(20));
  let down = true;
  const realPort = t.obj.ctx.container.getTcpPort;
  t.obj.ctx.container.getTcpPort = () => ({
    fetch: (url, init) => (down && new URL(url).pathname === "/update" ? Promise.reject(new Error("reset")) : realPort().fetch(url, init)),
  });
  await t.obj.alarm();
  assert.deepEqual(t.delivered, []);
  assert.equal([...(await t.storage.list({ prefix: "q:" })).keys()].length, 1);
  assert.ok(t.storage.alarm !== null, "retry alarm set");
  down = false;
  await t.obj.alarm();
  assert.deepEqual(t.delivered, [20]);
});

test("a poison update is dropped after MAX_TRIES and does not block later ones", async () => {
  const t = make({ failUpdate: (u) => u.update_id === 30 });
  await t.obj.enqueue(owner(30));
  await t.obj.enqueue(owner(31));
  for (let i = 0; i < 8 && t.delivered.length < 1; i++) await t.obj.alarm();
  assert.deepEqual(t.delivered, [31]);
  assert.equal([...(await t.storage.list({ prefix: "q:" })).keys()].length, 0);
});

test("updates from users who are not allowed are ignored, not queued", async () => {
  const t = make();
  const r = await t.obj.enqueue({ update_id: 40, message: { from: { id: 99, username: "rando" }, chat: { id: 99, type: "private" }, text: "x" } });
  assert.equal(r.status, "ignored");
  assert.equal([...(await t.storage.list({ prefix: "q:" })).keys()].length, 0);
});

test("concurrent drains are single-flight (no double delivery)", async () => {
  const t = make({ coldMs: 100 });
  await t.obj.enqueue(owner(50));
  await t.obj.enqueue(owner(51));
  await Promise.all([t.obj.drain(), t.obj.drain(), t.obj.alarm()]);
  assert.deepEqual(t.delivered, [50, 51]);
  assert.equal(t.state.starts, 1);
});
