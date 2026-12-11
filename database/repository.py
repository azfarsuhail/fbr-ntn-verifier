"""All SQL lives here."""
import sqlite3
from collections.abc import Iterable

from database.models import AtlEntry, DatasetType, IdType


def now(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT datetime('now')").fetchone()[0]


# ---------- taxpayers & verifications ----------

def upsert_taxpayer(conn, identifier: str, id_type: str, taxpayer_type: str, name: str, business: str) -> int:
    """Create the taxpayer once; refresh names from official lists unless a human-verified profile exists."""
    conn.execute(
        """INSERT INTO taxpayers (identifier, identifier_type, taxpayer_type, taxpayer_name, business_name)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(identifier) DO UPDATE SET
             taxpayer_type = CASE WHEN profile_status = 'Verified' OR excluded.taxpayer_type = 'Unknown'
                                  THEN taxpayer_type ELSE excluded.taxpayer_type END,
             taxpayer_name = CASE WHEN profile_status = 'Verified' OR excluded.taxpayer_name = ''
                                  THEN taxpayer_name ELSE excluded.taxpayer_name END,
             business_name = CASE WHEN profile_status = 'Verified' OR excluded.business_name = ''
                                  THEN business_name ELSE excluded.business_name END,
             updated_at = datetime('now')""",
        (identifier, id_type, taxpayer_type, name, business),
    )
    return conn.execute("SELECT id FROM taxpayers WHERE identifier = ?", (identifier,)).fetchone()[0]


def get_taxpayers(conn, identifiers: Iterable[str]) -> dict[str, sqlite3.Row]:
    out = {}
    ids = list(identifiers)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"SELECT * FROM taxpayers WHERE identifier IN ({','.join('?' * len(chunk))})"
        out.update({r["identifier"]: r for r in conn.execute(q, chunk)})
    return out


def latest_verifications(conn, identifiers: Iterable[str]) -> dict[str, sqlite3.Row]:
    out = {}
    ids = list(identifiers)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"""SELECT t.identifier, t.identifier_type, t.taxpayer_type, t.taxpayer_name, t.business_name,
                       v.income_tax_atl_status, v.sales_tax_registered, v.sales_tax_atl_status,
                       v.profile_status, v.source, v.verified_at, v.remarks, v.error
                FROM taxpayers t JOIN verifications v ON v.id =
                     (SELECT MAX(id) FROM verifications WHERE taxpayer_id = t.id)
                WHERE t.identifier IN ({','.join('?' * len(chunk))})"""
        out.update({r["identifier"]: r for r in conn.execute(q, chunk)})
    return out


def insert_verification(conn, taxpayer_id: int, job_id: int | None, it: str, st_reg: str, st_atl: str,
                        profile: str, source: str, remarks: str, error: str) -> str:
    cur = conn.execute(
        """INSERT INTO verifications (taxpayer_id, job_id, income_tax_atl_status, sales_tax_registered,
               sales_tax_atl_status, profile_status, source, remarks, error)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (taxpayer_id, job_id, it, st_reg, st_atl, profile, source, remarks, error),
    )
    return conn.execute("SELECT verified_at FROM verifications WHERE id = ?", (cur.lastrowid,)).fetchone()[0]


def set_profile_result(conn, identifier: str, profile_status: str, taxpayer_type: str, name: str,
                       business: str, st_registered: str, remarks: str) -> None:
    conn.execute(
        """UPDATE taxpayers SET profile_status = ?, taxpayer_type = ?, taxpayer_name = ?, business_name = ?,
               sales_tax_registered = ?, profile_remarks = ?, profile_verified_at = datetime('now'),
               updated_at = datetime('now')
           WHERE identifier = ?""",
        (profile_status, taxpayer_type, name, business, st_registered, remarks, identifier),
    )


def pending_profiles(conn) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT identifier, identifier_type, taxpayer_type, taxpayer_name, business_name,
                  sales_tax_registered, profile_status, profile_remarks
           FROM taxpayers WHERE profile_status != 'Verified' ORDER BY updated_at DESC, identifier"""
    ).fetchall()


def history(conn, limit: int = 500) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT v.verified_at, t.identifier, t.identifier_type, v.income_tax_atl_status,
                  v.sales_tax_atl_status, v.sales_tax_registered, v.profile_status, v.source, v.job_id, v.error
           FROM verifications v JOIN taxpayers t ON t.id = v.taxpayer_id ORDER BY v.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def delete_history(conn, include_datasets: bool = False) -> None:
    conn.execute("DELETE FROM verifications")
    conn.execute("DELETE FROM taxpayers")
    conn.execute("DELETE FROM processing_jobs")
    if include_datasets:
        conn.execute("DELETE FROM atl_entries")
        conn.execute("DELETE FROM datasets")
    conn.commit()
    conn.execute("VACUUM")


# ---------- processing jobs ----------

def create_job(conn, filename: str, total: int) -> int:
    cur = conn.execute("INSERT INTO processing_jobs (filename, total_records) VALUES (?, ?)", (filename, total))
    conn.commit()
    return cur.lastrowid


def finish_job(conn, job_id: int, processed: int, ok: int, failed: int, status: str) -> None:
    conn.execute(
        """UPDATE processing_jobs SET processed_records = ?, successful_records = ?, failed_records = ?,
               status = ?, completed_at = datetime('now') WHERE id = ?""",
        (processed, ok, failed, status, job_id),
    )
    conn.commit()


def jobs(conn, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM processing_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# ---------- datasets ----------

def active_dataset(conn, dataset_type: DatasetType) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM datasets WHERE dataset_type = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
        (dataset_type,),
    ).fetchone()


def list_datasets(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM datasets ORDER BY id DESC").fetchall()


def create_dataset(conn, dataset_type, source_url, effective_date, checksum, path, last_modified, size) -> int:
    cur = conn.execute(
        """INSERT INTO datasets (dataset_type, source_url, effective_date, checksum, local_file_path,
               remote_last_modified, remote_size) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (dataset_type, source_url, effective_date, checksum, str(path), last_modified, size),
    )
    conn.commit()
    return cur.lastrowid


def touch_dataset(conn, dataset_id: int, last_modified: str | None, size: int | None) -> None:
    conn.execute(
        "UPDATE datasets SET downloaded_at = datetime('now'), remote_last_modified = COALESCE(?, remote_last_modified), "
        "remote_size = COALESCE(?, remote_size) WHERE id = ?",
        (last_modified, size, dataset_id),
    )
    conn.commit()


def fail_dataset(conn, dataset_id: int, error: str) -> None:
    conn.execute("UPDATE datasets SET status = 'failed', error = ? WHERE id = ?", (error[:1000], dataset_id))
    conn.commit()


def replace_atl_entries(conn, dataset_id: int, dataset_type: DatasetType, entries: Iterable[AtlEntry],
                        batch: int = 50_000) -> int:
    """Swap in a new dataset atomically: on any error the previous active dataset stays untouched."""
    sql = """INSERT OR IGNORE INTO atl_entries (dataset_type, id_type, identifier, name, business_name, linked_cnic)
             VALUES (?, ?, ?, ?, ?, ?)"""
    count, buf = 0, []
    try:
        conn.execute("BEGIN")
        conn.execute("DELETE FROM atl_entries WHERE dataset_type = ?", (dataset_type,))
        for e in entries:
            buf.append((dataset_type, e.id_type, e.identifier, e.name, e.business_name, e.linked_cnic))
            if len(buf) >= batch:
                conn.executemany(sql, buf)
                count += len(buf)
                buf.clear()
        conn.executemany(sql, buf)
        count += len(buf)
        conn.execute("UPDATE datasets SET status = 'superseded' WHERE dataset_type = ? AND status = 'active'",
                     (dataset_type,))
        conn.execute("UPDATE datasets SET status = 'active', record_count = ? WHERE id = ?", (count, dataset_id))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return count


def lookup_atl(conn, dataset_type: DatasetType, keys: Iterable[tuple[IdType, str]]) -> dict[tuple[str, str], AtlEntry]:
    by_type: dict[str, list[str]] = {}
    for id_type, ident in keys:
        by_type.setdefault(id_type, []).append(ident)
    out = {}
    for id_type, ids in by_type.items():
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"""SELECT id_type, identifier, name, business_name, linked_cnic FROM atl_entries
                    WHERE dataset_type = ? AND id_type = ? AND identifier IN ({','.join('?' * len(chunk))})"""
            for r in conn.execute(q, [dataset_type, id_type, *chunk]):
                out[(r["id_type"], r["identifier"])] = AtlEntry(**dict(r))
    return out
