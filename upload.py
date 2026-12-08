"""Upload helpers: stream files from disk instead of loading them into memory.

python-telegram-bot's InputFile(fh) calls fh.read() (the whole file lands in RAM); a 1-2 GB upload then
runs a small container out of memory. With read_file_handle=False the open handle is handed to httpx,
which streams the multipart body in small chunks. Keep the file open until the request finishes."""
from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator

from telegram import InputFile


def input_file(stack: contextlib.ExitStack, path, filename: str | None = None, attach: bool = False) -> InputFile:
    """Open `path` on `stack` and wrap it as a streaming InputFile.
    attach=True gives the file its own multipart field name: required when several files go in one
    request (media groups), otherwise they overwrite each other."""
    p = Path(path)
    fh = stack.enter_context(open(p, "rb"))
    return InputFile(fh, filename=filename or p.name, attach=attach, read_file_handle=False)


@contextlib.contextmanager
def open_upload(path, filename: str | None = None) -> Iterator[InputFile]:
    with contextlib.ExitStack() as stack:
        yield input_file(stack, path, filename)
