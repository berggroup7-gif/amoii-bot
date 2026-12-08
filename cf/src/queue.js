// Durable update queue kept in Durable Object storage.
// Telegram is acked as soon as an update is stored here; the Durable Object then drains the queue
// into the container (which may take minutes to cold-start). Keys sort by update_id, so draining is
// in order. Processed ids are remembered for a while so a Telegram retry is never processed twice.
export const QPREFIX = "q:";
export const DPREFIX = "d:";
export const DONE_KEEP_MS = 6 * 60 * 60 * 1000; // remember processed ids for 6 h
export const DONE_KEEP_MAX = 2000;
export const MAX_AGE_MS = 24 * 60 * 60 * 1000;  // Telegram itself drops undelivered updates after ~24 h
export const MAX_TRIES = 6;                      // container answered non-2xx this many times: drop (poison)

const pad = (id) => String(id).padStart(16, "0");
export const qkey = (id) => QPREFIX + pad(id);
export const dkey = (id) => DPREFIX + pad(id);

export function updateId(update) {
  const id = update && update.update_id;
  return Number.isSafeInteger(id) && id >= 0 ? id : null;
}

/** Store an update. Returns {status: "queued" | "duplicate"}; throws if the update has no valid update_id. */
export async function enqueue(storage, update, now = Date.now()) {
  const id = updateId(update);
  if (id === null) throw new Error("bad update_id");
  if ((await storage.get(dkey(id))) !== undefined || (await storage.get(qkey(id))) !== undefined) {
    return { status: "duplicate", id };
  }
  await storage.put(qkey(id), { update, at: now, tries: 0 });
  return { status: "queued", id };
}

/** Oldest queued entries as [key, record] pairs. */
export async function peek(storage, limit = 1) {
  const m = await storage.list({ prefix: QPREFIX, limit });
  return [...m.entries()];
}

export async function pending(storage) {
  return (await peek(storage, 1)).length > 0;
}

/** Mark processed (or dropped): remember the id and remove it from the queue in one transaction. */
export async function ack(storage, key, now = Date.now()) {
  const id = Number(key.slice(QPREFIX.length));
  await storage.transaction(async (txn) => {
    await txn.put(DPREFIX + pad(id), { at: now });
    await txn.delete(key);
  });
}

export async function recordFailure(storage, key, rec) {
  const next = { ...rec, tries: (rec.tries || 0) + 1 };
  await storage.put(key, next);
  return next.tries;
}

export function isExpired(rec, now = Date.now()) {
  return now - (rec.at || 0) > MAX_AGE_MS;
}

/** Forget old processed ids. */
export async function prune(storage, now = Date.now()) {
  const m = await storage.list({ prefix: DPREFIX });
  const all = [...m.entries()];
  const drop = [];
  const overflow = Math.max(0, all.length - DONE_KEEP_MAX);
  all.forEach(([k, v], i) => { if (i < overflow || now - ((v && v.at) || 0) > DONE_KEEP_MS) drop.push(k); });
  for (let i = 0; i < drop.length; i += 100) await storage.delete(drop.slice(i, i + 100));
  return drop.length;
}
