"""ASGI middleware and limits that make the web app safe to expose publicly."""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import Counter, defaultdict, deque
from typing import Callable, Mapping

SECURITY_HEADERS = {
    # The page can hold API keys, so nothing but its own files may run or be contacted.
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "strict-transport-security": "max-age=31536000",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}


class BodyTooLarge(Exception):
    pass


class SecurityMiddleware:
    """Adds the security headers and stops reading a request body past its path's limit.

    Paths missing from `body_limits` may not send a body at all.
    """

    def __init__(self, app, body_limits: Mapping[str, int]):
        self.app = app
        self.body_limits = body_limits

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_body = self.body_limits.get(scope["path"], 0)
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_body:
                    raise BodyTooLarge
            return message

        async def secured_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(k.encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
                if scope["path"].startswith("/api/"):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": [*message["headers"], *headers]}
            await send(message)

        try:
            await self.app(scope, limited_receive, secured_send)
        except BodyTooLarge:
            if started:
                raise
            body = b'{"error": "That is too large. CVs can be up to 5 MB."}'
            await secured_send({
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"connection", b"close")],
            })
            await send({"type": "http.response.body", "body": body})


def client_id(address: str) -> str:
    """The identity to rate limit. One IPv6 customer controls at least a whole /64, so count it as one."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


class ConcurrencyLimiter:
    """Allows `total` things at once, and `per_client` for any one client, so nobody can take every slot."""

    def __init__(self, total: int, per_client: int):
        self.total = total
        self.per_client = per_client
        self._active: Counter = Counter()
        self._lock = threading.Lock()

    def acquire(self, client: str) -> bool:
        with self._lock:
            if self._active.total() >= self.total or self._active[client] >= self.per_client:
                return False
            self._active[client] += 1
            return True

    def release(self, client: str) -> None:
        with self._lock:
            self._active[client] -= 1
            if self._active[client] <= 0:
                del self._active[client]


class SharedQuota:
    """Shares one daily quota between clients, capping each so nobody can use it all.

    In memory, so it starts again when the host restarts; the provider's own limit is the backstop.
    """

    def __init__(self, total: int, per_client: int, clock: Callable[[], float] = time.monotonic):
        self._total = RateLimiter(total, 86400, clock)
        self._per_client = RateLimiter(per_client, 86400, clock)
        self._lock = threading.Lock()  # searches run in threads, and RateLimiter is not thread-safe

    def allow(self, client: str) -> bool:
        with self._lock:
            return self._per_client.allow(client) and self._total.allow("everyone")


class RateLimiter:
    """Allows `limit` calls per client in a sliding window. In memory, so run a single worker."""

    def __init__(self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._calls: dict[str, deque] = defaultdict(deque)

    def allow(self, client: str) -> bool:
        now = self.clock()
        for known in list(self._calls):
            calls = self._calls[known]
            while calls and calls[0] <= now - self.window:
                calls.popleft()
            if not calls:
                del self._calls[known]
        if len(self._calls[client]) >= self.limit:
            return False
        self._calls[client].append(now)
        return True
