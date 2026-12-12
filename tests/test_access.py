from services.access import Throttle, client_id, is_local, password_usable


def test_direct_local_browser_is_local():
    assert is_local({"Host": "127.0.0.1:8501"}, None)
    assert is_local({"host": "localhost:8501"}, "127.0.0.1")
    assert is_local({"Host": "[::1]:8501"}, "::1")


def test_lan_peer_is_remote_even_with_spoofed_local_host():
    # app accidentally bound to 0.0.0.0: a LAN machine sends Host: localhost and no proxy headers
    assert not is_local({"Host": "localhost:8501"}, "192.168.1.50")
    assert not is_local({"Host": "127.0.0.1:8501"}, "203.0.113.7")


def test_tunnel_and_proxies_are_remote():
    # cloudflared connects from 127.0.0.1, so the proxy headers are what mark it remote
    assert not is_local({"Host": "abc.trycloudflare.com", "Cf-Ray": "x", "Cf-Connecting-Ip": "1.2.3.4"}, None)
    # cloudflared configured to rewrite Host to localhost still adds Cloudflare headers
    assert not is_local({"Host": "127.0.0.1:8501", "Cf-Ray": "x"}, None)
    assert not is_local({"Host": "localhost:8501", "X-Forwarded-For": "1.2.3.4"}, None)
    # DNS rebinding: attacker's hostname pointing at 127.0.0.1
    assert not is_local({"Host": "evil.example:8501"}, None)
    assert not is_local({}, None)


def test_client_id():
    assert client_id({"Cf-Connecting-Ip": "1.2.3.4"}) == "1.2.3.4"
    assert client_id({"X-Forwarded-For": "5.6.7.8, 10.0.0.1"}) == "5.6.7.8"


def test_password_rules():
    assert not password_usable(None) and not password_usable("short")
    assert password_usable("correct horse battery")


def test_throttle_flags_locked_but_never_blocks_a_correct_password():
    t = Throttle(max_failures=3, lockout=60)
    assert not t.check("ip", "wrong", "secret-password!")
    assert not t.check("ip", "wrong", "secret-password!")
    assert t.check("ip", "secret-password!", "secret-password!")  # success resets the count
    assert not t.locked("ip")
    for _ in range(3):
        t.check("ip", "wrong", "secret-password!")
    assert t.locked("ip")                                          # advisory signal set
    # the correct password is STILL accepted while locked (no DoS; locked only flags wrong guesses)
    assert t.check("ip", "secret-password!", "secret-password!")
    assert not t.locked("ip")                                      # accepting cleared the failures
    assert not t.locked("other-ip")


def test_throttle_key_trusts_a_forwarded_header_only_when_the_proxy_is_declared():
    from services.access import throttle_key
    # direct LAN client: the socket peer is authoritative, forged headers are ignored
    assert throttle_key("192.168.1.50", {"X-Forwarded-For": "1.1.1.1"}) == "192.168.1.50"
    assert throttle_key("203.0.113.7", {"Cf-Connecting-Ip": "9.9.9.9", "Cf-Ray": "x"}) == "203.0.113.7"
    # Cf-Ray alone does NOT earn trust (any client can set it); only with FBR_BEHIND_CLOUDFLARE
    assert throttle_key(None, {"Cf-Ray": "abc", "Cf-Connecting-Ip": "203.0.113.7"}) == "local"
    assert throttle_key(None, {"Cf-Ray": "abc", "Cf-Connecting-Ip": "203.0.113.7"}, trust_cf=True) == "203.0.113.7"
    # without Cf-Ray, Cf-Connecting-Ip is never trusted even when behind Cloudflare
    assert throttle_key("127.0.0.1", {"Cf-Connecting-Ip": "203.0.113.7"}, trust_cf=True) == "127.0.0.1"
    assert throttle_key(None, {}) == "local"
    # X-Forwarded-For is trusted from a loopback peer only when the operator opts in (FBR_TRUSTED_PROXY)
    assert throttle_key("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"}) == "127.0.0.1"
    assert throttle_key("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"}, trust_xff=True) == "203.0.113.7"
    assert throttle_key("192.168.1.9", {"X-Forwarded-For": "1.1.1.1"}, trust_xff=True) == "192.168.1.9"


def test_global_cap_signals_flood_but_never_blocks_a_correct_password():
    t = Throttle(max_failures=3, lockout=60, global_max=5)
    for i in range(5):                       # five clients each guess wrong once -> flood signal trips
        assert not t.check(f"ip-{i}", "wrong", "secret-password!")
    assert t.globally_locked()
    # the global flood must NOT lock out valid credentials (that would be a DoS)
    assert not t.locked("fresh-ip")
    assert t.check("fresh-ip", "secret-password!", "secret-password!")   # correct password still accepted
    assert not t.check("other-ip", "wrong", "secret-password!")          # wrong guesses still rejected


def test_client_key_distinct_flag():
    from services.access import client_key
    assert client_key("192.168.1.9", {}) == ("192.168.1.9", True)             # direct peer: distinct
    assert client_key(None, {"Cf-Ray": "r", "Cf-Connecting-Ip": "203.0.113.7"}) == ("local", False)  # Cf not declared
    assert client_key(None, {"Cf-Ray": "r", "Cf-Connecting-Ip": "203.0.113.7"}, trust_cf=True) == ("203.0.113.7", True)
    assert client_key("127.0.0.1", {}) == ("127.0.0.1", False)                # loopback, no proxy proof: shared
    assert client_key("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"}) == ("127.0.0.1", False)
    assert client_key("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"}, trust_xff=True) == ("203.0.113.7", True)


def test_backoff_grows_with_failures_and_is_zero_on_a_clean_key():
    t = Throttle(max_failures=10, lockout=60, base_delay=0.5, max_delay=2.0)
    assert t.backoff("k") == 0.0                      # clean key: no delay for a legitimate first attempt
    t.check("k", "wrong", "pw"); assert t.backoff("k") == 0.5
    t.check("k", "wrong", "pw"); assert t.backoff("k") == 1.0
    for _ in range(10):
        t.check("k", "wrong", "pw")
    assert t.backoff("k") == 2.0                      # capped at max_delay
    # an active global flood imposes at least base_delay even on a fresh key, but still only a delay
    t2 = Throttle(global_max=1, base_delay=0.3)
    t2.check("x", "wrong", "pw")
    assert t2.globally_locked() and t2.backoff("fresh-key") == 0.3
