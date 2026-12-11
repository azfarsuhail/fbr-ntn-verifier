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


def client_id(headers) -> str:
    return _get(headers, "Cf-Connecting-Ip") or _get(headers, "X-Forwarded-For").split(",")[0].strip() or "unknown"


def password_usable(password: str | None) -> bool:
    return bool(password) and len(password) >= MIN_PASSWORD_LENGTH


class Throttle:
    """Locks a client out after repeated wrong passwords. Kept server-wide so reloading the page doesn't reset it."""

    def __init__(self, max_failures: int = MAX_FAILURES, lockout: float = LOCKOUT_SECONDS):
        self.max_failures, self.lockout = max_failures, lockout
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def locked(self, client: str) -> bool:
        with self._lock:
            recent = [t for t in self._failures.get(client, []) if time.time() - t < self.lockout]
            self._failures[client] = recent
            return len(recent) >= self.max_failures

    def check(self, client: str, given: str, expected: str) -> bool:
        if self.locked(client):
            return False
        ok = hmac.compare_digest(given.encode(), expected.encode())
        if ok:
            with self._lock:
                self._failures.pop(client, None)
        else:
            with self._lock:
                self._failures.setdefault(client, []).append(time.time())
        return ok
