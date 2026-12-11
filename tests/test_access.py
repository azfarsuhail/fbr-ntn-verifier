from services.access import Throttle, client_id, is_local, password_usable


def test_direct_local_browser_is_local():
    assert is_local({"Host": "127.0.0.1:8501"})
    assert is_local({"host": "localhost:8501"})


def test_tunnel_and_proxies_are_remote():
    assert not is_local({"Host": "abc.trycloudflare.com", "Cf-Ray": "x", "Cf-Connecting-Ip": "1.2.3.4"})
    # cloudflared configured to rewrite Host to localhost still adds Cloudflare headers
    assert not is_local({"Host": "127.0.0.1:8501", "Cf-Ray": "x"})
    assert not is_local({"Host": "localhost:8501", "X-Forwarded-For": "1.2.3.4"})
    # DNS rebinding: attacker's hostname pointing at 127.0.0.1
    assert not is_local({"Host": "evil.example:8501"})
    assert not is_local({})


def test_client_id():
    assert client_id({"Cf-Connecting-Ip": "1.2.3.4"}) == "1.2.3.4"
    assert client_id({"X-Forwarded-For": "5.6.7.8, 10.0.0.1"}) == "5.6.7.8"


def test_password_rules():
    assert not password_usable(None) and not password_usable("short")
    assert password_usable("correct horse battery")


def test_throttle_locks_out_after_failures():
    t = Throttle(max_failures=3, lockout=60)
    assert not t.check("ip", "wrong", "secret-password!")
    assert not t.check("ip", "wrong", "secret-password!")
    assert t.check("ip", "secret-password!", "secret-password!")  # success resets the count
    for _ in range(3):
        t.check("ip", "wrong", "secret-password!")
    assert t.locked("ip")
    assert not t.check("ip", "secret-password!", "secret-password!")  # even the right password while locked
    assert not t.locked("other-ip")
