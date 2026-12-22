#!/usr/bin/env python3
"""Loopback HTTP reverse proxy. Retry HTTP 429 before forwarding response headers."""
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import base64
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import select
import signal
import socket
import ssl
import tempfile
import threading
import time
import urllib.parse
import urllib.request

VERSION = "0.2.1"
HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
               "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection"}


@dataclass
class Settings:
    upstream: str
    token: str
    port: int = 43129
    retry_seconds: float = 1
    connect_timeout: float = 30
    read_timeout: float = 300
    max_body_bytes: int = 128 * 1024 * 1024
    max_concurrent: int = 8
    use_system_proxy: bool = True
    data_dir: str = ""

    @property
    def prefix(self):
        return "/whip/" + self.token

    @property
    def base_url(self):
        return "http://127.0.0.1:{}{}{}".format(
            self.port, self.prefix, urllib.parse.urlsplit(self.upstream).path.rstrip("/") + "/")

    @classmethod
    def load(cls, path):
        value = cls(**json.loads(Path(path).read_text()))
        return value.validate()

    def validate(self):
        value = self
        u = urllib.parse.urlsplit(value.upstream)
        loopback = u.hostname in {"127.0.0.1", "localhost", "::1"}
        if (u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password or u.fragment
                or (u.scheme == "http" and not loopback)
                or not 0 < value.port < 65536 or len(value.token) < 24
                or not math.isfinite(value.retry_seconds) or value.retry_seconds < 1
                or not math.isfinite(value.connect_timeout) or value.connect_timeout <= 0
                or not math.isfinite(value.read_timeout) or value.read_timeout <= 0
                or not 1 <= value.max_concurrent <= 64 or value.max_body_bytes <= 0
                or not value.data_dir or not Path(value.data_dir).is_absolute()
                or not all(c.isalnum() or c in "_-" for c in value.token)):
            raise ValueError("Invalid proxy settings")
        if u.hostname in {"127.0.0.1", "localhost"} and u.port == value.port:
            raise ValueError("Upstream would point back to this proxy")
        return value


def retry_delay(headers, minimum, wall_time=None):
    """Honor valid server hints, including the provider-prefixed gateway header."""
    now = time.time() if wall_time is None else wall_time
    result = minimum
    for key in ["Retry-After", "llm_provider-retry-after", "x-retry-after"]:
        for raw in headers.get_all(key, []) if hasattr(headers, "get_all") else [headers.get(key)]:
            if raw is None:
                continue
            try:
                delay = float(raw)
            except (ValueError, TypeError):
                try:
                    delay = parsedate_to_datetime(raw).timestamp() - now
                except (ValueError, TypeError, OverflowError):
                    continue
            if math.isfinite(delay) and delay >= 0:
                result = max(result, delay)
    return result


def filtered_headers(headers):
    connection_names = set()
    for value in headers.get_all("Connection", []):
        connection_names.update(x.strip().lower() for x in value.split(","))
    return [(k, v) for k, v in headers.items() if k.lower() not in HOP_HEADERS | connection_names]


class Cancellation:
    def __init__(self, client, stopped):
        self.client = client
        self.stopped = stopped
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.upstream_socket = None
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()

    def set_socket(self, value):
        with self.lock:
            self.upstream_socket = value
            if value is not None and self.cancelled.is_set():
                self.interrupt(value)

    @staticmethod
    def interrupt(value):
        try:
            value.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def watch(self):
        while not self.finished.is_set():
            try:
                ready = select.select([self.client], [], [], 0.2)[0]
                closed = bool(ready) and not self.client.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
            except BlockingIOError:
                closed = False
            except OSError:
                closed = True
            if closed or self.stopped.is_set():
                self.cancelled.set()
                with self.lock:
                    if self.upstream_socket is not None:
                        self.interrupt(self.upstream_socket)
                return
            # Avoid spinning when another pipelined request is readable.
            if ready:
                self.finished.wait(0.1)

    def close(self):
        self.finished.set()
        self.thread.join(timeout=0.5)


class WhipServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True

    def __init__(self, settings, logger=None):
        self.settings = settings
        self.logger = logger or logging.getLogger("whip.null")
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.not_before = 0.0
        self.slots = threading.BoundedSemaphore(settings.max_concurrent)
        self.stats = {"requests": 0, "active": 0, "attempts": 0, "rate_limited": 0,
                      "completed": 0, "cancelled": 0, "transport_errors": 0}
        super().__init__(("127.0.0.1", settings.port), WhipHandler)
        settings.port = self.server_port

    def bump(self, **changes):
        with self.lock:
            for k, value in changes.items():
                self.stats[k] += value

    def event(self, event, **safe_fields):
        # Callers supply event codes and numerical fields only. Never log URLs,
        # request/response bodies, headers, provider errors, keys or local tokens.
        self.logger.info(json.dumps({"event": event, **safe_fields}, separators=(",", ":")))

    def health(self):
        with self.lock:
            return {"service": "codex429-whip", "version": VERSION, **self.stats}

    def cooldown(self, delay):
        with self.lock:
            self.not_before = max(self.not_before, time.monotonic() + delay)

    def wait_ready(self, cancellation):
        while not cancellation.cancelled.is_set() and not self.stopped.is_set():
            with self.lock:
                remaining = self.not_before - time.monotonic()
            if remaining <= 0:
                return True
            cancellation.cancelled.wait(min(remaining, 0.2))
        return False

    def shutdown(self):
        self.stopped.set()
        super().shutdown()


def upstream_connection(settings, request_path):
    u = urllib.parse.urlsplit(settings.upstream)
    parsed = urllib.parse.urlsplit(request_path)
    target = parsed.path
    query = "&".join(x for x in [u.query, parsed.query] if x)
    if query:
        target += "?" + query
    proxy = None
    if settings.use_system_proxy and not urllib.request.proxy_bypass(u.hostname):
        values = urllib.request.getproxies()
        raw = values.get(u.scheme) or values.get("all")
        if raw:
            proxy = urllib.parse.urlsplit(raw)
            if proxy.scheme != "http" or not proxy.hostname:
                raise ValueError("Only an HTTP CONNECT network proxy is supported")
    host = proxy.hostname if proxy else u.hostname
    port = (proxy.port or 80) if proxy else (u.port or (443 if u.scheme == "https" else 80))
    headers = {}
    if proxy and proxy.username is not None:
        credentials = urllib.parse.unquote(proxy.username) + ":" + urllib.parse.unquote(proxy.password or "")
        headers["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=settings.connect_timeout,
                                          context=ssl.create_default_context())
        if proxy:
            conn.set_tunnel(u.hostname, u.port or 443, headers=headers)
        headers = {}  # Proxy credentials must never reach the model provider.
    else:
        conn = http.client.HTTPConnection(host, port, timeout=settings.connect_timeout)
        if proxy:
            target = urllib.parse.urlunsplit((u.scheme, u.netloc, parsed.path, query, ""))
    return conn, target, u.netloc, headers


class WhipHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Codex429Whip/" + VERSION
    sys_version = ""

    def handle(self):
        try: super().handle()
        except OSError:
            # A local client can disconnect before headers/body are available.
            # Never let socketserver emit raw request-related diagnostics.
            pass

    def log_message(self, *_):
        pass

    def reply(self, code, value):
        body = json.dumps(value, separators=(",", ":")).encode()
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try: self.wfile.write(body)
            except OSError: pass

    def authorized(self):
        path = urllib.parse.urlsplit(self.path).path
        parts = path.split("/", 3)
        host = self.headers.get("Host", "").lower()
        allowed_hosts = {"127.0.0.1:" + str(self.server.server_port), "localhost:" + str(self.server.server_port)}
        return (self.path.startswith("/") and not self.path.startswith("//")
                and len(self.headers.get_all("Host", [])) == 1
                and host in allowed_hosts and "Origin" not in self.headers and len(parts) == 4
                and parts[1] == "whip" and hmac.compare_digest(parts[2], self.server.settings.token))

    def handle_expect_100(self):
        if not self.authorized():
            self.reply(403, {"error": {"type": "whip_forbidden"}})
            return False
        return super().handle_expect_100()

    def request_body(self):
        settings = self.server.settings
        lengths = self.headers.get_all("Content-Length", [])
        encodings = self.headers.get_all("Transfer-Encoding", [])
        if (len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings)
                or (encodings and encodings[0].lower().strip() != "chunked")
                or (lengths and not lengths[0].isascii())
                or (lengths and not lengths[0].isdigit())):
            raise ValueError("Ambiguous request framing")
        directory = settings.data_dir or None
        body = tempfile.SpooledTemporaryFile(max_size=4*1024*1024, dir=directory)
        size = 0
        try:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                while True:
                    line = self.rfile.readline(256)
                    if not line.endswith(b"\r\n"):
                        raise ValueError("Malformed chunk header")
                    chunk_size = int(line.split(b";", 1)[0], 16)
                    if chunk_size < 0 or size + chunk_size > settings.max_body_bytes:
                        raise OverflowError("Request too large")
                    if chunk_size == 0:
                        trailer_size = 0
                        while True:
                            line = self.rfile.readline(8193)
                            trailer_size += len(line)
                            if trailer_size > 65536 or not line:
                                raise ValueError("Malformed trailers")
                            if line == b"\r\n":
                                break
                        break
                    remaining = chunk_size
                    while remaining:
                        data = self.rfile.read(min(65536, remaining))
                        if not data:
                            raise ConnectionError("Client disconnected")
                        body.write(data); size += len(data); remaining -= len(data)
                    if self.rfile.read(2) != b"\r\n":
                        raise ValueError("Malformed chunk terminator")
            else:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0:
                    raise ValueError("Negative content length")
                if length > settings.max_body_bytes:
                    raise OverflowError("Request too large")
                while size < length:
                    data = self.rfile.read(min(65536, length-size))
                    if not data:
                        raise ConnectionError("Client disconnected")
                    body.write(data); size += len(data)
            body.seek(0)
            return body, size
        except BaseException:
            body.close()
            raise

    def do_GET(self): self.forward()
    def do_POST(self): self.forward()
    def do_PUT(self): self.forward()
    def do_PATCH(self): self.forward()
    def do_DELETE(self): self.forward()
    def do_HEAD(self): self.forward()

    def forward(self):
        if not self.authorized():
            self.reply(403, {"error": {"type": "whip_forbidden"}}); return
        settings = self.server.settings
        remainder = self.path[len(settings.prefix):]
        if urllib.parse.urlsplit(remainder).path == "/_health":
            self.reply(200, self.server.health()); return
        base = urllib.parse.urlsplit(settings.upstream).path.rstrip("/") + "/"
        if not urllib.parse.urlsplit(remainder).path.startswith(base):
            self.reply(404, {"error": {"type": "whip_invalid_path"}}); return
        self.close_connection = True  # Preserve streaming without buffering or re-chunking.
        self.connection.settimeout(30)
        try:
            body, size = self.request_body()
        except OverflowError:
            self.reply(413, {"error": {"type": "whip_body_too_large"}}); return
        except (ValueError, ConnectionError, OSError):
            self.reply(400, {"error": {"type": "whip_invalid_request"}}); return
        cancel = Cancellation(self.connection, self.server.stopped)
        acquired = False
        sent_headers = False
        self.server.bump(requests=1, active=1)
        try:
            while not cancel.cancelled.is_set() and not self.server.stopped.is_set():
                acquired = self.server.slots.acquire(timeout=0.2)
                if acquired:
                    break
            if not acquired:
                return
            while self.server.wait_ready(cancel):
                conn = response = None
                try:
                    conn, target, host, extra = upstream_connection(settings, remainder)
                    conn.connect()
                    cancel.set_socket(conn.sock)
                    conn.sock.settimeout(settings.read_timeout)
                    if cancel.cancelled.is_set():
                        break
                    conn.putrequest(self.command, target, skip_host=True, skip_accept_encoding=True)
                    conn.putheader("Host", host)
                    for k, v in filtered_headers(self.headers):
                        if k.lower() not in {"host", "content-length", "expect"}:
                            conn.putheader(k, v)
                    for k, v in extra.items(): conn.putheader(k, v)
                    conn.putheader("Content-Length", str(size))
                    conn.endheaders()
                    body.seek(0)
                    while data := body.read(65536):
                        conn.send(data)
                    self.server.bump(attempts=1)
                    response = conn.getresponse()
                    if response.status == 429:
                        delay = retry_delay(response.headers, settings.retry_seconds)
                        self.server.bump(rate_limited=1)
                        self.server.event("http_429_wait", seconds=round(delay, 3))
                        self.server.cooldown(delay)
                        continue
                    if cancel.cancelled.is_set():
                        break
                    self.send_response_only(response.status, response.reason)
                    for k, v in filtered_headers(response.headers):
                        if response.chunked and k.lower() == "content-length":
                            continue
                        self.send_header(k, v)
                    self.send_header("Connection", "close")
                    self.end_headers(); sent_headers = True
                    if self.command != "HEAD":
                        while not cancel.cancelled.is_set():
                            data = response.read1(65536)
                            if not data:
                                break
                            self.wfile.write(data); self.wfile.flush()
                    if (self.command != "HEAD" and response.length not in (None, 0)
                            and not cancel.cancelled.is_set()):
                        raise http.client.IncompleteRead(b"")
                    if not cancel.cancelled.is_set():
                        self.server.bump(completed=1)
                    return
                finally:
                    cancel.set_socket(None)
                    if response is not None: response.close()
                    if conn is not None: conn.close()
        except (OSError, ValueError, http.client.HTTPException, ssl.SSLError):
            if not cancel.cancelled.is_set():
                self.server.bump(transport_errors=1)
                self.server.event("upstream_transport_error")
                if not sent_headers:
                    try: self.reply(502, {"error": {"type": "whip_upstream_error", "message": "Upstream connection failed"}})
                    except OSError: pass
        finally:
            if cancel.cancelled.is_set(): self.server.bump(cancelled=1)
            cancel.close(); body.close()
            if acquired: self.server.slots.release()
            self.server.bump(active=-1)


def main():
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", required=True)
    args = p.parse_args()
    os.umask(0o077)
    settings = Settings.load(args.config)
    directory = Path(settings.data_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    logger = logging.getLogger("whip")
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(directory/"proxy-events.log", maxBytes=262144, backupCount=1)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s")); logger.addHandler(handler)
    server = WhipServer(settings, logger)
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    server.event("started", port=server.server_port)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close(); server.event("stopped")


if __name__ == "__main__":
    main()
