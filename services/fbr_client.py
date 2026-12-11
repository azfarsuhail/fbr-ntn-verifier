"""HTTP access to the public FBR ATL downloads. No scraping, no CAPTCHA handling, no per-taxpayer requests."""
import logging
import os
import time
from dataclasses import dataclass
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

import config

log = logging.getLogger(__name__)


class FbrSourceError(Exception):
    """The official source could not be reached, or returned something that is not a dataset."""


@dataclass
class RemoteInfo:
    url: str
    last_modified: str | None
    size: int | None
    content_type: str


class FbrClient:
    def __init__(self, session: requests.Session | None = None, retries: int = config.HTTP_MAX_RETRIES,
                 delay: float = config.HTTP_RETRY_DELAY):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = config.USER_AGENT
        self.retries, self.delay = retries, delay

    def head(self, url: str) -> RemoteInfo:
        last_error = None
        for attempt in range(1, min(self.retries, 5) + 1):
            try:
                r = self.session.head(url, allow_redirects=True, timeout=config.HTTP_TIMEOUT)
                r.raise_for_status()
                info = RemoteInfo(r.url, r.headers.get("Last-Modified"),
                                  int(r.headers["Content-Length"]) if "Content-Length" in r.headers else None,
                                  r.headers.get("Content-Type", ""))
                _reject_html(info.content_type, url)
                return info
            except FbrSourceError:
                raise
            except requests.RequestException as e:
                last_error = e
                log.warning("HEAD %s failed (attempt %d): %s", url, attempt, e)
                time.sleep(self.delay * attempt)
        raise FbrSourceError(f"Could not reach {url}: {last_error}")

    def download(self, url: str, dest: Path, expected_size: int | None = None, progress=None) -> Path:
        """Download with resume. FBR's server often drops long transfers, so a dropped connection resumes
        from the bytes already on disk (HTTP Range) after a polite, growing delay."""
        part = dest.with_suffix(dest.suffix + ".part")
        last_error = None
        for attempt in range(1, self.retries + 1):
            have = part.stat().st_size if part.exists() else 0
            if expected_size and have >= expected_size:
                break
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                with self.session.get(url, headers=headers, stream=True, timeout=config.HTTP_TIMEOUT) as r:
                    if r.status_code == 416:  # nothing left to fetch
                        break
                    r.raise_for_status()
                    _reject_html(r.headers.get("Content-Type", ""), url)
                    total = expected_size or _total_size(r, have)
                    with open(part, "ab" if r.status_code == 206 else "wb") as f:
                        if r.status_code != 206:
                            have = 0
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                            have += len(chunk)
                            if progress and total:
                                progress(min(have / total, 1.0), f"Downloading {have / 1e6:.0f} / {total / 1e6:.0f} MB")
                if not expected_size or have >= expected_size:
                    break
            except FbrSourceError:
                raise
            except (requests.RequestException, OSError) as e:
                last_error = e
                log.warning("Download interrupted at %d bytes (attempt %d): %s", have, attempt, e)
                time.sleep(min(self.delay * attempt, 30))
        else:
            raise FbrSourceError(f"Download of {url} failed after {self.retries} attempts: {last_error}")
        if expected_size and part.stat().st_size != expected_size:
            raise FbrSourceError(f"Downloaded size {part.stat().st_size} does not match expected {expected_size}")
        os.replace(part, dest)
        return dest


def _reject_html(content_type: str, url: str) -> None:
    if "html" in content_type.lower():
        raise FbrSourceError(f"{url} returned a web page instead of a dataset; FBR may have moved the file. "
                             f"Download it manually from {config.ATL_DOWNLOAD_PAGE} and import it.")


def _total_size(r: requests.Response, have: int) -> int | None:
    if cr := r.headers.get("Content-Range"):
        return int(cr.split("/")[-1]) if cr.split("/")[-1].isdigit() else None
    if cl := r.headers.get("Content-Length"):
        return int(cl) + (have if r.status_code == 206 else 0)
    return None


def pakistan_date(http_date: str | None) -> str | None:
    """Last-Modified (GMT) -> date in Pakistan time (UTC+5, no DST), matching FBR's 'Updated on' label."""
    if not http_date:
        return None
    return (parsedate_to_datetime(http_date) + timedelta(hours=5)).date().isoformat()
