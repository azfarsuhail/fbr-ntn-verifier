"""SQLite connection and schema."""
import sqlite3
from pathlib import Path

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS taxpayers (
    id INTEGER PRIMARY KEY,
    identifier TEXT NOT NULL UNIQUE,          -- normalized NTN/CNIC, always text
    identifier_type TEXT NOT NULL,
    taxpayer_type TEXT NOT NULL DEFAULT 'Unknown',
    taxpayer_name TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    -- Result of the human-assisted IRIS Taxpayer Profile Inquiry (CAPTCHA-protected, never automated)
    profile_status TEXT NOT NULL DEFAULT 'Pending',
    sales_tax_registered TEXT NOT NULL DEFAULT 'Unknown',
    profile_verified_at TEXT,
    profile_remarks TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS processing_jobs (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    total_records INTEGER NOT NULL DEFAULT 0,
    processed_records INTEGER NOT NULL DEFAULT 0,
    successful_records INTEGER NOT NULL DEFAULT 0,
    failed_records INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS verifications (       -- one row per taxpayer per run: full history is kept
    id INTEGER PRIMARY KEY,
    taxpayer_id INTEGER NOT NULL REFERENCES taxpayers(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES processing_jobs(id) ON DELETE SET NULL,
    income_tax_atl_status TEXT NOT NULL,
    sales_tax_registered TEXT NOT NULL,
    sales_tax_atl_status TEXT NOT NULL,
    profile_status TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    verified_at TEXT NOT NULL DEFAULT (datetime('now')),
    remarks TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_verifications_taxpayer ON verifications(taxpayer_id, id);

CREATE TABLE IF NOT EXISTS datasets (
    id INTEGER PRIMARY KEY,
    dataset_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL DEFAULT (datetime('now')),
    effective_date TEXT,
    checksum TEXT,
    local_file_path TEXT,
    remote_last_modified TEXT,
    remote_size INTEGER,
    record_count INTEGER,
    status TEXT NOT NULL DEFAULT 'importing',  -- importing | active | superseded | failed
    error TEXT NOT NULL DEFAULT ''
);

-- Parsed rows of the *active* dataset of each type. Keyed by identifier type so an NTN never matches a CNIC.
CREATE TABLE IF NOT EXISTS atl_entries (
    dataset_type TEXT NOT NULL,
    id_type TEXT NOT NULL,
    identifier TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    linked_cnic TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (dataset_type, id_type, identifier)
) WITHOUT ROWID;
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn
