"""Expose one read-only ISO member to a seekable external media client."""

from contextlib import contextmanager
from contextvars import copy_context
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
from threading import Event, Thread

from . import disc_files


class RangeHandler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *_):
        # Keep the private URL and requests out of the application log.
        pass

    def do_HEAD(self):
        self._serve(False)

    def do_GET(self):
        self._serve(True)

    def _resource(self):
        if self.path == self.server.route:
            return self.server.size, "video/mp2t"

    def _serve(self, body):
        server = self.server
        resource = self._resource()
        if resource is None:
            self.send_error(404)
            return
        size, mime = resource
        start, end = 0, size - 1
        requested = self.headers.get("Range")
        if requested is not None:
            match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", requested)
            if match and match[1]:
                start = int(match[1])
                if match[2]:
                    end = min(end, int(match[2]))
            elif match and match[2]:
                start = max(0, size - int(match[2]))
            else:
                start = size
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if requested else 200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if body:
            try:
                server.context.copy().run(self._transfer, start, end - start + 1)
            except (ConnectionError, TimeoutError):
                # Players routinely disconnect and request a different offset.
                pass

    def _transfer(self, start, remaining):
        raise NotImplementedError


class _ClipHandler(RangeHandler):
    def _transfer(self, start, remaining):
        with disc_files.open_binary(self.server.clip) as stream:
            stream.seek(self.server.offset + start)
            while remaining and not self.server.stopped.is_set():
                data = stream.read(min(remaining, 256 * 1024))
                if not data:
                    break
                self.wfile.write(data)
                remaining -= len(data)


@contextmanager
def media_input(path, *, offset=0, end=None):
    """Keep the endpoint alive only for the consumer. Real paths need no adapter."""
    if not offset and end is None and disc_files.image_path(path) is None:
        yield path
        return
    with ThreadingHTTPServer(("127.0.0.1", 0), _ClipHandler) as server:
        server.clip = Path(path).absolute()
        server.offset = offset
        size = disc_files.getsize(server.clip)
        server.size = (size if end is None else min(size, end)) - offset
        if offset < 0 or server.size <= 0:
            raise ValueError((offset, end))
        server.context = copy_context()
        server.route = "/" + secrets.token_urlsafe(24) + ".m2ts"
        server.stopped = Event()
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{server.route}"
        finally:
            server.stopped.set()
            server.shutdown()
            thread.join()
