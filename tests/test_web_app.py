"""FastAPI route tests. Bulk routes use a temp DB; IRIS routes are tested without launching a browser."""
import io
import threading

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
from app import iris_worker
from app.main import app
from iris_bot import column_selector as cols


TEST_PASSWORD = "test-password-123456"


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Throwaway DB so tests never touch real history; a known password so the auth gate can be passed.
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "web_test.db")
    monkeypatch.setattr(config, "APP_PASSWORD", TEST_PASSWORD)
    c = TestClient(app)                 # the test peer is not loopback, so it must sign in
    assert c.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 200
    return c


def test_unauthenticated_requests_are_refused(monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", TEST_PASSWORD)
    anon = TestClient(app)
    assert anon.get("/api/datasets").status_code == 401
    assert anon.get("/api/iris/status").status_code == 401
    assert anon.post("/api/bulk/verify", json={"session_id": "x", "column": "y"}).status_code == 401
    # wrong password does not authenticate
    assert anon.post("/api/login", json={"password": "nope"}).status_code == 401


def test_remote_access_off_without_password(monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", "")      # not configured
    anon = TestClient(app)
    assert anon.get("/api/datasets").status_code == 401
    assert anon.post("/api/login", json={"password": "anything"}).status_code == 403


def test_login_flood_returns_429_but_a_correct_password_still_works(monkeypatch):
    import app.main as appmain
    from services.access import Throttle
    monkeypatch.setattr(config, "APP_PASSWORD", TEST_PASSWORD)
    # high per-device cap so only the GLOBAL flood signal is exercised here
    monkeypatch.setattr(appmain, "_throttle", Throttle(max_failures=100, lockout=60, global_max=2))
    c = TestClient(app)
    assert c.post("/api/login", json={"password": "wrong"}).status_code == 401   # 1st wrong
    assert c.post("/api/login", json={"password": "wrong"}).status_code == 429   # flood tripped -> fast reject
    # the correct password is NOT denied by the global flood (no operator DoS)
    assert c.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 200


def test_login_fails_closed_for_a_locked_device(monkeypatch):
    # TestClient's peer is a distinct (non-loopback) key, so the device is locked fail-closed after its budget.
    import app.main as appmain
    from services.access import Throttle
    monkeypatch.setattr(config, "APP_PASSWORD", TEST_PASSWORD)
    monkeypatch.setattr(appmain, "_throttle", Throttle(max_failures=2, lockout=60, global_max=100))
    c = TestClient(app)
    assert c.post("/api/login", json={"password": "wrong"}).status_code == 401   # 1st wrong
    assert c.post("/api/login", json={"password": "wrong"}).status_code == 429   # 2nd trips the device lock
    # fail-closed: even the correct password is refused from this locked device (operator uses another path)
    assert c.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 429


def test_logout_revokes_the_session(monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", TEST_PASSWORD)
    c = TestClient(app)
    assert c.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 200
    assert c.get("/api/datasets").status_code == 200       # signed in
    assert c.post("/api/logout").status_code == 200
    assert c.get("/api/datasets").status_code == 401       # token no longer valid server-side


def _csv(text: str) -> dict:
    return {"file": ("clients.csv", io.BytesIO(text.encode()), "text/csv")}


def _xlsx(df: pd.DataFrame) -> dict:
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    buf.seek(0)
    return {"file": ("clients.xlsx", buf, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}


# ---------------- bulk tab ----------------

def test_bulk_upload_detects_column(client):
    r = client.post("/api/bulk/upload", files=_csv("Name,Tax No\nA,0900005\nB,9100000000021\n"))
    assert r.status_code == 200
    d = r.json()
    assert d["rows"] == 2 and d["detected"] == "Tax No"
    assert any(c["name"] == "Tax No" for c in d["columns"])
    assert d["preview"][0]["Tax No"] == "0900005"  # leading zero kept


def test_bulk_verify_and_export(client):
    sid = client.post("/api/bulk/upload", files=_csv("ntn\n0900005\n9100000000021\nbad\n")).json()["session_id"]
    r = client.post("/api/bulk/verify", json={"session_id": sid, "column": "ntn",
                                              "income_tax": True, "sales_tax": True, "profile": True,
                                              "mode": "Verify all records"})
    assert r.status_code == 200
    d = r.json()
    assert d["stats"]["Total uploaded records"] == 3
    assert "Income Tax ATL Status" in d["columns"] and len(d["rows"]) == 3
    # no datasets loaded in the temp DB -> statuses are Unknown, never a false Inactive
    assert all(row["Income Tax ATL Status"] in ("Unknown", "Not Found") for row in d["rows"])

    xlsx = client.get(f"/api/bulk/export.xlsx?session_id={sid}")
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"  # xlsx is a zip
    csv = client.get(f"/api/bulk/export.csv?session_id={sid}")
    assert csv.status_code == 200 and b"NTN / CNIC" in csv.content


def test_bulk_verify_requires_upload(client):
    assert client.post("/api/bulk/verify", json={"session_id": "nope", "column": "x"}).status_code == 404


def test_bulk_upload_rejects_bad_type(client):
    r = client.post("/api/bulk/upload", files={"file": ("x.pdf", io.BytesIO(b"%PDF"), "application/pdf")})
    assert r.status_code == 400


# ---------------- iris tab (no browser) ----------------

def test_iris_upload_returns_columns_and_preview(client):
    df = pd.DataFrame({"Vendor_NTN": ["1730112", "", "0000000"],
                       "Owner_CNIC": ["", "37405-1234567-1", ""],
                       "Invoice_Date": ["15/03/2026", "01/07/2025", "x"]})
    r = client.post("/api/iris/upload", files=_xlsx(df))
    assert r.status_code == 200
    d = r.json()
    assert d["columns"] == ["Vendor_NTN", "Owner_CNIC", "Invoice_Date"]
    assert d["rows"] == 3 and len(d["preview"]) == 3


def test_iris_start_validates_input(client):
    sid = client.post("/api/iris/upload", files=_xlsx(pd.DataFrame({"NTN": ["1730112"], "D": ["15/03/2026"]}))).json()["session_id"]
    # no id columns
    assert client.post("/api/iris/start", json={"session_id": sid, "id_cols": []}).status_code == 400
    # neither date column nor fixed date
    assert client.post("/api/iris/start", json={"session_id": sid, "id_cols": ["NTN"]}).status_code == 400
    # bad fixed date
    r = client.post("/api/iris/start", json={"session_id": sid, "id_cols": ["NTN"], "fixed_date": "nope"})
    assert r.status_code == 400
    # unknown session
    assert client.post("/api/iris/start", json={"session_id": "x", "id_cols": ["NTN"], "fixed_date": "15/03/2026"}).status_code == 404


def test_iris_status_idle_and_captcha_404(client):
    # a fresh module may already hold a finished job from another test run; just assert shapes
    s = client.get("/api/iris/status").json()
    assert "state" in s
    # captcha image 404s when nothing is pending
    assert client.get("/api/iris/captcha").status_code in (404,)


# ---------------- worker captcha handoff (no browser) ----------------

def test_await_captcha_solution_blocks_until_submitted():
    sel = cols.Selection(id_columns=["NTN"], fixed_date="2026-03-15")
    job = iris_worker.IrisJob(input_name="x", input_path=None, out_path=None, selection=sel, input_columns=["NTN"])
    out = {}

    def worker():
        out["answer"] = job.await_captcha_solution(b"PNGDATA", attempt=1)

    t = threading.Thread(target=worker)
    t.start()
    # worker should now be parked, exposing the image and marking pending
    for _ in range(50):
        if job.snapshot()["captcha_pending"]:
            break
    assert job.snapshot()["captcha_pending"] and job.captcha_image() == b"PNGDATA"
    assert job.submit_captcha("123 456")       # digits with a space
    t.join(timeout=3)
    assert out["answer"] == "123456"           # non-digits stripped
    assert not job.snapshot()["captcha_pending"]


def test_await_captcha_solution_skip_and_stop():
    sel = cols.Selection(id_columns=["NTN"], fixed_date="2026-03-15")
    job = iris_worker.IrisJob(input_name="x", input_path=None, out_path=None, selection=sel, input_columns=["NTN"])
    out = {}
    t = threading.Thread(target=lambda: out.update(a=job.await_captcha_solution(b"X", 1)))
    t.start()
    while not job.snapshot()["captcha_pending"]:
        pass
    job.submit_captcha(iris_worker.CAPTCHA_SKIP)
    t.join(timeout=3)
    assert out["a"] == iris_worker.CAPTCHA_SKIP
