import { Container } from "@cloudflare/containers";
import { isAllowed } from "./access.js";

const PORT = 8080;
const MAX_BUSY_MS = 3 * 60 * 60 * 1000; // never keep a busy container awake longer than 3 h

function b64(obj) {
  return btoa(unescape(encodeURIComponent(JSON.stringify(obj))));
}

export class AmoiiContainer extends Container {
  defaultPort = PORT;
  sleepAfter = "10m";
  enableInternet = true;

  internalHeaders() {
    return { "X-Amoii-Internal": this.env.INTERNAL_SECRET, "content-type": "application/json" };
  }

  async ensureStarted() {
    const st = await this.getState();
    if (st.status === "running" || st.status === "healthy") return false;
    const access = (await this.ctx.storage.get("access")) || { helloojaja_id: null, allowed: [] };
    const batches = (await this.ctx.storage.get("batches")) || {};
    await this.startAndWaitForPorts({
      ports: PORT,
      startOptions: {
        envVars: {
          TELEGRAM_EXTRACT_BOT_TOKEN: this.env.TELEGRAM_BOT_TOKEN,
          TELEGRAM_API_ID: this.env.TELEGRAM_API_ID,
          TELEGRAM_API_HASH: this.env.TELEGRAM_API_HASH,
          AMOII_INTERNAL_SECRET: this.env.INTERNAL_SECRET,
          AMOII_HTTP_PORT: String(PORT),
          ACCESS_JSON_B64: b64(access),
          BATCHES_JSON_B64: b64(batches),
          TZ: "Asia/Kuala_Lumpur",
        },
      },
      cancellationOptions: { instanceGetTimeoutMS: 60000, portReadyTimeoutMS: 90000 },
    });
    await this.ctx.storage.put("startedAt", Date.now());
    return true;
  }

  async syncState() {
    try {
      const r = await this.containerFetch("http://c/state", { headers: this.internalHeaders() }, PORT);
      if (!r.ok) return;
      const s = await r.json();
      if (s.access) await this.ctx.storage.put("access", s.access);
      if (s.batches) await this.ctx.storage.put("batches", s.batches);
    } catch (e) {
      console.log("syncState failed", String(e));
    }
  }

  // Called by the Worker for each Telegram update. Returns {status}.
  async deliver(update) {
    const access = await this.ctx.storage.get("access");
    if (!isAllowed(update, access)) return { status: "ignored" };
    const cold = await this.ensureStarted();
    const r = await this.containerFetch("http://c/update",
      { method: "POST", headers: this.internalHeaders(), body: JSON.stringify(update) }, PORT);
    if (!r.ok) throw new Error(`container /update ${r.status}`);
    if (!cold) await this.syncState();
    return { status: cold ? "delivered-cold" : "delivered" };
  }

  async status() {
    const st = await this.getState();
    let busy = null;
    if (st.status === "running" || st.status === "healthy") {
      try { busy = await (await this.containerFetch("http://c/busy", {}, PORT)).json(); } catch { /* ignore */ }
    }
    return { state: st.status, busy, startedAt: await this.ctx.storage.get("startedAt") };
  }

  async onActivityExpired() {
    let busy = false;
    try {
      const r = await this.containerFetch("http://c/busy", {}, PORT);
      busy = r.ok && (await r.json()).busy;
    } catch { /* treat as idle */ }
    const now = Date.now();
    if (busy) {
      const since = (await this.ctx.storage.get("busySince")) || now;
      await this.ctx.storage.put("busySince", since);
      if (now - since < MAX_BUSY_MS) {
        await this.renewActivityTimeout();
        return; // keep working
      }
    }
    await this.ctx.storage.delete("busySince");
    await this.syncState();
    await this.stop();
  }

  onStop(p) {
    console.log("container stopped", JSON.stringify(p || {}));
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
    const stub = env.AMOII.getByName("amoii");
    if (request.method === "POST" && url.pathname === "/telegram") {
      if (!eqConst(request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "", env.WEBHOOK_SECRET || "")) {
        return new Response("forbidden", { status: 403 });
      }
      let update;
      try { update = await request.json(); } catch { return new Response("bad json", { status: 400 }); }
      try {
        const res = await stub.deliver(update);
        return Response.json({ ok: true, ...res });
      } catch (e) {
        console.log("deliver failed", String(e));
        return new Response("retry later", { status: 503 }); // Telegram retries the update
      }
    }
    if (url.pathname === "/status" && eqConst(request.headers.get("X-Amoii-Internal") || "", env.INTERNAL_SECRET || "")) {
      return Response.json(await stub.status());
    }
    if (url.pathname === "/") return new Response("Amoii OK");
    return new Response("not found", { status: 404 });
  },
};
