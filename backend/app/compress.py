"""Smaller answers over the network: the app's own files are compressed when they are built, and JSON when it is sent.

Only answers that are complete are compressed. One that arrives in pieces (a run's log, an AI answer) goes out as it
is, because compressing would hold its first pieces back.
"""
from __future__ import annotations

import asyncio
import gzip
import mimetypes
from pathlib import Path
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

MIN_BYTES = 1024
IN_THREAD = 200_000  # from this size on, compressing takes long enough to hold up other requests
_ENCODINGS = (("br", ".br"), ("gzip", ".gz"))


def accepted(header: str) -> set[str]:
    """The encodings a browser takes, from its Accept-Encoding header."""
    out = set()
    for part in header.lower().split(","):
        name, _, params = part.strip().partition(";")
        if params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000"):
            out.add(name.strip())
    return out


class CompressJSON:
    """ASGI middleware: gzip for complete JSON answers of a useful size."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or "gzip" not in accepted(Headers(scope=scope).get("accept-encoding", "")):
            return await self.app(scope, receive, send)
        start: Any = None

        async def out(message: Any) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                if headers.get("content-type", "").startswith("application/json") and "content-encoding" not in headers:
                    start = message  # held until the body shows whether it is complete
                    return
            elif start is not None and message["type"] == "http.response.body":
                first, start = start, None
                headers = MutableHeaders(raw=first["headers"])
                headers.add_vary_header("Accept-Encoding")
                body = message.get("body", b"")
                if not message.get("more_body") and len(body) >= MIN_BYTES:
                    body = await asyncio.to_thread(gzip.compress, body, 5) if len(body) > IN_THREAD else gzip.compress(body, 5)
                    headers["Content-Encoding"] = "gzip"
                    headers["Content-Length"] = str(len(body))
                    message = {**message, "body": body}
                await send(first)
            await send(message)

        await self.app(scope, receive, out)


class BuiltAssets(StaticFiles):
    """The files of frontend/dist/assets, from the .br or .gz the build wrote beside them when the browser takes it."""

    def file_response(self, full_path: Any, stat_result: Any, scope: Any, status_code: int = 200) -> Response:
        takes = accepted(Headers(scope=scope).get("accept-encoding", ""))
        for name, suffix in _ENCODINGS:
            packed = Path(f"{full_path}{suffix}")
            if name in takes and packed.is_file():
                kind = mimetypes.guess_type(str(full_path))[0] or "application/octet-stream"
                return FileResponse(packed, status_code=status_code, media_type=kind,
                                    headers={"Content-Encoding": name, "Vary": "Accept-Encoding"})
        return super().file_response(full_path, stat_result, scope, status_code)
