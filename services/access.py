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


def throttle_key(peer_ip: str | None, headers, trust_xff: bool = False) -> str:
    """A rate-limit key the caller cannot forge. The socket peer is authoritative. A forwarded client IP is
    trusted only from a loopback peer and only when: Cloudflare's own Cf-Ray header is present (Cloudflare
    overwrites Cf-Connecting-Ip with the real client IP, so it can't be spoofed through it); or the operator
    has set FBR_TRUSTED_PROXY (trust_xff) to opt into their own reverse proxy's X-Forwarded-For. Otherwise a
    forwarded header is never trusted, so an untrusted upstream cannot forge the key."""
    if peer_ip in LOOPBACK_PEERS:
        if _get(headers, "Cf-Ray"):
            cf = _get(headers, "Cf-Connecting-Ip").strip()
            if cf:
                return cf
        if trust_xff:
            xff = _get(headers, "X-Forwarded-For").split(",")[0].strip()
            if xff:
                return xff
    return peer_ip or "local"


def password_usable(password: str | None) -> bool:
    return bool(password) and len(password) >= MIN_PASSWORD_LENGTH


class Throttle:
    """Locks a client out after repeated wrong passwords, plus a global cap so spoofed keys can't flood forever.
    Kept server-wide so reloading the page doesn't reset it."""

    def __init__(self, max_failures: int = MAX_FAILURES, lockout: float = LOCKOUT_SECONDS,
                 global_max: int = GLOBAL_MAX_FAILURES):
        self.max_failures, self.lockout, self.global_max = max_failures, lockout, global_max
        self._failures: dict[str, list[float]] = {}
        self._global: list[float] = []
        self._lock = threading.Lock()

    def _recent(self, times: list[float]) -> list[float]:
        cutoff = time.time() - self.lockout
        return [t for t in times if t > cutoff]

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
