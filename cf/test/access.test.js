import { test } from "node:test";
import assert from "node:assert/strict";
import { isAllowed } from "../src/access.js";
const u = (from) => ({ update_id: 1, message: { message_id: 1, chat: { id: 1 }, from } });
test("owners pass", () => {
  assert.ok(isAllowed(u({ id: 1139859641 }), null));
  assert.ok(isAllowed(u({ id: 5, username: "HelloOjaja" }), null));
});
test("strangers and bots blocked", () => {
  assert.ok(!isAllowed(u({ id: 42 }), { allowed: [] }));
  assert.ok(!isAllowed(u({ id: 1139859641, is_bot: true }), null));
  assert.ok(!isAllowed({ update_id: 1, channel_post: { chat: { id: 1 } } }, null));
});
test("allow-list by id, username, helloojaja_id", () => {
  const a = { helloojaja_id: 777, allowed: [{ id: 9 }, { username: "kawan" }] };
  assert.ok(isAllowed(u({ id: 777 }), a));
  assert.ok(isAllowed(u({ id: 9 }), a));
  assert.ok(isAllowed(u({ id: 10, username: "Kawan" }), a));
  assert.ok(isAllowed({ callback_query: { id: "x", from: { id: 9 } } }, a));
});
