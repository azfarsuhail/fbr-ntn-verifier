"""Who may use the app. Local browser: always. Anything else (Cloudflare Tunnel, other proxies, DNS rebinding):
only after entering FBR_APP_PASSWORD; with no password configured, remote access is refused outright."""
import hmac
import threading
import time

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
LOOPBACK_PEERS = {None, "127.0.0.1", "::1"}  # Streamlit reports a loopback peer as None
# Any of these means the request came through a proxy or tunnel, whatever the Host header says.
PROXY_HEADERS = ("Cf-Ray", "Cf-Connecting-Ip", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Forwarded")
MIN_PASSWORD_LENGTH = 12
MAX_FAILURES, LOCKOUT_SECONDS = 10, 15 * 60


def _get(headers, name: str) -> str:
    for k, v in (headers or {}).items():
        if k.lower() == name.lower():
            return v or ""
    return ""


def is_local(headers, peer_ip: str | None) -> bool:
    """Local only if all three hold: the socket peer is loopback (not spoofable by headers; catches LAN access if
    the app is ever bound to 0.0.0.0), the Host is a local name (catches DNS rebinding), and no proxy added its
    headers (catches cloudflared, which itself connects from 127.0.0.1)."""
    if peer_ip not in LOOPBACK_PEERS:
        return False
    host = _get(headers, "Host").lower()
    host = host[: host.find("]") + 1] if host.startswith("[") else host.split(":")[0]  # drop the port
    return host in LOCAL_HOSTS and not any(_get(headers, h) for h in PROXY_HEADERS)


GLOBAL_MAX_FAILURES = 50  # across all clients in one lockout window: blunts a distributed/spoofed guessing flood


def client_id(headers) -> str:
    """Best-effort label for logging only. Not safe as a throttle key: these headers are client-settable."""
    return _get(headers, "Cf-Connecting-Ip") or _get(headers, "X-Forwarded-For").split(",")[0].strip() or "unknown"


def client_key(peer_ip: str | None, headers, trust_xff: bool = False, trust_cf: bool = False) -> tuple[str, bool]:
    """Return (key, distinct). The key is a rate-limit key the caller cannot forge; distinct is True when it
    identifies a single client. The socket peer is authoritative. A forwarded client IP is trusted only from a
    loopback peer and only when the operator has declared the proxy: trust_cf (FBR_BEHIND_CLOUDFLARE) trusts
    Cf-Connecting-Ip, and trust_xff (FBR_TRUSTED_PROXY) trusts X-Forwarded-For. Without such a flag no
    forwarded header is trusted, even Cf-Ray, because any client can set those headers; clients behind an
    undeclared loopback proxy then collapse to one shared bucket (distinct False)."""
    if peer_ip not in LOOPBACK_PEERS:
        return peer_ip, True                      # a direct socket peer is one client
    if trust_cf and _get(headers, "Cf-Ray"):      # only when the app is actually deployed behind Cloudflare
        cf = _get(headers, "Cf-Connecting-Ip").strip()
        if cf:
            return cf, True
    if trust_xff:
        xff = _get(headers, "X-Forwarded-For").split(",")[0].strip()
        if xff:
            return xff, True
    return (peer_ip or "local"), False            # cannot tell clients apart: shared bucket


def throttle_key(peer_ip: str | None, headers, trust_xff: bool = False, trust_cf: bool = False) -> str:
    return client_key(peer_ip, headers, trust_xff, trust_cf)[0]


def password_usable(password: str | None) -> bool:
    return bool(password) and len(password) >= MIN_PASSWORD_LENGTH


class Throttle:
    """Locks a client out after repeated wrong passwords, plus a global cap so spoofed keys can't flood forever.
    Kept server-wide so reloading the page doesn't reset it."""

    def __init__(self, max_failures: int = MAX_FAILURES, lockout: float = LOCKOUT_SECONDS,
                 global_max: int = GLOBAL_MAX_FAILURES, base_delay: float = 0.5, max_delay: float = 3.0):
        self.max_failures, self.lockout, self.global_max = max_failures, lockout, global_max
        self.base_delay, self.max_delay = base_delay, max_delay
        self._failures: dict[str, list[float]] = {}
        self._global: list[float] = []
        self._lock = threading.Lock()

    def _recent(self, times: list[float]) -> list[float]:
        cutoff = time.time() - self.lockout
        return [t for t in times if t > cutoff]

    def recent_failures(self, client: str) -> int:
        with self._lock:
            recent = self._recent(self._failures.get(client, []))
            self._failures[client] = recent
            return len(recent)

    def backoff(self, client: str) -> float:
        """Seconds to wait before verifying, growing with this key's recent failures (0 for a clean key).
        A result-independent cost that slows guessing; the caller awaits it without blocking a thread, and it
        delays rather than denies, so a correct password is never rejected because of it."""
        delay = min(self.max_delay, self.base_delay * self.recent_failures(client))
        if self.globally_locked():
            delay = max(delay, self.base_delay)
        return delay

    def globally_locked(self) -> bool:
        """A flood signal only. Callers use it to SLOW wrong guesses, never to reject a correct password,
        so one shared counter can't deny valid credentials to everyone (that would be a DoS)."""
        with self._lock:
            self._global = self._recent(self._global)
            return len(self._global) >= self.global_max

    def locked(self, client: str) -> bool:
        """Advisory signal: has this key exceeded its recent-failure budget? Used only to choose the response
        to a WRONG guess (429 vs 401). It never blocks a correct password, so a shared/collapsed key (e.g. all
        clients behind one proxy) can't be used to lock a legitimate user out."""
        with self._lock:
            recent = self._recent(self._failures.get(client, []))
            self._failures[client] = recent
            return len(recent) >= self.max_failures

    def check(self, client: str, given: str, expected: str) -> bool:
        """Always verifies. A correct password is accepted and clears this key's failures; a wrong guess is
        counted per-client and globally. Neither the per-client nor the global counter can reject a correct
        password, so the throttle can never deny valid credentials (no DoS)."""
        ok = hmac.compare_digest(given.encode(), expected.encode())
        with self._lock:
            if ok:
                self._failures.pop(client, None)
            else:
                self._failures.setdefault(client, []).append(time.time())
                self._global.append(time.time())
        return ok
