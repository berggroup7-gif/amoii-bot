"""Uploads must stream from disk: a large file may not be loaded into memory (container OOM, exit 137)."""
import asyncio, contextlib, os, resource, tempfile, threading, unittest
from pathlib import Path

from aiohttp import web
from telegram import Bot
from telegram.request import HTTPXRequest

from upload import input_file, open_upload

SIZE_MB = 400


def rss_peak_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # Linux: KiB


class Server:
    def __init__(self):
        self.received = 0
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()

    async def handler(self, request):
        async for chunk in request.content.iter_chunked(1 << 20):
            self.received += len(chunk)
        return web.json_response({"ok": True, "result": {"message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"}}})

    def start(self):
        async def main():
            app = web.Application(client_max_size=0)
            app.router.add_post("/{tail:.*}", self.handler)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self.port = site._server.sockets[0].getsockname()[1]
            self.ready.set()
            await asyncio.Event().wait()
        threading.Thread(target=lambda: self.loop.run_until_complete(main()), daemon=True).start()
        self.ready.wait(10)


class T(unittest.TestCase):
    def test_large_file_is_streamed_not_loaded(self):
        srv = Server()
        srv.start()
        tmp = Path(tempfile.mkdtemp()) / "big.bin"
        with open(tmp, "wb") as f:
            f.truncate(SIZE_MB * 1024 * 1024)  # sparse; reads as zeros

        async def go():
            bot = Bot("1:TEST", base_url=f"http://127.0.0.1:{srv.port}/bot", base_file_url=f"http://127.0.0.1:{srv.port}/file/bot",
                      request=HTTPXRequest(read_timeout=300, write_timeout=300, connect_timeout=30))
            before = rss_peak_mb()
            with open_upload(tmp) as up:
                await bot.send_document(chat_id=1, document=up, write_timeout=300, read_timeout=300)
            return before, rss_peak_mb()

        before, after = asyncio.run(go())
        self.assertGreaterEqual(srv.received, SIZE_MB * 1024 * 1024)
        growth = after - before
        self.assertLess(growth, 150, f"peak RSS grew {growth:.0f} MB for a {SIZE_MB} MB upload")
        tmp.unlink()

    def test_media_group_files_do_not_overwrite_each_other(self):
        from telegram import InputMediaPhoto, InputMediaVideo
        srv = Server()
        sizes = {}
        orig = srv.handler

        async def h(request):
            sizes["len"] = int(request.headers.get("content-length", 0))
            return await orig(request)
        srv.handler = h
        srv.start()
        d = Path(tempfile.mkdtemp())
        a, b = d / "a.jpg", d / "b.mp4"
        for p, mb in ((a, 20), (b, 30)):
            with open(p, "wb") as f:
                f.truncate(mb * 1024 * 1024)

        async def go():
            bot = Bot("1:TEST", base_url=f"http://127.0.0.1:{srv.port}/bot",
                      request=HTTPXRequest(read_timeout=120, write_timeout=120, connect_timeout=30))
            with contextlib.ExitStack() as st:
                items = [InputMediaPhoto(media=input_file(st, a, attach=True)),
                         InputMediaVideo(media=input_file(st, b, attach=True))]
                with contextlib.suppress(Exception):  # the fake server's reply is not a real album
                    await bot.send_media_group(chat_id=1, media=items)
        asyncio.run(go())
        self.assertGreaterEqual(srv.received, 50 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main(verbosity=1)
