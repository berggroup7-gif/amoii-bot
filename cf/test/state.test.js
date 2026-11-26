import { test } from "node:test";
import assert from "node:assert/strict";
import { applyContainerState } from "../src/state.js";

test("applyContainerState saves access, batches, and encrypted user session", () => {
  const envelope = { v: 1, alg: "fernet", ct: "cipher-not-a-real-session", name: "Hairee", masked_phone: "+60***6789" };
  const { puts, deletes } = applyContainerState({
    access: { allowed: [] },
    batches: { "1": { status: "running" } },
    user_session: envelope,
  });
  assert.deepEqual(puts.access, { allowed: [] });
  assert.equal(puts.batches["1"].status, "running");
  assert.deepEqual(puts.user_session, envelope);
  assert.deepEqual(deletes, []);
  assert.ok(!JSON.stringify(puts).includes("1A"), "must not invent a session string");
});

test("applyContainerState clears user_session on logout (null)", () => {
  const { puts, deletes } = applyContainerState({
    access: { allowed: [1] },
    batches: {},
    user_session: null,
  });
  assert.ok(puts.access);
  assert.ok(!Object.prototype.hasOwnProperty.call(puts, "user_session"));
  assert.deepEqual(deletes, ["user_session"]);
});

test("applyContainerState ignores missing user_session key (no accidental wipe)", () => {
  const { puts, deletes } = applyContainerState({ access: { allowed: [] }, batches: {} });
  assert.ok(!Object.prototype.hasOwnProperty.call(puts, "user_session"));
  assert.deepEqual(deletes, []);
});
