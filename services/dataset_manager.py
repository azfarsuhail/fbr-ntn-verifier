"""Download, cache, parse and import the official FBR ATL datasets."""
import csv
import hashlib
import io
import logging
import re
import shutil
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import openpyxl

import config
from database import repository as repo
from database.models import AtlEntry, DatasetType
from processors import income_tax_atl, sales_tax_atl
from services.fbr_client import FbrClient, FbrSourceError, pakistan_date

log = logging.getLogger(__name__)
Progress = Callable[[float | None, str], None]

SOURCES = {
    DatasetType.INCOME_TAX_ATL: dict(url=config.ATL_INCOME_URL, dir=config.ATL_INCOME_DIR, prefix="ATL_IT",
                                     parser=income_tax_atl, label="FBR Income Tax ATL"),
    DatasetType.SALES_TAX_ATL: dict(url=config.ATL_SALES_URL, dir=config.ATL_SALES_DIR, prefix="ATL_ST",
                                    parser=sales_tax_atl, label="FBR Sales Tax ATL"),
}


class DatasetError(Exception):
    pass


@dataclass
class RefreshResult:
    dataset_type: DatasetType
    message: str
    dataset_id: int | None = None
    imported: bool = False


def _noop(_f, _m):
    pass


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def refresh(conn, dataset_type: DatasetType, client: FbrClient | None = None, progress: Progress = _noop,
            force: bool = False) -> RefreshResult:
    """Fetch the official list only if FBR published a newer one than the cached copy."""
    src = SOURCES[dataset_type]
    client = client or FbrClient()
    progress(None, f"Checking {src['label']} on FBR...")
    info = client.head(src["url"])
    current = repo.active_dataset(conn, dataset_type)
    log.info("%s on FBR: Last-Modified %s, %s bytes", src["label"], info.last_modified, info.size)
    if (not force and current and current["source_url"] == src["url"]
            and current["remote_last_modified"] == info.last_modified and current["remote_size"] == info.size):
        log.info("%s is up to date; nothing downloaded", src["label"])
        return RefreshResult(dataset_type, f"{src['label']} is up to date (published {current['effective_date']}).",
                             current["id"])

    effective = pakistan_date(info.last_modified) or date.today().isoformat()
    dest = src["dir"] / f"{src['prefix']}_{effective}.xlsx"
    if not (dest.exists() and info.size and dest.stat().st_size == info.size):  # same publication already on disk
        log.info("Downloading %s to %s", src["url"], dest.name)
        client.download(src["url"], dest, expected_size=info.size, progress=progress)
    else:
        log.info("Using cached %s", dest.name)
    checksum = sha256(dest)
    if current and current["checksum"] == checksum and not force:
        repo.touch_dataset(conn, current["id"], info.last_modified, info.size)
        log.info("%s unchanged (same SHA-256)", src["label"])
        return RefreshResult(dataset_type, f"{src['label']} unchanged (same checksum).", current["id"])
    return _import(conn, dataset_type, dest, src["url"], effective, checksum, info.last_modified, info.size, progress)


def import_manual(conn, dataset_type: DatasetType, uploaded_name: str, data: bytes, effective_date: str,
                  progress: Progress = _noop) -> RefreshResult:
    """Import an official ATL file the user downloaded themselves (e.g. from IRIS after solving its CAPTCHA)."""
    src = SOURCES[dataset_type]
    suffix = Path(uploaded_name).suffix.lower()
    if suffix not in (".xlsx", ".csv", ".zip"):
        raise DatasetError(f"Unsupported dataset format {suffix}: use the official .xlsx, .csv or .zip file")
    dest = src["dir"] / f"{src['prefix']}_{effective_date}_manual{suffix}"
    dest.write_bytes(data)
    log.info("Manual import of %s as %s (published %s, %d bytes)", uploaded_name, src["label"], effective_date, len(data))
    checksum = sha256(dest)
    current = repo.active_dataset(conn, dataset_type)
    if current and current["checksum"] == checksum:
        return RefreshResult(dataset_type, f"This file is already the active {src['label']}.", current["id"])
    return _import(conn, dataset_type, dest, f"manual import: {uploaded_name}", effective_date, checksum,
                   None, len(data), progress)


def _import(conn, dataset_type, path, source_url, effective, checksum, last_modified, size, progress) -> RefreshResult:
    src = SOURCES[dataset_type]
    dataset_id = repo.create_dataset(conn, dataset_type, source_url, effective, checksum, path, last_modified, size)
    log.info("Parsing %s into the local index (dataset #%d)", path.name, dataset_id)
    try:
        count = repo.replace_atl_entries(conn, dataset_id, dataset_type, parse_entries(dataset_type, path, progress))
        if count == 0:
            raise DatasetError("No NTN/CNIC records found in the file")
    except Exception as e:
        repo.fail_dataset(conn, dataset_id, str(e))
        log.exception("Import of %s failed", path.name)
        raise DatasetError(f"Could not import {path.name}: {e}") from e
    _remove_old_files(src["dir"], keep=path)
    log.info("Imported %s: %d identifiers", path.name, count)
    return RefreshResult(dataset_type, f"Imported {src['label']} published {effective}: {count:,} identifiers.",
                         dataset_id, True)


def _remove_old_files(folder: Path, keep: Path) -> None:
    # ponytail: keeps only the active file on disk (the IT list is ~170 MB); metadata of old ones stays in SQLite.
    for f in folder.iterdir():
        if f.is_file() and f != keep and not f.name.startswith("."):
            f.unlink(missing_ok=True)


def parse_entries(dataset_type: DatasetType, path: Path, progress: Progress = _noop) -> Iterator[AtlEntry]:
    parser = SOURCES[dataset_type]["parser"]
    for row in iter_rows(path, parser.REQUIRED_COLUMNS, progress):
        yield from parser.entries_from_row(row)


def _norm_header(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def iter_rows(path: Path, required: set[str], progress: Progress = _noop) -> Iterator[dict]:
    """Yield each data row as {NORMALIZED_HEADER: text}. Every sheet's own header row is detected."""
    suffix = path.suffix.lower()
    if suffix == ".zip":
        yield from _iter_zip(path, required, progress)
    elif suffix == ".csv":
        yield from _iter_csv(path.read_bytes(), required)
    elif suffix == ".xlsx":
        yield from _iter_xlsx(path, required, progress)
    else:
        raise DatasetError(f"Unsupported dataset format: {suffix}")


def _iter_zip(path: Path, required, progress):
    try:
        with zipfile.ZipFile(path) as z:
            members = [m for m in z.namelist() if m.lower().endswith((".xlsx", ".csv"))]
            if not members:
                raise DatasetError("ZIP contains no .xlsx or .csv file")
            member = members[0]
            if member.lower().endswith(".csv"):
                yield from _iter_csv(z.read(member), required)
                return
            tmp = path.with_name(path.stem + "_extracted.xlsx")
            with z.open(member) as fsrc, open(tmp, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
    except zipfile.BadZipFile as e:
        raise DatasetError(f"Corrupted ZIP file: {e}") from e
    try:
        yield from _iter_xlsx(tmp, required, progress)
    finally:
        tmp.unlink(missing_ok=True)


def _iter_csv(data: bytes, required):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    reader = csv.reader(io.StringIO(text))
    header = None
    for row in reader:
        if header is None:
            h = [_norm_header(c) for c in row]
            if required <= set(h):
                header = h
            continue
        yield {k: (v.strip() if v else "") for k, v in zip(header, row)}
    if header is None:
        raise DatasetError(f"No header row with columns {sorted(required)} found")


def _iter_xlsx(path: Path, required, progress):
    # ponytail: openpyxl streaming parses the 8M-row IT list in ~3 min; python-calamine would be ~10x faster.
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:
        raise DatasetError(f"Corrupted or unreadable Excel file: {e}") from e
    found_header = False
    try:
        sheets = wb.worksheets
        for i, ws in enumerate(sheets, 1):
            progress((i - 1) / len(sheets), f"Parsing sheet {ws.title} ({i}/{len(sheets)})")
            header = None
            for row in ws.iter_rows(values_only=True):
                if header is None:
                    h = [_norm_header(c) for c in row]
                    if required <= set(h):
                        header, found_header = h, True
                    continue
                yield {k: _cell(v) for k, v in zip(header, row) if k}
        progress(1.0, "Parsing complete, saving index...")
    finally:
        wb.close()
    if not found_header:
        raise DatasetError(f"No header row with columns {sorted(required)} found: the file layout may have changed")


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()
