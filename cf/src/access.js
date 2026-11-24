// Mirror of access.py, used to avoid waking the container for strangers.
export const IAMBERGS_ID = 1139859641;
const OWNER_USERNAMES = new Set(["iambergs", "helloojaja"]);

export function senderOf(update) {
  const m = update.message || update.edited_message || update.callback_query || update.my_chat_member || update.chat_member;
  return (m && m.from) || null;
}

export function isAllowed(update, access) {
  const from = senderOf(update);
  if (!from || from.is_bot) return false;
  const id = Number(from.id);
  const uname = (from.username || "").toLowerCase();
  if (id === IAMBERGS_ID || OWNER_USERNAMES.has(uname)) return true;
  const a = access || {};
  if (a.helloojaja_id != null && Number(a.helloojaja_id) === id) return true;
  for (const it of a.allowed || []) {
    if (it && it.id != null && Number(it.id) === id) return true;
    if (it && it.username && uname && String(it.username).toLowerCase().replace(/^@/, "") === uname) return true;
  }
  return false;
}
