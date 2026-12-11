"""FBR NTN Batch Verifier: Streamlit UI.  Run:  streamlit run app.py"""
import logging
from datetime import date, datetime

import pandas as pd
import streamlit as st

import config
from database import repository as repo
from database.db import connect
from database.models import DatasetType, IdType, ProfileStatus, StRegistration, TaxpayerType
from processors import export_handler, file_handler, taxpayer_profile
from processors.identifier_validator import normalize
from services import dataset_manager, verification_service
from services.fbr_client import FbrSourceError

logging.basicConfig(filename=config.LOG_PATH, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
st.set_page_config(page_title="FBR NTN Batch Verifier", page_icon="🧾", layout="wide")
conn = connect()

LABELS = {DatasetType.INCOME_TAX_ATL: "Income Tax ATL", DatasetType.SALES_TAX_ATL: "Sales Tax ATL"}


def dataset_banner():
    cols = st.columns(2)
    for col, t in zip(cols, LABELS):
        d = repo.active_dataset(conn, t)
        if d:
            col.success(f"**{LABELS[t]}**: published {d['effective_date']} · {d['record_count']:,} identifiers · "
                        f"checked {d['downloaded_at']} UTC")
        else:
            col.warning(f"**{LABELS[t]}**: not loaded. Open **Datasets** to download it.")


def metrics(stats: dict):
    keys = ["Total uploaded records", "Valid identifiers", "Invalid identifiers",
            "Active income taxpayers (IT ATL)", "Not on / inactive in IT ATL", "Sales tax registered",
            "Active on Sales Tax ATL", "Pending verifications"]
    for row in (keys[:4], keys[4:]):
        for col, k in zip(st.columns(4), row):
            col.metric(k, stats.get(k, 0))


# ---------------------------------------------------------------- pages

def page_dashboard():
    st.header("Dashboard")
    dataset_banner()
    run = st.session_state.get("run")
    if run:
        st.subheader(f"Last run: {st.session_state.get('run_file', '')}")
        metrics(run.stats)
    else:
        st.info("No batch processed in this session yet. Go to **Upload & Verify**.")
    jobs = repo.jobs(conn, 20)
    if jobs:
        st.subheader("Recent processing jobs")
        st.dataframe(pd.DataFrame([dict(j) for j in jobs]), width="stretch", hide_index=True)


def page_upload():
    st.header("Upload & Verify")
    dataset_banner()
    up = st.file_uploader("Drop an Excel or CSV file with NTNs / CNICs (max 1,000 rows)", type=["xlsx", "xls", "csv"])
    if not up:
        return
    try:
        df = file_handler.read_input(up.name, up.getvalue())
    except file_handler.InputFileError as e:
        st.error(str(e))
        return

    st.subheader("Preview (first 20 rows)")
    st.dataframe(df.head(20), width="stretch", hide_index=True)

    ranked = file_handler.rank_identifier_columns(df)
    options = [c for c, _ in ranked]
    column = st.selectbox("NTN / CNIC column (auto-detected, change if wrong)", options, index=0,
                          format_func=lambda c: f"{c}  (match score {dict(ranked)[c]:.2f})")

    parsed = [normalize(v) for v in df[column]]
    valid = [p for p in parsed if p.valid]
    invalid = pd.DataFrame([{"Row": i, "Value": p.raw, "Problem": p.note}
                            for i, p in enumerate(parsed, 1) if not p.valid])
    counts = pd.Series([p.normalized for p in valid]).value_counts() if valid else pd.Series(dtype=int)
    dups = pd.DataFrame([{"Row": i, "Value": p.raw, "Normalized": p.normalized}
                         for i, p in enumerate(parsed, 1) if p.valid and counts[p.normalized] > 1])

    c = st.columns(5)
    c[0].metric("Records", len(parsed))
    c[1].metric("Valid", len(valid))
    c[2].metric("Invalid", len(invalid))
    c[3].metric("CNIC / NTN", f"{sum(p.id_type == IdType.CNIC for p in valid)} / "
                              f"{sum(p.id_type == IdType.NTN for p in valid)}")
    c[4].metric("Duplicate rows", len(dups))
    notes = [(i, p) for i, p in enumerate(parsed, 1) if p.valid and p.note]
    if notes:
        with st.expander(f"{len(notes)} identifiers were adjusted during normalization"):
            st.dataframe(pd.DataFrame([{"Row": i, "Value": p.raw, "Normalized": p.normalized, "Note": p.note}
                                       for i, p in notes]), hide_index=True, width="stretch")
    if len(invalid):
        with st.expander(f"{len(invalid)} invalid identifiers", expanded=True):
            st.dataframe(invalid, hide_index=True, width="stretch")
    if len(dups):
        with st.expander(f"{len(dups)} rows share an identifier with another row"):
            st.dataframe(dups, hide_index=True, width="stretch")

    st.subheader("Verification settings")
    a, b, c3 = st.columns(3)
    opts = verification_service.Options(
        income_tax=a.toggle("Income Tax ATL verification", True),
        sales_tax=b.toggle("Sales Tax ATL verification", True),
        profile=c3.toggle("Taxpayer Profile Inquiry (human-assisted)", True,
                          help="IRIS requires a CAPTCHA per lookup. Records are queued for manual verification."),
        mode=st.radio("Records to process", list(verification_service.Mode), horizontal=True),
    )
    confirmed = st.checkbox(f"I confirm: process {len(valid)} valid identifiers from column '{column}'")
    if not st.button("Start verification", type="primary", disabled=not confirmed or not valid):
        return

    bar = st.progress(0.0, "Starting...")
    box = st.empty()

    def progress(n, total, counters):
        bar.progress(n / total, f"Processed {n} of {total}")
        with box.container():
            cc = st.columns(5)
            cc[0].metric("Processed", counters["processed"])
            cc[1].metric("Matched in an ATL", counters["matched"])
            cc[2].metric("Unmatched", counters["unmatched"])
            cc[3].metric("Failed", counters["failed"])
            cc[4].metric("Pending manual verification", counters["pending"])

    run = verification_service.run(conn, df, column, up.name, opts, progress)
    bar.progress(1.0, "Done")
    st.session_state["run"], st.session_state["run_file"] = run, up.name
    st.success(f"Job #{run.job_id} complete. See **Results** to filter and export.")
    metrics(run.stats)


FILTERS = {
    "All": lambda d: d,
    "Active income taxpayers": lambda d: d[d["Income Tax ATL Status"] == "Active"],
    "Inactive / not on Income Tax ATL": lambda d: d[d["Income Tax ATL Status"].isin(["Inactive", "Not Found"])],
    "Active sales tax ATL": lambda d: d[d["Sales Tax ATL Status"] == "Active"],
    "Sales tax registered": lambda d: d[d["Sales Tax Registration"] == "Registered"],
    "Unverified (pending / unknown)": lambda d: d[(d["Profile Verification"] == "Pending")
                                                 | (d["Income Tax ATL Status"] == "Unknown")
                                                 | (d["Sales Tax ATL Status"] == "Unknown")],
    "Failed": lambda d: d[(d["Profile Verification"] == "Failed") | (d["Error / Remarks"].str.contains(
        "error|Invalid|No .* dataset", case=False, regex=True))],
}


def page_results():
    st.header("Results")
    run = st.session_state.get("run")
    if not run:
        st.info("Process a file first (Upload & Verify).")
        return
    df = export_handler.to_dataframe(run.rows)
    a, b = st.columns([1, 2])
    flt = a.selectbox("Filter", list(FILTERS))
    q = b.text_input("Search (any column)")
    view = FILTERS[flt](df)
    if q:
        view = view[view.apply(lambda r: r.astype(str).str.contains(q, case=False, regex=False).any(), axis=1)]
    st.caption(f"{len(view)} of {len(df)} rows")
    st.dataframe(view, width="stretch", hide_index=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    datasets = [dict(d) for t in LABELS if (d := repo.active_dataset(conn, t))]
    xlsx = export_handler.build_excel(run.rows, run.stats, datasets)
    csv = export_handler.build_csv(run.rows)
    c1, c2, c3 = st.columns(3)
    c1.download_button("Download Master Report.xlsx", xlsx, f"Master Report {stamp}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary")
    c2.download_button("Download Master Report.csv", csv, f"Master Report {stamp}.csv", "text/csv")
    if c3.button("Also save both to the exports folder"):
        (config.EXPORT_DIR / f"Master Report {stamp}.xlsx").write_bytes(xlsx)
        (config.EXPORT_DIR / f"Master Report {stamp}.csv").write_bytes(csv)
        st.success(f"Saved to {config.EXPORT_DIR}")


def page_manual():
    st.header("Manual Profile Verification (IRIS)")
    st.markdown(
        f"FBR's **Taxpayer Profile Inquiry** requires a CAPTCHA for every lookup and has no published API, so it is "
        f"done by a person: open [IRIS > Online Verifications]({config.IRIS_VERIFICATIONS_URL}) → *Taxpayer Profile "
        f"Inquiry*, look up the NTN/CNIC, then record here exactly what IRIS shows. Set **Verified** when the "
        f"profile was found, **Failed** when IRIS reports no record. Rows left **Pending** are not saved.")
    rows = repo.pending_profiles(conn)
    if not rows:
        st.success("No taxpayers awaiting profile verification.")
        return
    df = pd.DataFrame([dict(r) for r in rows])
    edited = st.data_editor(
        df, hide_index=True, width="stretch", key="manual",
        disabled=["identifier", "identifier_type"],
        column_config={
            "identifier": st.column_config.TextColumn("NTN / CNIC"),
            "identifier_type": st.column_config.TextColumn("Type"),
            "taxpayer_type": st.column_config.SelectboxColumn("Taxpayer Type", options=list(TaxpayerType),
                                                              required=True),
            "taxpayer_name": st.column_config.TextColumn("Taxpayer Name (as on IRIS)"),
            "business_name": st.column_config.TextColumn("Business Name (as on IRIS)"),
            "sales_tax_registered": st.column_config.SelectboxColumn("Sales Tax Registration",
                                                                     options=list(StRegistration), required=True),
            "profile_status": st.column_config.SelectboxColumn("Profile Status", options=list(ProfileStatus),
                                                               required=True),
            "profile_remarks": st.column_config.TextColumn("Remarks"),
        })
    decided = edited[edited["profile_status"] != ProfileStatus.PENDING]
    if st.button(f"Save {len(decided)} verified/failed profiles", type="primary", disabled=decided.empty):
        try:
            n = taxpayer_profile.save_manual_results(conn, decided.to_dict("records"))
            st.success(f"Saved {n} profiles. Re-run verification (any mode) to refresh the report.")
            st.rerun()
        except ValueError as e:
            st.error(str(e))


def page_datasets():
    st.header("Official FBR Datasets")
    st.markdown(
        f"Lists come from FBR's public [Download ATL page]({config.ATL_DOWNLOAD_PAGE}): "
        f"`{config.ATL_INCOME_URL}` and `{config.ATL_SALES_URL}`. FBR updates them weekly. A download happens only "
        f"when FBR's file is newer than the cached copy. The Income Tax list is ~170 MB / 8M+ rows: first import "
        f"takes several minutes.")
    dataset_banner()
    force = st.checkbox("Force re-download and re-import even if unchanged")
    for t, label in LABELS.items():
        if st.button(f"Check & update {label}", key=f"dl_{t}"):
            with st.status(f"Updating {label}...", expanded=True) as status:
                bar = st.progress(0.0)

                def progress(frac, msg):
                    bar.progress(frac if frac is not None else 0.0, msg)

                try:
                    res = dataset_manager.refresh(conn, t, progress=progress, force=force)
                    status.update(label=res.message, state="complete")
                except (FbrSourceError, dataset_manager.DatasetError) as e:
                    status.update(label=f"{label} failed", state="error")
                    st.error(f"{e}\n\nYou can download the file manually from {config.ATL_DOWNLOAD_PAGE} "
                             f"(or IRIS > Active Taxpayer Lists - Downloads) and import it below.")

    st.subheader("Import a manually downloaded official file")
    a, b, c = st.columns(3)
    t = a.selectbox("List", list(LABELS), format_func=LABELS.get)
    eff = b.date_input("Published / effective date (as shown by FBR)", date.today())
    f = c.file_uploader("Official .xlsx / .csv / .zip", type=["xlsx", "csv", "zip"], key="ds_upload")
    if f and st.button("Import file", type="primary"):
        with st.status(f"Importing {f.name}...", expanded=True) as status:
            bar = st.progress(0.0)
            try:
                res = dataset_manager.import_manual(conn, t, f.name, f.getvalue(), eff.isoformat(),
                                                    lambda frac, msg: bar.progress(frac or 0.0, msg))
                status.update(label=res.message, state="complete")
            except dataset_manager.DatasetError as e:
                status.update(label="Import failed", state="error")
                st.error(str(e))

    st.subheader("Dataset history")
    ds = repo.list_datasets(conn)
    if ds:
        st.dataframe(pd.DataFrame([dict(d) for d in ds]), width="stretch", hide_index=True)


def page_history():
    st.header("Verification History & Privacy")
    h = repo.history(conn)
    st.caption(f"Latest {len(h)} verification records (all data is stored only on this computer: {config.DB_PATH})")
    if h:
        st.dataframe(pd.DataFrame([dict(r) for r in h]), width="stretch", hide_index=True)
    st.subheader("Delete local data")
    include = st.checkbox("Also delete downloaded FBR datasets")
    if st.button("Delete verification history", type="primary"):
        st.session_state["confirm_delete"] = True
    if st.session_state.get("confirm_delete"):
        st.warning("This permanently deletes all taxpayers, verification history and jobs" +
                   (" and the downloaded datasets." if include else "."))
        if st.button("Yes, delete permanently"):
            repo.delete_history(conn, include)
            if include:
                for folder in (config.ATL_INCOME_DIR, config.ATL_SALES_DIR):
                    for p in folder.iterdir():
                        p.unlink(missing_ok=True)
            st.session_state.pop("run", None)
            st.session_state["confirm_delete"] = False
            st.success("Local verification data deleted.")


PAGES = {"Dashboard": page_dashboard, "Upload & Verify": page_upload, "Results": page_results,
         "Manual Profile Verification": page_manual, "Datasets": page_datasets, "History & Privacy": page_history}

st.sidebar.title("🧾 FBR NTN Verifier")
choice = st.sidebar.radio("Navigate", list(PAGES))
st.sidebar.caption("Official FBR sources only · runs locally · no data leaves this computer except "
                   "the public ATL downloads.")
PAGES[choice]()
