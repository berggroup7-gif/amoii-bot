/** Merge container /state into Durable Object keys. user_session: object to save, null to clear. */
export function applyContainerState(s) {
  const puts = {};
  const deletes = [];
  if (!s || typeof s !== "object") return { puts, deletes };
  if (s.access) puts.access = s.access;
  if (s.batches) puts.batches = s.batches;
  if (Object.prototype.hasOwnProperty.call(s, "user_session")) {
    if (s.user_session) puts.user_session = s.user_session;
    else deletes.push("user_session");
  }
  return { puts, deletes };
}
