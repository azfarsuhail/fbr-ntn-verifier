"""Network failure handling, resume, dataset caching and corrupted-file handling (no real network calls)."""
import pytest
import requests

from conftest import write_st_atl
from database import repository as repo
from database.models import DatasetType
from services import dataset_manager
from services.fbr_client import FbrClient, FbrSourceError, pakistan_date

URL = "https://example.invalid/ATL_ST.xlsx"
LM = "Sun, 06 Dec 2026 20:01:08 GMT"


class FakeResponse:
    def __init__(self, status=200, headers=None, body=b"", fail_after=None):
        self.status_code, self.headers, self.body, self.fail_after, self.url = status, headers or {}, body, fail_after, URL

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, n):
        sent = 0
        for i in range(0, len(self.body), 4):
            if self.fail_after is not None and sent >= self.fail_after:
                raise requests.ConnectionError("server closed abruptly")
            yield self.body[i:i + 4]
            sent += 4

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeSession:
    """Serves `body`; the first GET drops the connection part-way, later GETs honour Range."""
    def __init__(self, body, html=False, down=False):
        self.body, self.html, self.down, self.headers, self.gets = body, html, down, {}, 0

    def head(self, url, **kw):
        if self.down:
            raise requests.ConnectionError("no route to host")
        ctype = "text/html" if self.html else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return FakeResponse(200, {"Content-Length": str(len(self.body)), "Last-Modified": LM, "Content-Type": ctype})

    def get(self, url, headers=None, **kw):
        self.gets += 1
        start = int(headers["Range"].split("=")[1].rstrip("-")) if headers and "Range" in headers else 0
        status = 206 if start else 200
        return FakeResponse(status, {"Content-Range": f"bytes {start}-/{len(self.body)}"}, self.body[start:],
                            fail_after=8 if self.gets == 1 else None)


def test_network_failure_raises_clear_error():
    client = FbrClient(FakeSession(b"", down=True), retries=2, delay=0)
    with pytest.raises(FbrSourceError, match="Could not reach"):
        client.head(URL)


def test_html_instead_of_dataset_is_rejected():
    client = FbrClient(FakeSession(b"x", html=True), retries=1, delay=0)
    with pytest.raises(FbrSourceError, match="web page"):
        client.head(URL)


def test_download_resumes_after_drop(tmp_path):
    body = bytes(range(40))
    session = FakeSession(body)
    out = FbrClient(session, retries=3, delay=0).download(URL, tmp_path / "f.xlsx", expected_size=len(body))
    assert out.read_bytes() == body and session.gets == 2


def test_dataset_caching(conn, tmp_path, monkeypatch):
    monkeypatch.setitem(dataset_manager.SOURCES[DatasetType.SALES_TAX_ATL], "url", URL)
    body = write_st_atl(tmp_path / "src.xlsx").read_bytes()
    session = FakeSession(body)
    client = FbrClient(session, retries=3, delay=0)

    first = dataset_manager.refresh(conn, DatasetType.SALES_TAX_ATL, client)
    assert first.imported
    ds = repo.active_dataset(conn, DatasetType.SALES_TAX_ATL)
    assert ds["effective_date"] == "2026-12-07" and ds["checksum"] and ds["record_count"] == 4
    gets = session.gets

    second = dataset_manager.refresh(conn, DatasetType.SALES_TAX_ATL, client)
    assert "up to date" in second.message and session.gets == gets  # no re-download

    forced = dataset_manager.refresh(conn, DatasetType.SALES_TAX_ATL, client, force=True)
    assert forced.imported and session.gets == gets  # re-imported from the cached file, not re-downloaded


def test_corrupted_dataset_keeps_previous_active(loaded):
    before = repo.active_dataset(loaded, DatasetType.SALES_TAX_ATL)["id"]
    with pytest.raises(dataset_manager.DatasetError):
        dataset_manager.import_manual(loaded, DatasetType.SALES_TAX_ATL, "bad.xlsx", b"garbage", "2026-12-08")
    assert repo.active_dataset(loaded, DatasetType.SALES_TAX_ATL)["id"] == before
    assert loaded.execute("SELECT COUNT(*) FROM atl_entries WHERE dataset_type='sales_tax_atl'").fetchone()[0] == 4


def test_pakistan_date():
    assert pakistan_date("Thu, 10 Dec 2026 20:32:20 GMT") == "2026-12-11"
