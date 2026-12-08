// Amoii on Cloudflare: Telegram webhook -> Worker -> Durable Object -> Container
// (durable_object scheduling policy; container sleeps ~10 min after the last activity).
import { DurableObject } from "cloudflare:workers";
import { isAllowed } from "./access.js";
import { applyContainerState } from "./state.js";

const PORT = 8080;
const IDLE_MS = 10 * 60 * 1000;          // stop after 10 min without updates / jobs
const TICK_MS = 2 * 60 * 1000;           // supervisor alarm while running
const MAX_BUSY_MS = 3 * 60 * 60 * 1000;  // hard cap for a single busy stretch
const READY_TIMEOUT_MS = 120 * 1000;
export const INSTANCE = { vcpu: 0.25, memoryMib: 1024, diskMb: 8000 };

function b64(obj) {
  return btoa(unescape(encodeURIComponent(JSON.stringify(obj))));
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class AmoiiContainer extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.env = env;
    // the inactivity timeout does not survive a Durable Object restart (e.g. a deploy): re-apply it
    if (ctx.container?.running) {
      void ctx.blockConcurrencyWhile(() => this.keepAlive());
    }
  }

  async keepAlive() {
    try { await this.ctx.container.setInactivityTimeout(IDLE_MS + 5 * 60 * 1000); }
    catch (e) { console.log("setInactivityTimeout failed", String(e)); }
  }

  hdrs() {
    return { "X-Amoii-Internal": this.env.INTERNAL_SECRET, "content-type": "application/json" };
  }

  port() {
    return this.ctx.container.getTcpPort(PORT);
  }

  async cfetch(path, init = {}) {
    return this.port().fetch(`http://container${path}`, init);
  }

  async ready() {
    try {
      const r = await this.cfetch("/health");
      return r.ok;
    } catch {
      return false;
    }
  }

  async ensureRunning() {
    const c = this.ctx.container;
    if (!c) throw new Error("no container configured");
    let cold = false;
    if (!c.running) {
      const access = (await this.ctx.storage.get("access")) || { helloojaja_id: null, allowed: [] };
      const batches = (await this.ctx.storage.get("batches")) || {};
      const session = (await this.ctx.storage.get("session")) || "";
      const userSession = (await this.ctx.storage.get("user_session")) || null;
      c.start({
        image: c.images.amoii,
        instance: INSTANCE,
        enableInternet: true,
        env: {
          TELEGRAM_EXTRACT_BOT_TOKEN: this.env.TELEGRAM_BOT_TOKEN,
          TELEGRAM_API_ID: this.env.TELEGRAM_API_ID,
          TELEGRAM_API_HASH: this.env.TELEGRAM_API_HASH,
          AMOII_INTERNAL_SECRET: this.env.INTERNAL_SECRET,
          // save-restrict (optional): MongoDB for persistent user sessions/settings
          DB_URI: this.env.DB_URI || "",
          DB_NAME: this.env.DB_NAME || "",
          AMOII_HTTP_PORT: String(PORT),
          ACCESS_JSON_B64: b64(access),
          BATCHES_JSON_B64: b64(batches),
          USER_SESSION_B64: userSession ? b64(userSession) : "",
          TZ: "Asia/Kuala_Lumpur",
        },
      });
      c.monitor().then(
        () => console.log("container exited"),
        (e) => console.log("container error", String(e)),
      );
      await this.ctx.storage.put("startedAt", Date.now());
      cold = true;
      // hand the saved Bot API session to the pre-start gate (before telegram-bot-api starts)
      const gateDeadline = Date.now() + 60000;
      for (;;) {
        try {
          const r = await this.cfetch("/session", { method: "POST", headers: this.hdrs(), body: session });
          if (r.ok) break;
        } catch { /* gate not up yet */ }
        if (Date.now() > gateDeadline) { console.log("session gate not reached"); break; }
        await sleep(500);
      }
    }
    const deadline = Date.now() + READY_TIMEOUT_MS;
    while (!(await this.ready())) {
      if (Date.now() > deadline) throw new Error("container not ready");
      await sleep(1000);
    }
    await this.keepAlive(); // backstop if alarms stop
    await this.touch();
    return cold;
  }

  async touch() {
    await this.ctx.storage.put("lastActivity", Date.now());
    const a = await this.ctx.storage.getAlarm();
    if (!a) await this.ctx.storage.setAlarm(Date.now() + TICK_MS);
  }

  async syncState() {
    try {
      const r = await this.cfetch("/state", { headers: this.hdrs() });
      if (!r.ok) return;
      const s = await r.json();
      const { puts, deletes } = applyContainerState(s);
      if (Object.keys(puts).length) await this.ctx.storage.put(puts);
      for (const k of deletes) await this.ctx.storage.delete(k);
    } catch (e) {
      console.log("syncState failed", String(e));
    }
  }

  async saveSession(final) {
    try {
      const r = await this.cfetch(`/session${final ? "?final=1" : ""}`, { method: "POST", headers: this.hdrs() });
      const j = r.ok ? await r.json() : null;
      if (j && j.ok && j.session) {
        await this.ctx.storage.put("session", j.session);
        await this.ctx.storage.put("sessionSavedAt", Date.now());
        return true;
      }
    } catch (e) {
      console.log("saveSession failed", String(e));
    }
    return false;
  }

  async importSession(b64) {
    if (this.ctx.container?.running) throw new Error("stop the container first");
    await this.ctx.storage.put("session", b64);
    await this.ctx.storage.put("sessionSavedAt", Date.now());
    return { ok: true, bytes: b64.length };
  }

  async deliver(update) {
    const access = await this.ctx.storage.get("access");
    if (!isAllowed(update, access)) return { status: "ignored" };
    const cold = await this.ensureRunning();
    const r = await this.cfetch("/update", { method: "POST", headers: this.hdrs(), body: JSON.stringify(update) });
    if (!r.ok) throw new Error(`container /update ${r.status}`);
    await this.syncState(); // persist access/batches/encrypted user session immediately
    return { status: cold ? "delivered-cold" : "delivered" };
  }

  // Synthetic self-check: start the container and report health (no Telegram messages).
  async selfcheck() {
    const cold = await this.ensureRunning();
    let busy = null;
    try { busy = await (await this.cfetch("/busy")).json(); } catch { /* ignore */ }
    return { cold, running: this.ctx.container.running, busy };
  }

  async halt() {
    const c = this.ctx.container;
    if (c && c.running && (await this.ready())) {
      await this.syncState();
      await this.saveSession(true);
    }
    if (c && c.running) {
      try { c.signal(9); } catch (e) { console.log("signal failed", String(e)); }
      try { await c.destroy(); } catch (e) { console.log("destroy failed", String(e)); }
    }
    await this.ctx.storage.deleteAlarm();
    return { running: !!(c && c.running) };
  }

  async status() {
    const running = !!this.ctx.container?.running;
    let busy = null;
    if (running && (await this.ready())) {
      try { busy = await (await this.cfetch("/busy")).json(); } catch { /* ignore */ }
    }
    return {
      running, busy, hasSession: !!(await this.ctx.storage.get("session")),
      sessionSavedAt: await this.ctx.storage.get("sessionSavedAt"),
      startedAt: await this.ctx.storage.get("startedAt"),
      lastActivity: await this.ctx.storage.get("lastActivity"),
    };
  }

  async alarm() {
    const c = this.ctx.container;
    if (!c || !c.running) {
      await this.ctx.storage.delete("busySince");
      return; // nothing to supervise; no new alarm
    }
    await this.keepAlive();
    const now = Date.now();
    let busy = false;
    if (await this.ready()) {
      try { busy = !!(await (await this.cfetch("/busy")).json()).busy; } catch { /* idle */ }
      await this.syncState();
      await this.saveSession(false);
    }
    if (busy) {
      const since = (await this.ctx.storage.get("busySince")) || now;
      await this.ctx.storage.put("busySince", since);
      if (now - since < MAX_BUSY_MS) {
        await this.ctx.storage.put("lastActivity", now);
        await this.ctx.storage.setAlarm(now + TICK_MS);
        return;
      }
    } else {
      await this.ctx.storage.delete("busySince");
    }
    const last = (await this.ctx.storage.get("lastActivity")) || 0;
    if (now - last < IDLE_MS && !busy) {
      await this.ctx.storage.setAlarm(Math.min(now + TICK_MS, last + IDLE_MS + 1000));
      return;
    }
    console.log("idle: stopping container");
    await this.syncState();
    await this.saveSession(true);
    try {
      c.signal(15);
      await Promise.race([c.monitor().catch(() => {}), sleep(20000)]);
    } catch { /* ignore */ }
    if (c.running) await c.destroy("idle");
  }
}

function eqConst(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const internalReq = (request.headers.get("X-Amoii-Internal") || "") === (env.INTERNAL_SECRET || "_");
    const doName = internalReq && url.searchParams.get("do") === "legacy" ? "amoii" : "amoii-v2";
    const stub = env.AMOII.getByName(doName);
    if (request.method === "POST" && url.pathname === "/telegram") {
      if (!eqConst(request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "", env.WEBHOOK_SECRET || "")) {
        return new Response("forbidden", { status: 403 });
      }
      let update;
      try { update = await request.json(); } catch { return new Response("bad json", { status: 400 }); }
      try {
        return Response.json({ ok: true, ...(await stub.deliver(update)) });
      } catch (e) {
        console.log("deliver failed", String(e));
        return new Response("retry later", { status: 503 }); // Telegram retries the update
      }
    }
    const internal = eqConst(request.headers.get("X-Amoii-Internal") || "", env.INTERNAL_SECRET || "");
    if (internal && url.pathname === "/status") return Response.json(await stub.status());
    if (internal && url.pathname === "/selfcheck" && request.method === "POST") {
      try { return Response.json(await stub.selfcheck()); }
      catch (e) { return Response.json({ ok: false, error: String(e) }, { status: 500 }); }
    }
    if (internal && url.pathname === "/session" && request.method === "PUT") {
      try { return Response.json(await stub.importSession((await request.text()).trim())); }
      catch (e) { return Response.json({ ok: false, error: String(e) }, { status: 409 }); }
    }
    if (internal && url.pathname === "/stop" && request.method === "POST") {
      try { return Response.json(await stub.halt()); }
      catch (e) { return Response.json({ ok: false, error: String(e && e.stack || e) }, { status: 500 }); }
    }
    if (url.pathname === "/") return new Response("Amoii OK");
    return new Response("not found", { status: 404 });
  },
};
