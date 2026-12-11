import logging

from services.app_logging import FORMAT, at_least, tail_entries


def test_tail_groups_tracebacks_and_filters_levels(tmp_path):
    log = tmp_path / "app.log"
    log.write_text(
        "2026-12-11 10:00:00 | INFO    | job | started\n"
        "2026-12-11 10:00:01 | ERROR   | job | boom\n"
        "Traceback (most recent call last):\n"
        "  File \"x.py\", line 1\n"
        "ValueError: bad\n"
        "2026-12-11 10:00:02 | WARNING | net | retry\n", encoding="utf-8")
    entries = tail_entries(log)
    assert [e.level for e in entries] == ["INFO", "ERROR", "WARNING"]
    assert entries[1].text.endswith("ValueError: bad")
    assert [e.level for e in at_least(entries, "WARNING")] == ["ERROR", "WARNING"]
    assert tail_entries(tmp_path / "missing.log") == []


def test_format_is_parseable(tmp_path):
    log = tmp_path / "app.log"
    h = logging.FileHandler(log, encoding="utf-8")
    h.setFormatter(logging.Formatter(FORMAT, "%Y-%m-%d %H:%M:%S"))
    lg = logging.getLogger("fmt-test")
    lg.addHandler(h)
    lg.warning("hello")
    h.close()
    assert tail_entries(log)[0].level == "WARNING"


def test_client_disconnect_noise_is_dropped():
    from services.app_logging import _not_client_disconnect
    try:
        raise ConnectionResetError(10054, "closed by remote host")
    except ConnectionResetError as e:
        noise = logging.LogRecord("asyncio", logging.ERROR, "", 0, "Exception in callback", None, (type(e), e, None))
    real = logging.LogRecord("asyncio", logging.ERROR, "", 0, "Task exception", None, None)
    assert not _not_client_disconnect(noise)
    assert _not_client_disconnect(real)
