"""Pre-start gate: wait (max GATE_TIMEOUT s) for the Durable Object to POST the saved Bot API
session to :AMOII_HTTP_PORT/session (or /skip), unpack it, then exit so the bot can bind the port."""
import base64, io, os, sys, tarfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(os.environ.get("AMOII_HTTP_PORT", "8080"))
SECRET = os.environ.get("AMOII_INTERNAL_SECRET", "")
DATA = os.environ.get("TELEGRAM_BOT_API_DATA_DIR", "/tmp/tgapi-data")
TOKEN = os.environ.get("TELEGRAM_EXTRACT_BOT_TOKEN", "").strip()
TIMEOUT = float(os.environ.get("GATE_TIMEOUT", "45"))
done = threading.Event()


def unpack(b64: str) -> bool:
    raw = base64.b64decode(b64)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.name.startswith("/") or ".." in m.name or not (m.isfile() or m.isdir()):
                return False
        tf.extractall(DATA)
    src = os.path.join(DATA, "BOTDIR")
    if not os.path.isdir(src):
        return False
    os.rename(src, os.path.join(DATA, TOKEN))
    return True


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, body=b"{}"):
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200 if self.path == "/gate" else 503, b'{"gate":true}')

    def do_POST(self):
        if SECRET and self.headers.get("X-Amoii-Internal") != SECRET:
            return self._reply(403)
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        if self.path == "/session" and body.strip():
            try:
                ok = unpack(body.strip())
            except Exception as e:  # noqa: BLE001
                print(f"gate: unpack failed: {e}", flush=True)
                ok = False
            print("gate: Bot API session restored" if ok else "gate: session invalid, fresh login", flush=True)
        else:
            print("gate: no session, fresh login", flush=True)
        self._reply(200, b'{"ok":true}')
        done.set()


def main():
    if not TOKEN:
        sys.exit(0)
    os.makedirs(DATA, exist_ok=True)
    srv = HTTPServer(("0.0.0.0", PORT), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    if not done.wait(TIMEOUT):
        print("gate: timeout, fresh login", flush=True)
    srv.shutdown()
    srv.server_close()


if __name__ == "__main__":
    main()
