"""The batch pipeline: normalize -> validate -> dedupe -> IT ATL -> ST ATL -> profile -> merge -> persist."""
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

import pandas as pd

from database import repository as repo
from database.models import AtlStatus, DatasetType, ProfileStatus, ResultRow
from processors import result_merger
from processors.identifier_validator import mask, normalize

log = logging.getLogger(__name__)


class Mode(StrEnum):
    ALL = "Verify all records"
    MISSING = "Verify only records missing data"
    FAILED = "Reprocess failed records"


@dataclass
class Options:
    income_tax: bool = True
    sales_tax: bool = True
    profile: bool = True
    mode: Mode = Mode.ALL


@dataclass
class RunResult:
    rows: list[ResultRow]
    job_id: int
    stats: dict = field(default_factory=dict)


def _needs_work(prev, mode: Mode) -> bool:
    if prev is None or mode == Mode.ALL:
        return True
    if mode == Mode.FAILED:
        return bool(prev["error"]) or prev["profile_status"] == ProfileStatus.FAILED
    return (AtlStatus.UNKNOWN in (prev["income_tax_atl_status"], prev["sales_tax_atl_status"])
            or not (prev["taxpayer_name"] or prev["business_name"]))


def _from_previous(pid, prev) -> ResultRow:
    return ResultRow(
        row_number=0, input_value=pid.raw, identifier=pid.normalized, identifier_type=pid.id_type,
        taxpayer_name=prev["taxpayer_name"], business_name=prev["business_name"],
        taxpayer_type=prev["taxpayer_type"], income_tax_atl_status=prev["income_tax_atl_status"],
        sales_tax_registered=prev["sales_tax_registered"], sales_tax_atl_status=prev["sales_tax_atl_status"],
        profile_status=prev["profile_status"], data_source=prev["source"], last_verified=prev["verified_at"],
        remarks="; ".join(filter(None, [pid.note, f"Reused result verified {prev['verified_at']}", prev["remarks"]])),
        is_valid=True, error=prev["error"],
    )


def run(conn, df: pd.DataFrame, column: str, filename: str, options: Options,
        progress: Callable[[int, int, dict], None] | None = None) -> RunResult:
    values = df[column].tolist()
    parsed = [normalize(v) for v in values]
    first_row: dict[str, int] = {}
    for i, p in enumerate(parsed, start=1):
        if p.valid:
            first_row.setdefault(p.normalized, i)
    unique = {p.normalized: p for p in parsed if p.valid}

    job_id = repo.create_job(conn, filename, len(values))
    log.info("Job %d started: %s, %d rows, %d valid unique, %d invalid; mode=%s, IT=%s ST=%s profile=%s",
             job_id, filename, len(values), len(unique), sum(not p.valid for p in parsed), options.mode,
             options.income_tax, options.sales_tax, options.profile)
    prev = repo.latest_verifications(conn, unique)
    todo = [p for ident, p in unique.items() if _needs_work(prev.get(ident), options.mode)]

    it_ds = repo.active_dataset(conn, DatasetType.INCOME_TAX_ATL)
    st_ds = repo.active_dataset(conn, DatasetType.SALES_TAX_ATL)
    for label, enabled, ds in (("Income Tax ATL", options.income_tax, it_ds), ("Sales Tax ATL", options.sales_tax, st_ds)):
        if enabled and ds is None:
            log.warning("Job %d: %s is not loaded, so its status will be Unknown for every record", job_id, label)
    keys = [(p.id_type, p.normalized) for p in todo]
    # One indexed lookup per list for the whole batch; no per-taxpayer requests are sent to FBR.
    it_matches = repo.lookup_atl(conn, DatasetType.INCOME_TAX_ATL, keys) if options.income_tax and it_ds else {}
    st_matches = repo.lookup_atl(conn, DatasetType.SALES_TAX_ATL, keys) if options.sales_tax and st_ds else {}
    taxpayers = repo.get_taxpayers(conn, unique)

    by_id: dict[str, ResultRow] = {}
    counters = {"processed": 0, "matched": 0, "unmatched": 0, "failed": 0, "pending": 0}
    status = "completed"
    try:
        for n, p in enumerate(todo, start=1):
            try:
                it = result_merger.check_atl(p, it_matches, it_ds, "FBR Income Tax ATL", options.income_tax)
                st = result_merger.check_atl(p, st_matches, st_ds, "FBR Sales Tax ATL", options.sales_tax)
                row = result_merger.merge(p, it, st, taxpayers.get(p.normalized), options.profile)
                tp_id = repo.upsert_taxpayer(conn, p.normalized, p.id_type, row.taxpayer_type,
                                             row.taxpayer_name, row.business_name)
                row.last_verified = repo.insert_verification(
                    conn, tp_id, job_id, row.income_tax_atl_status, row.sales_tax_registered,
                    row.sales_tax_atl_status, row.profile_status, row.data_source, row.remarks, row.error)
            except Exception as e:  # one bad record must not sink the batch, and is never shown as inactive
                log.exception("Verification failed for %s", mask(p.normalized))
                row = ResultRow(row_number=0, input_value=p.raw, identifier=p.normalized,
                                              identifier_type=p.id_type, is_valid=True, error=f"Processing error: {e}",
                                              remarks=f"Processing error: {e}")
            by_id[p.normalized] = row
            counters["processed"] += 1
            counters["failed"] += bool(row.error)
            counters["pending"] += row.profile_status == ProfileStatus.PENDING
            if AtlStatus.ACTIVE in (row.income_tax_atl_status, row.sales_tax_atl_status):
                counters["matched"] += 1
            elif not row.error:
                counters["unmatched"] += 1
            if n % 50 == 0:
                conn.commit()
            if progress:
                progress(n, len(todo), counters)
        conn.commit()
    except BaseException:
        status = "failed"
        conn.commit()
        raise
    finally:
        repo.finish_job(conn, job_id, counters["processed"], counters["processed"] - counters["failed"],
                        counters["failed"], status)

    for ident, p in unique.items():
        if ident not in by_id:
            by_id[ident] = _from_previous(p, prev[ident])

    rows = []
    for i, p in enumerate(parsed, start=1):
        if not p.valid:
            rows.append(result_merger.invalid_row(i, p))
            continue
        r = by_id[p.normalized].model_copy()
        r.row_number, r.input_value = i, p.raw
        if first_row[p.normalized] != i:
            r.is_duplicate = True
            r.remarks = f"Duplicate of row {first_row[p.normalized]}; " + r.remarks
        rows.append(r)
    log.info("Job %d finished (%s): %d rows, %d verified now, %d reused, %d matched, %d failed", job_id, status,
             len(rows), counters["processed"], len(unique) - len(todo), counters["matched"], counters["failed"])
    return RunResult(rows, job_id, result_merger.summarize(rows))
