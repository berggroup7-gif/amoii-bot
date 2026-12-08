import test from "node:test";
import assert from "node:assert/strict";
import { enqueue, peek, ack, pending, recordFailure, prune, isExpired, qkey, dkey, MAX_AGE_MS } from "../src/queue.js";

class FakeStorage {
  constructor() { this.m = new Map(); }
  async get(k) { return this.m.get(k); }
  async put(k, v) { this.m.set(k, v); }
  async delete(k) {
    if (Array.isArray(k)) { k.forEach((x) => this.m.delete(x)); return k.length; }
    return this.m.delete(k);
  }
  async list({ prefix = "", limit } = {}) {
    const keys = [...this.m.keys()].filter((k) => k.startsWith(prefix)).sort();
    return new Map((limit ? keys.slice(0, limit) : keys).map((k) => [k, this.m.get(k)]));
  }
  async transaction(fn) {
    const snap = new Map(this.m);
    try { return await fn(this); } catch (e) { this.m = snap; throw e; }
  }
}

test("enqueue stores once and dedupes", async () => {
  const s = new FakeStorage();
  assert.equal((await enqueue(s, { update_id: 5, message: {} })).status, "queued");
  assert.equal((await enqueue(s, { update_id: 5, message: {} })).status, "duplicate");
  assert.equal(await pending(s), true);
});

test("rejects updates without a valid update_id", async () => {
  const s = new FakeStorage();
  await assert.rejects(enqueue(s, { message: {} }));
  await assert.rejects(enqueue(s, { update_id: "x" }));
  await assert.rejects(enqueue(s, { update_id: -1 }));
});

test("drains in update_id order, including ids of different digit counts", async () => {
  const s = new FakeStorage();
  for (const id of [100, 9, 1000, 20]) await enqueue(s, { update_id: id });
  const order = [];
  for (;;) {
    const [e] = await peek(s, 1);
    if (!e) break;
    order.push(e[1].update.update_id);
    await ack(s, e[0]);
  }
  assert.deepEqual(order, [9, 20, 100, 1000]);
});

test("an acked update is not queued again by a Telegram retry", async () => {
  const s = new FakeStorage();
  await enqueue(s, { update_id: 7 });
  const [e] = await peek(s, 1);
  await ack(s, e[0]);
  assert.equal(await pending(s), false);
  assert.ok(s.m.has(dkey(7)));
  assert.equal((await enqueue(s, { update_id: 7 })).status, "duplicate");
  assert.equal(await pending(s), false);
});

test("recordFailure counts tries and keeps the update", async () => {
  const s = new FakeStorage();
  await enqueue(s, { update_id: 3 });
  const [k, rec] = (await peek(s, 1))[0];
  assert.equal(await recordFailure(s, k, rec), 1);
  const [, rec2] = (await peek(s, 1))[0];
  assert.equal(await recordFailure(s, k, rec2), 2);
  assert.equal(s.m.get(qkey(3)).update.update_id, 3);
});

test("prune forgets old processed ids only", async () => {
  const s = new FakeStorage();
  const now = 10_000_000_000;
  await s.put(dkey(1), { at: now - 7 * 3600 * 1000 });
  await s.put(dkey(2), { at: now - 1000 });
  assert.equal(await prune(s, now), 1);
  assert.ok(!s.m.has(dkey(1)) && s.m.has(dkey(2)));
});

test("isExpired", () => {
  assert.equal(isExpired({ at: 0 }, MAX_AGE_MS + 1), true);
  assert.equal(isExpired({ at: 1000 }, 2000), false);
});
