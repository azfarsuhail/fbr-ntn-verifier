"""FBR NTN Batch Verifier: Streamlit UI.  Run:  streamlit run app.py"""
import logging
import threading
import time
from datetime import date, datetime, timezone

import pandas as pd
import streamlit as st

import config
from database import repository as repo
from database.db import connect
from database.models import DatasetType, IdType, ProfileStatus, StRegistration, TaxpayerType
from processors import export_handler, file_handler, taxpayer_profile
from processors.export_handler import escape_markdown as md
from processors.identifier_validator import normalize
from services import access, app_logging, dataset_manager, verification_service
from services.fbr_client import FbrSourceError

app_logging.setup_logging()
log = logging.getLogger("app")
if str(st.get_option("server.address") or "") not in ("127.0.0.1", "localhost", "::1"):
    log.warning("Server is not bound to loopback (server.address=%r); remote visitors still need FBR_APP_PASSWORD",
                st.get_option("server.address"))
st.set_page_config(page_title="FBR NTN Verifier", page_icon=":material/fact_check:", layout="centered")
conn = connect()

LISTS = {DatasetType.INCOME_TAX_ATL: "Income Tax ATL", DatasetType.SALES_TAX_ATL: "Sales Tax ATL"}
STALE_AFTER_DAYS = 8  # FBR republishes both lists weekly
BADGE_COLOR = {"Active": "green", "Registered": "green", "Verified": "green",
               "Not Found": "orange", "Pending": "orange",
               "Inactive": "red", "Not Registered": "red", "Failed": "red",
               "Unknown": "gray"}
CELL_COLOR = {"green": "#DDF1E6", "orange": "#FCEBD2", "red": "#FADDDA", "gray": "#ECEEF0"}
PAGE_SIZE = 20


def is_phone() -> bool:
    return "Mobi" in (st.context.headers.get("User-Agent") or "")


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def nice_date(iso: str | None) -> str:
    if not iso:
        return "unknown date"
    try:
        return datetime.fromisoformat(iso[:10]).strftime("%d %b %Y").lstrip("0")
    except ValueError:
        return iso


def local_time(utc_sql: str | None) -> str:
    """SQLite datetime('now') is UTC; show it in this computer's time zone."""
    if not utc_sql:
        return "never"
    t = datetime.fromisoformat(utc_sql).replace(tzinfo=timezone.utc).astimezone()
    return f"{nice_date(t.date().isoformat())}, {t:%H:%M}"


def list_state(t: DatasetType):
    """(dataset row or None, badge label, badge colour)."""
    d = repo.active_dataset(conn, t)
    if not d:
        return None, "Not loaded", "red"
    age = (date.today() - date.fromisoformat(d["effective_date"])).days if d["effective_date"] else 999
    return (d, "Up to date", "green") if age <= STALE_AFTER_DAYS else (d, "May be out of date", "orange")


def status_strip(r: dict) -> None:
    """The signature element: three colour-coded checks for one taxpayer."""
    with st.container(horizontal=True, gap="small"):
        for label, key in (("Income Tax ATL", "Income Tax ATL Status"), ("Sales Tax ATL", "Sales Tax ATL Status"),
                           ("IRIS profile", "Profile Verification")):
            st.badge(f"{label}: {r[key]}", color=BADGE_COLOR.get(r[key], "gray"))
        if r.get("Sales Tax Registration") in ("Registered", "Not Registered"):
            st.badge(f"Sales tax: {r['Sales Tax Registration']}", color=BADGE_COLOR[r["Sales Tax Registration"]])


def go(page_key: str, label: str, icon: str, primary: bool = False, disabled: bool = False):
    if st.button(label, icon=icon, type="primary" if primary else "secondary", disabled=disabled,
                 width="stretch" if is_phone() else "content", key=f"go_{page_key}_{label}"):
        st.switch_page(PAGES[page_key])


# ---------------------------------------------------------------- Home

def page_home():
    st.title("Check taxpayers against FBR")
    st.write("Upload a list of NTNs or CNICs and see who is on FBR's Active Taxpayer Lists, "
             "using FBR's own published data.")

    run = st.session_state.get("run")
    loaded = all(repo.active_dataset(conn, t) for t in LISTS)
    pending = len(repo.pending_profiles(conn))

    show_update_result()
    steps = [
        ("Get FBR's lists", "Done" if loaded else "Needed first", loaded, "lists",
         "Update FBR lists" if loaded else "Download FBR lists", ":material/cloud_download:"),
        ("Upload your list", f"Last: {md(st.session_state.get('run_file'))}" if run else "Excel or CSV, up to 1,000 rows",
         bool(run), "check", "Check a list", ":material/upload_file:"),
        ("Review and download", f"{run.stats['Valid identifiers']} checked" if run else "After your first check",
         False, "results", "See results", ":material/table_view:"),
        ("Confirm profiles on IRIS", f"{pending} waiting" if pending else "Nothing waiting",
         pending == 0 and bool(run), "manual", "Do manual checks", ":material/how_to_reg:"),
    ]
    next_step = 1 if not loaded else 2 if not run else 4 if pending else 3  # only the next step is highlighted
    for i, (title, detail, done, key, action, icon) in enumerate(steps, 1):
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{i}. {title}**")
                st.badge(detail, color="green" if done else "gray")
            if key == "lists":  # runs here on the server; nothing to upload
                update_button(action, primary=i == next_step)
            else:
                go(key, action, icon, primary=i == next_step, disabled=key == "results" and not run)

    with st.container(border=True):
        st.markdown("**FBR lists in use**")
        for t, name in LISTS.items():
            d, label, color = list_state(t)
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(name)
                st.badge(label, color=color)
            if d:
                st.caption(f"Published by FBR on {nice_date(d['effective_date'])}, "
                           f"{d['record_count']:,} NTNs and CNICs")


# ---------------------------------------------------------------- Check a list

TEMPLATE = "NTN or CNIC,Client name\n1234567,Example company\n35202-1234567-1,Example person\n".encode("utf-8-sig")


def page_check():
    st.title("Check a list")
    if not all(repo.active_dataset(conn, t) for t in LISTS):
        show_update_result()
        st.warning("FBR's lists aren't loaded yet, so results would show Unknown.")
        update_button("Download FBR lists", primary=True)

    with st.container(border=True):
        st.markdown("**1. Upload**")
        up = st.file_uploader("Excel or CSV with a column of NTNs or CNICs, up to 1,000 rows",
                              type=["xlsx", "xls", "csv"])
        st.download_button("Download a blank template", TEMPLATE, "NTN template.csv", "text/csv",
                           icon=":material/download:", type="tertiary")
    if not up:
        return
    try:
        df = file_handler.read_input(up.name, up.getvalue())
    except file_handler.InputFileError as e:
        log.warning("Input file rejected: %s", e)
        st.error(f"{md(e)}. Fix the file and upload it again.")
        return

    with st.container(border=True):
        st.markdown("**2. Check the column**")
        ranked = file_handler.rank_identifier_columns(df)
        column = st.selectbox("Column with NTNs or CNICs", [c for c, _ in ranked],
                              help="Picked automatically from the values. Change it if it's wrong.")
        parsed = [normalize(v) for v in df[column]]
        valid = [p for p in parsed if p.valid]
        counts = pd.Series([p.normalized for p in valid]).value_counts() if valid else pd.Series(dtype=int)
        invalid = [(i, p) for i, p in enumerate(parsed, 1) if not p.valid]
        dups = [(i, p) for i, p in enumerate(parsed, 1) if p.valid and counts[p.normalized] > 1]
        adjusted = [(i, p) for i, p in enumerate(parsed, 1) if p.valid and p.note]
        unique = len(counts)

        with st.container(horizontal=True, gap="small"):
            st.badge(f"{unique} to check", color="green")
            kinds = {p.normalized: p.id_type for p in valid}
            st.badge(f"{sum(k == IdType.NTN for k in kinds.values())} NTN, "
                     f"{sum(k == IdType.CNIC for k in kinds.values())} CNIC", color="gray")
            if invalid:
                st.badge(f"{plural(len(invalid), 'row')} can't be read", color="red")
            if dups:
                st.badge(f"{plural(len(dups), 'row')} repeat a number", color="orange")
            if adjusted:
                st.badge(f"{plural(len(adjusted), 'value')} tidied up", color="blue")

        with st.expander(f"Preview: first {min(20, len(df))} of {plural(len(df), 'row')}",
                         expanded=not is_phone()):
            st.dataframe(df.head(20), hide_index=True, width="stretch")
        if invalid:
            with st.expander(f"{plural(len(invalid), 'value')} can't be read. These rows are reported, not checked"):
                st.dataframe(pd.DataFrame([{"Row": i, "Value": p.raw, "Problem": p.note} for i, p in invalid]),
                             hide_index=True, width="stretch")
        if dups:
            with st.expander(f"{plural(len(dups), 'row')} repeat a number. Each number is checked once"):
                st.dataframe(pd.DataFrame([{"Row": i, "Value": p.raw, "Checked as": p.normalized} for i, p in dups]),
                             hide_index=True, width="stretch")
        if adjusted:
            with st.expander(f"{plural(len(adjusted), 'value')} tidied up"):
                st.dataframe(pd.DataFrame([{"Row": i, "Value": p.raw, "Checked as": p.normalized, "Why": p.note}
                                           for i, p in adjusted]), hide_index=True, width="stretch")

    with st.container(border=True):
        st.markdown("**3. Run the check**")
        with st.expander("Options"):
            opts = verification_service.Options(
                income_tax=st.toggle("Check Income Tax ATL", True),
                sales_tax=st.toggle("Check Sales Tax ATL", True),
                profile=st.toggle("Queue IRIS profile checks", True,
                                  help="IRIS needs a CAPTCHA for each lookup, so these are done by you "
                                       "on the Manual checks page."),
                mode=st.radio("Which numbers", list(verification_service.Mode),
                              help="Skip numbers already checked, or retry only the ones that failed."),
            )
        confirmed = st.checkbox(f"Check {plural(unique, 'number')} from the column '{md(column)}'")
        start = st.button("Run check", type="primary", icon=":material/play_arrow:", width="stretch",
                          disabled=not (confirmed and valid))
    if start:
        bar = st.progress(0.0, "Starting")
        live = st.empty()

        def progress(n, total, c):
            bar.progress(n / total, f"Checked {n} of {total}")
            live.caption(f"{c['matched']} on a list, {c['unmatched']} not on any list, "
                         f"{c['failed']} errors, {c['pending']} waiting for IRIS")

        run = verification_service.run(conn, df, column, up.name, opts, progress)
        bar.empty()
        live.empty()
        st.session_state["run"], st.session_state["run_file"] = run, up.name
        st.session_state.pop("results_page", None)

    # Rendered from session state so the button still exists on the rerun its own click triggers.
    run = st.session_state.get("run")
    if run and st.session_state.get("run_file") == up.name:
        s = run.stats
        st.success(f"Checked {s['Unique valid identifiers']} numbers: {s['Active income taxpayers (IT ATL)']} "
                   f"active on the Income Tax ATL, {s['Active on Sales Tax ATL']} on the Sales Tax ATL.")
        go("results", "See results", ":material/table_view:", primary=True)


# ---------------------------------------------------------------- Results

FILTERS = {
    "All": lambda d: d,
    "Income tax active": lambda d: d[d["Income Tax ATL Status"] == "Active"],
    "Not on income tax ATL": lambda d: d[d["Income Tax ATL Status"].isin(["Inactive", "Not Found"])],
    "Sales tax active": lambda d: d[d["Sales Tax ATL Status"] == "Active"],
    "Sales tax registered": lambda d: d[d["Sales Tax Registration"] == "Registered"],
    "Unverified": lambda d: d[(d["Profile Verification"] == "Pending") | (d["Income Tax ATL Status"] == "Unknown")
                              | (d["Sales Tax ATL Status"] == "Unknown")],
    "Failed": lambda d: d[(d["Profile Verification"] == "Failed")
                          | d["Error / Remarks"].str.contains("error|Invalid|No .* dataset", case=False, regex=True)],
}
STATUS_COLUMNS = ["Income Tax ATL Status", "Sales Tax Registration", "Sales Tax ATL Status", "Profile Verification"]
# What people look for first comes first, so it is visible without scrolling sideways on a phone.
TABLE_ORDER = ["NTN / CNIC", "Taxpayer Name", "Income Tax ATL Status", "Sales Tax ATL Status", "Profile Verification",
               "Sales Tax Registration", "Taxpayer Type", "Business Name", "Row", "Input Value", "Identifier Type",
               "Data Source", "Last Verified", "Error / Remarks"]


def page_results():
    st.set_page_config(layout="wide")  # the only page that needs the width: the results table
    st.title("Results")
    run = st.session_state.get("run")
    if not run:
        st.info("Nothing checked yet in this session.")
        go("check", "Check a list", ":material/upload_file:", primary=True)
        return
    df = export_handler.to_dataframe(run.rows)
    st.caption(f"{md(st.session_state.get('run_file'))}: {len(df)} rows, job #{run.job_id}")

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    datasets = [dict(d) for t in LISTS if (d := repo.active_dataset(conn, t))]
    xlsx = export_handler.build_excel(run.rows, run.stats, datasets)
    csv = export_handler.build_csv(run.rows)
    with st.container(horizontal=True, gap="small"):
        st.download_button("Excel report", xlsx, f"Master Report {stamp}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           type="primary", icon=":material/download:")
        with st.popover("More", icon=":material/more_horiz:"):
            st.download_button("CSV file", csv, f"Master Report {stamp}.csv", "text/csv",
                               icon=":material/download:", width="stretch")
            if st.button("Save copies to the exports folder", icon=":material/save:", width="stretch"):
                (config.EXPORT_DIR / f"Master Report {stamp}.xlsx").write_bytes(xlsx)
                (config.EXPORT_DIR / f"Master Report {stamp}.csv").write_bytes(csv)
                log.info("Saved Master Report %s (.xlsx and .csv) to %s", stamp, config.EXPORT_DIR)
                st.toast(f"Saved to {config.EXPORT_DIR}")

    counts = {k: len(f(df)) for k, f in FILTERS.items()}
    label = lambda k: f"{k} ({counts[k]})"  # noqa: E731
    if is_phone():  # seven chips wrap to four rows on a phone; a dropdown takes one
        flt = st.selectbox("Show", list(FILTERS), format_func=label, key="flt_phone")
    else:
        flt = st.segmented_control("Show", list(FILTERS), default="All", required=True, format_func=label, key="flt")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        q = st.text_input("Search", placeholder="NTN, CNIC or name", width=360)
        view = st.segmented_control("View", ["Cards", "Table"], default="Cards" if is_phone() else "Table",
                                    required=True, key="view")
    out = FILTERS[flt](df)
    if q:
        out = out[out.apply(lambda r: r.astype(str).str.contains(q, case=False, regex=False).any(), axis=1)]
    if out.empty:
        st.info("No rows match. Try another filter or clear the search.")
        return

    if view == "Table":
        styled = out.style.map(lambda v: f"background-color: {CELL_COLOR[BADGE_COLOR.get(v, 'gray')]}",
                               subset=STATUS_COLUMNS)
        st.dataframe(styled, hide_index=True, width="stretch", height=min(38 + 35 * len(out), 640),
                     column_order=TABLE_ORDER,
                     column_config={"NTN / CNIC": st.column_config.TextColumn(pinned=True),
                                    "Error / Remarks": st.column_config.TextColumn(width="large")})
        return

    pages = (len(out) - 1) // PAGE_SIZE + 1
    page = st.number_input(f"Page (of {pages})", 1, pages, key="results_page") if pages > 1 else 1
    for _, r in out.iloc[(page - 1) * PAGE_SIZE: page * PAGE_SIZE].iterrows():
        with st.container(border=True):
            name = r["Taxpayer Name"] or r["Business Name"] or "Name not available"
            st.markdown(f"**{md(name)}**")
            ident = r["NTN / CNIC"] or r["Input Value"] or "(empty)"
            kind = r["Identifier Type"] + (f", {r['Taxpayer Type']}" if r["Taxpayer Type"] != "Unknown" else "")
            st.caption(f"Row {r['Row']}: {md(ident)} ({kind})"
                       + (f"  \n{md(r['Business Name'])}" if r["Business Name"] and r["Business Name"] != name else ""))
            status_strip(r)
            with st.expander("Details"):
                st.markdown(md(r["Error / Remarks"]) or "No remarks")
                st.caption(f"Source: {md(r['Data Source']) or 'none'}. Checked {r['Last Verified'] or 'not checked'}")


# ---------------------------------------------------------------- Manual checks

def page_manual():
    st.title("Manual checks")
    st.write("FBR's taxpayer profile lookup needs a CAPTCHA for every search, so it can't be automated. "
             "Look each taxpayer up on IRIS, then record what it shows.")
    st.link_button("Open IRIS verifications", config.IRIS_VERIFICATIONS_URL, icon=":material/open_in_new:")
    st.caption("On IRIS choose Taxpayer Profile Inquiry, select NTN or CNIC, enter the number and the CAPTCHA.")

    rows = [dict(r) for r in repo.pending_profiles(conn)]
    if not rows:
        st.success("No taxpayers are waiting for a manual check.")
        return
    one, bulk = st.tabs([f"One at a time ({len(rows)} waiting)", "Edit as a table"])

    with one:
        pick = st.selectbox("Taxpayer", range(len(rows)),
                            format_func=lambda i: f"{rows[i]['identifier']}  {rows[i]['taxpayer_name'] or ''}".strip())
        r = rows[pick]
        st.caption("Copy this number into IRIS")
        st.code(r["identifier"], language=None)  # has a copy button, for pasting into IRIS
        with st.form(f"profile_{r['identifier']}", border=True):
            found = st.radio("What did IRIS show?", ["Profile found", "No record found"], horizontal=True)
            name = st.text_input("Taxpayer name", r["taxpayer_name"])
            business = st.text_input("Business name", r["business_name"])
            tp_type = st.selectbox("Taxpayer type", list(TaxpayerType),
                                   index=list(TaxpayerType).index(r["taxpayer_type"]))
            st_reg = st.selectbox("Sales tax registration", list(StRegistration),
                                  index=list(StRegistration).index(r["sales_tax_registered"]))
            remarks = st.text_input("Note (optional)", r["profile_remarks"])
            if st.form_submit_button("Save result", type="primary", width="stretch"):
                _save_profiles([dict(identifier=r["identifier"],
                                     profile_status="Verified" if found == "Profile found" else "Failed",
                                     taxpayer_type=tp_type, taxpayer_name=name, business_name=business,
                                     sales_tax_registered=st_reg, profile_remarks=remarks)])

    with bulk:
        st.caption("Set Profile status to Verified or Failed for each row you checked, then save.")
        edited = st.data_editor(
            pd.DataFrame(rows), hide_index=True, width="stretch", key="manual",
            disabled=["identifier", "identifier_type"],
            column_config={
                "identifier": st.column_config.TextColumn("NTN / CNIC", pinned=True),
                "identifier_type": st.column_config.TextColumn("Type"),
                "taxpayer_type": st.column_config.SelectboxColumn("Taxpayer type", options=list(TaxpayerType),
                                                                  required=True),
                "taxpayer_name": st.column_config.TextColumn("Taxpayer name (as on IRIS)"),
                "business_name": st.column_config.TextColumn("Business name (as on IRIS)"),
                "sales_tax_registered": st.column_config.SelectboxColumn(
                    "Sales tax registration", options=list(StRegistration), required=True),
                "profile_status": st.column_config.SelectboxColumn("Profile status", options=list(ProfileStatus),
                                                                   required=True),
                "profile_remarks": st.column_config.TextColumn("Note"),
            })
        decided = edited[edited["profile_status"] != ProfileStatus.PENDING]
        if st.button(f"Save {len(decided)} results", type="primary", disabled=decided.empty):
            _save_profiles(decided.to_dict("records"))


def _save_profiles(records: list[dict]):
    try:
        n = taxpayer_profile.save_manual_results(conn, records)
    except ValueError as e:
        st.error(f"Not saved: {md(e)}")
        return
    st.toast(f"Saved {n} result{'s' if n != 1 else ''}. Run the check again to include it in the report.")
    st.rerun()


# ---------------------------------------------------------------- FBR lists

def page_lists():
    st.title("FBR lists")
    st.write("FBR publishes both Active Taxpayer Lists every week. **Update FBR lists** makes this computer "
             "download them straight from FBR, only when FBR has a newer copy, so you never need to download or "
             "upload them yourself. The first download of the Income Tax list takes 5 to 8 minutes.")
    show_update_result()
    loaded = all(repo.active_dataset(conn, t) for t in LISTS)
    update_button("Update FBR lists" if loaded else "Download FBR lists", primary=True,
                  force=st.session_state.get("force_reload", False))
    for t, name in LISTS.items():
        d, label, color = list_state(t)
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{name}**")
                st.badge(label, color=color)
            if d:
                st.caption(f"Published {nice_date(d['effective_date'])}, {d['record_count']:,} NTNs and CNICs. "
                           f"Last checked {local_time(d['downloaded_at'])}.")

    with st.expander("Only if the update keeps failing: load a file yourself"):
        st.caption(f"Download the file from FBR's [ATL page]({config.ATL_DOWNLOAD_PAGE}) or IRIS and add it here. "
                   f"Through Cloudflare Tunnel, files over 100 MB (the Income Tax list) are rejected.")
        t = st.selectbox("Which list", list(LISTS), format_func=LISTS.get)
        eff = st.date_input("Date FBR published it", date.today())
        f = st.file_uploader("Official file (.xlsx, .csv or .zip)", type=["xlsx", "csv", "zip"], key="ds_upload")
        if f and st.button("Load this file", type="primary"):
            if not _update_lock().acquire(blocking=False):
                st.info("A list update is already running. Try again when it finishes.")
                return
            try:
                _import_file(t, f, eff)
            finally:
                _update_lock().release()

    with st.expander("Advanced"):
        st.checkbox("Reload even if FBR's file hasn't changed", key="force_reload")
        st.caption(f"Income Tax ATL: {config.ATL_INCOME_URL}  \nSales Tax ATL: {config.ATL_SALES_URL}")
        ds = repo.list_datasets(conn)
        if ds:
            st.dataframe(pd.DataFrame([{"List": LISTS.get(r["dataset_type"], r["dataset_type"]),
                                        "Published": r["effective_date"], "Loaded": r["downloaded_at"],
                                        "Numbers": r["record_count"], "Status": r["status"],
                                        "Source": r["source_url"], "SHA-256": r["checksum"]} for r in ds]),
                         hide_index=True, width="stretch")


@st.cache_resource
def _update_lock() -> threading.Lock:
    return threading.Lock()  # one list update at a time across every user and tab


def update_button(label: str, primary: bool = False, force: bool = False) -> None:
    if st.button(label, icon=":material/cloud_download:", type="primary" if primary else "secondary",
                 width="stretch" if is_phone() else "content", key=f"update_{label}"):
        update_lists(force)


def update_lists(force: bool = False) -> None:
    """Server-side download of both official lists. Unchanged lists are skipped after one HEAD request."""
    lock = _update_lock()
    if not lock.acquire(blocking=False):
        st.info("An update is already running, maybe started by someone else. Check back in a few minutes.")
        return
    results = []
    try:
        log.info("List update started (force=%s)", force)
        for t, name in LISTS.items():
            with st.status(f"Updating {name}", expanded=True) as status:
                bar = st.progress(0.0)
                try:
                    res = dataset_manager.refresh(conn, t, progress=lambda f, m: bar.progress(f or 0.0, m),
                                                  force=force)
                    status.update(label=res.message, state="complete")
                    results.append(("ok", res.message))
                except (FbrSourceError, dataset_manager.DatasetError) as e:
                    log.error("%s update failed: %s", name, e)
                    status.update(label=f"{name} not updated", state="error")
                    results.append(("error", f"{name} not updated: {e}"))
    finally:
        lock.release()
    st.session_state["update_result"] = results
    st.rerun()  # redraw the page so the list badges show the new state


def show_update_result() -> None:
    for kind, msg in st.session_state.pop("update_result", []):
        if kind == "ok":
            st.success(md(msg), icon=":material/check_circle:")
        else:
            st.error(f"{md(msg)}\n\nTry again later. If it keeps failing, FBR may have moved the file: see "
                     f"**Only if the update keeps failing** on the FBR lists page.")


def _import_file(t, f, eff) -> None:
    with st.status(f"Loading {f.name}", expanded=True) as status:
        bar = st.progress(0.0)
        try:
            res = dataset_manager.import_manual(conn, t, f.name, f.getvalue(), eff.isoformat(),
                                                lambda frac, msg: bar.progress(frac or 0.0, msg))
            status.update(label=res.message, state="complete")
        except dataset_manager.DatasetError as e:
            log.error("Manual dataset import failed: %s", e)
            status.update(label="File not loaded", state="error")
            st.error(md(e))


# ---------------------------------------------------------------- Privacy

def page_privacy():
    st.title("History and privacy")
    st.write(f"Everything is stored only on this computer, in `{config.DB_PATH}`. The app only goes online to "
             f"download FBR's public lists. Logs never contain full NTNs or CNICs. People using the app through "
             f"another device (your network or Cloudflare Tunnel) see the same data after signing in.")
    if st.session_state.get("signed_in"):
        if st.button("Sign out", icon=":material/logout:"):
            log.info("Remote user signed out (%s)", access.client_id(st.context.headers))
            st.session_state.clear()
            st.rerun()
    jobs = repo.jobs(conn, 20)
    h = repo.history(conn)
    with st.expander(f"Past checks ({len(jobs)})"):
        if jobs:
            st.dataframe(pd.DataFrame([{"Job": j["id"], "File": j["filename"], "Rows": j["total_records"],
                                        "Checked": j["processed_records"], "Errors": j["failed_records"],
                                        "Started": j["started_at"], "Status": j["status"]} for j in jobs]),
                         hide_index=True, width="stretch")
        else:
            st.caption("No checks yet.")
    with st.expander(f"Verification history (latest {len(h)})"):
        if h:
            st.dataframe(pd.DataFrame([dict(r) for r in h]), hide_index=True, width="stretch")
        else:
            st.caption("No history yet.")

    with st.container(border=True):
        st.markdown("**Delete local data**")
        include = st.checkbox("Also delete the downloaded FBR lists")
        if st.button("Delete history", icon=":material/delete:"):
            st.session_state["confirm_delete"] = True
        if st.session_state.get("confirm_delete"):
            st.warning("This permanently deletes every saved taxpayer, check and IRIS result"
                       + (", and the downloaded lists." if include else "."))
            with st.container(horizontal=True):
                if st.button("Delete permanently", type="primary"):
                    repo.delete_history(conn, include)
                    if include:
                        for folder in (config.ATL_INCOME_DIR, config.ATL_SALES_DIR):
                            for p in folder.iterdir():
                                if not p.name.startswith("."):
                                    p.unlink(missing_ok=True)
                    st.session_state.pop("run", None)
                    st.session_state["confirm_delete"] = False
                    st.success("Local data deleted.")
                if st.button("Cancel"):
                    st.session_state["confirm_delete"] = False
                    st.rerun()


# ---------------------------------------------------------------- Logs

LOG_VIEWS = {"Everything": "DEBUG", "Warnings and errors": "WARNING", "Errors only": "ERROR"}


def page_logs():
    st.set_page_config(layout="wide")
    st.title("Logs")
    st.caption(f"Saved in {config.LOG_PATH} (up to 20 MB, oldest removed first). "
               f"Full NTNs and CNICs are never logged.")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        view = st.segmented_control("Show", list(LOG_VIEWS), default="Warnings and errors", required=True)
        q = st.text_input("Search", placeholder="Text to find", width=260)
        live = st.toggle("Live", True, help="Refresh every 2 seconds")
        lines = st.selectbox("Entries", [100, 300, 1000], index=1, width=110)

    @st.fragment(run_every=2 if live else None)
    def show():
        entries = app_logging.tail_entries()
        errors = len(app_logging.at_least(entries, "ERROR"))
        warnings = len(app_logging.at_least(entries, "WARNING")) - errors
        shown = app_logging.at_least(entries, LOG_VIEWS[view])
        if q:
            shown = [e for e in shown if q.lower() in e.text.lower()]
        shown = shown[-lines:]
        with st.container(horizontal=True, gap="small"):
            st.badge(f"{errors} errors", color="red" if errors else "gray")
            st.badge(f"{warnings} warnings", color="orange" if warnings else "gray")
            st.badge(f"Updated {datetime.now():%H:%M:%S}" if live else "Paused", color="gray")
        with st.container(height=560, autoscroll=True, border=True):
            if shown:
                st.code("\n".join(e.text for e in shown), language=None, wrap_lines=True)
            else:
                st.caption("Nothing logged yet for this filter.")

    show()
    if config.LOG_PATH.exists():
        st.download_button("Download log file", config.LOG_PATH.read_bytes(), "fbr-verifier.log", "text/plain",
                           icon=":material/download:")


# ---------------------------------------------------------------- Remote access gate

@st.cache_resource
def _throttle() -> access.Throttle:
    return access.Throttle()  # shared by all sessions, so reloading the page doesn't reset the count


def require_access() -> None:
    """This computer's browser passes. Other devices (LAN, tunnel, proxy) need FBR_APP_PASSWORD."""
    headers = st.context.headers
    if access.is_local(headers, st.context.ip_address) or st.session_state.get("signed_in"):
        return
    client = access.client_id(headers)
    if not access.password_usable(config.APP_PASSWORD):
        log.warning("Refused remote access from %s: FBR_APP_PASSWORD is not set", client)
        st.title("Remote access is off")
        st.write("This app holds taxpayer data, so other devices can only open it once a password is set. "
                 f"On the computer running it, add `FBR_APP_PASSWORD` (at least {access.MIN_PASSWORD_LENGTH} "
                 "characters) to the `.env` file and restart the app.")
        st.stop()
    st.title("Sign in")
    with st.form("sign_in"):
        given = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
    if submitted:
        throttle = _throttle()
        if throttle.locked(client):
            log.warning("Sign-in blocked for %s: too many wrong passwords", client)
            st.error("Too many wrong passwords. Try again in 15 minutes.")
        elif throttle.check(client, given, config.APP_PASSWORD):
            log.info("Remote sign-in from %s", client)
            st.session_state["signed_in"] = True
            st.rerun()
        else:
            log.warning("Wrong password from %s", client)
            time.sleep(1)  # slows guessing
            st.error("Wrong password.")
    st.stop()


PAGES = {
    "home": st.Page(page_home, title="Home", icon=":material/home:", default=True),
    "check": st.Page(page_check, title="Check a list", icon=":material/upload_file:", url_path="check"),
    "results": st.Page(page_results, title="Results", icon=":material/table_view:", url_path="results"),
    "manual": st.Page(page_manual, title="Manual checks", icon=":material/how_to_reg:", url_path="manual"),
    "lists": st.Page(page_lists, title="FBR lists", icon=":material/database:", url_path="lists"),
    "privacy": st.Page(page_privacy, title="Privacy", icon=":material/lock:", url_path="privacy"),
    "logs": st.Page(page_logs, title="Logs", icon=":material/receipt_long:", url_path="logs"),
}
require_access()
page = st.navigation(list(PAGES.values()), position="top")
try:
    page.run()
except Exception as e:  # st.stop/rerun/switch_page are BaseException and pass through untouched
    log.exception("Unhandled error on page '%s'", page.title)
    st.error(f"Something went wrong: {md(e)}. The full details are on the Logs page.")
    st.page_link(PAGES["logs"], label="Open logs", icon=":material/receipt_long:")
