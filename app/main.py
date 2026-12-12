"""FastAPI web app: Tab 1 bulk ATL list check, Tab 2 IRIS date/PDF verification (human CAPTCHA).

Run:  python -m app.main         (binds 0.0.0.0:8000, prints the LAN URL)
LAN devices open http://<this-pc-ip>:8000 . Tab 2 needs a password only through a tunnel/proxy; the bulk
tab and the IRIS worker run on this machine.
"""
from __future__ import annotations

import asyncio
import io
import secrets
import socket
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from database import repository as repo  # noqa: E402
from database.db import connect  # noqa: E402
from database.models import DatasetType  # noqa: E402
from processors import export_handler, file_handler  # noqa: E402
from services import access, dataset_manager, verification_service  # noqa: E402
from services.fbr_client import FbrSourceError  # noqa: E402
from iris_bot import column_selector as cols  # noqa: E402
from app import iris_worker  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
LISTS = {DatasetType.INCOME_TAX_ATL: "Income Tax ATL", DatasetType.SALES_TAX_ATL: "Sales Tax ATL"}

app = FastAPI(title="FBR NTN Verifier")

# --- access control: this computer's browser passes; other devices (LAN/tunnel) need FBR_APP_PASSWORD ---
_throttle = access.Throttle()
AUTH_EXEMPT = {"/api/login", "/api/whoami"}
SESSION_TTL = 7 * 24 * 3600
_sessions: dict[str, float] = {}          # random token -> expiry epoch (server-side, so it can be revoked)
_sessions_lock = threading.Lock()


def _peer(request: Request) -> str | None:
    return request.client.host if request.client else None


def _new_session() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _sessions_lock:
        for t, exp in list(_sessions.items()):   # prune expired
            if exp <= now:
                _sessions.pop(t, None)
        _sessions[token] = now + SESSION_TTL
    return token


def _valid_session(token: str) -> bool:
    if not token:
        return False
    with _sessions_lock:
        exp = _sessions.get(token)
        if exp and exp > time.time():
            return True
        _sessions.pop(token, None)
        return False


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _authorized(request: Request) -> bool:
    if config.OPEN_ACCESS:                 # password gate disabled: anyone who can reach the server is in
        return True
    if access.is_local(request.headers, _peer(request)):
        return True
    return _valid_session(request.cookies.get("fbr_auth", ""))


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in AUTH_EXEMPT and not _authorized(request):
        return JSONResponse({"detail": "Sign in required."}, status_code=401)
    return await call_next(request)


@app.get("/api/whoami")
def whoami(request: Request):
    return {"authorized": _authorized(request),
            "local": access.is_local(request.headers, _peer(request)),
            "password_set": access.password_usable(config.APP_PASSWORD)}


@app.post("/api/login")
async def login(request: Request, body: dict = Body(...)):
    if access.is_local(request.headers, _peer(request)):
        return {"ok": True}
    if not access.password_usable(config.APP_PASSWORD):
        raise HTTPException(403, "Remote access is off. Set FBR_APP_PASSWORD (12+ characters) on the host "
                                 "computer and restart.")
    key = access.throttle_key(_peer(request), request.headers,
                              trust_xff=config.TRUSTED_PROXY, trust_cf=config.BEHIND_CLOUDFLARE)
    # Progressive, result-independent cost applied BEFORE verifying: a key with recent failures (or an active
    # flood) waits a growing delay. This is a real brake on guessing, not just an error-code change. It is
    # awaited (not a blocking sleep, so no worker thread is tied up) and it delays rather than denies, so a
    # correct password is never rejected because of it. A clean key waits 0 seconds.
    delay = _throttle.backoff(key)
    if delay:
        await asyncio.sleep(delay)
    if _throttle.check(key, str(body.get("password", "")), config.APP_PASSWORD):
        resp = JSONResponse({"ok": True})
        resp.set_cookie("fbr_auth", _new_session(), httponly=True, samesite="lax",
                        secure=_is_https(request), max_age=SESSION_TTL)
        return resp
    if _throttle.locked(key) or _throttle.globally_locked():
        raise HTTPException(429, "Too many failed sign-ins. Try again in 15 minutes.")
    raise HTTPException(401, "Wrong password.")


@app.post("/api/logout")
def logout(request: Request):
    with _sessions_lock:
        _sessions.pop(request.cookies.get("fbr_auth", ""), None)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("fbr_auth")
    return resp

# In-memory per-browser stores (LAN tool, small scale). Keyed by a session id the client sends back.
_bulk: dict[str, dict] = {}       # session_id -> {df, run}
_iris_uploads: dict[str, dict] = {}  # session_id -> {name, data, columns}
_iris_job: dict[str, iris_worker.IrisJob | None] = {"job": None}  # single active IRIS job
_ds_job: dict[str, object] = {"state": "idle", "messages": [], "running": False}


# ----------------------------------------------------------------- Tab 1: bulk ATL

@app.post("/api/bulk/upload")
def bulk_upload(file: UploadFile = File(...)):
    data = file.file.read()
    try:
        df = file_handler.read_input(file.filename, data)
    except file_handler.InputFileError as e:
        raise HTTPException(400, str(e))
    sid = uuid.uuid4().hex
    _bulk[sid] = {"df": df, "run": None}
    ranking = file_handler.rank_identifier_columns(df)
    return {
        "session_id": sid,
        "rows": len(df),
        "columns": [{"name": c, "score": s} for c, s in ranking],
        "detected": ranking[0][0] if ranking else None,
        "preview": df.head(20).astype(str).to_dict(orient="records"),
        "datasets": _datasets_info(),
    }


@app.post("/api/bulk/verify")
def bulk_verify(body: dict = Body(...)):
    sid = body.get("session_id")
    store = _bulk.get(sid)
    if not store:
        raise HTTPException(404, "Upload a file first.")
    column = body.get("column")
    if column not in store["df"].columns:
        raise HTTPException(400, "Choose a valid column.")
    try:
        mode = verification_service.Mode(body.get("mode", verification_service.Mode.ALL.value))
    except ValueError:
        mode = verification_service.Mode.ALL
    opts = verification_service.Options(
        income_tax=bool(body.get("income_tax", True)),
        sales_tax=bool(body.get("sales_tax", True)),
        profile=bool(body.get("profile", True)),
        mode=mode,
    )
    conn = connect()
    try:
        run = verification_service.run(conn, store["df"], column, "web-upload", opts)
    finally:
        conn.close()
    store["run"] = run
    df = export_handler.to_dataframe(run.rows)
    return {"stats": run.stats, "columns": list(df.columns),
            "rows": df.astype(str).to_dict(orient="records")}


@app.get("/api/bulk/export.{fmt}")
def bulk_export(fmt: str, session_id: str):
    store = _bulk.get(session_id)
    if not store or not store["run"]:
        raise HTTPException(404, "Run a check first.")
    run = store["run"]
    if fmt == "csv":
        return Response(export_handler.build_csv(run.rows), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="Master Report.csv"'})
    if fmt == "xlsx":
        datasets = [dict(d) for t in LISTS if (d := _active(t))]
        data = export_handler.build_excel(run.rows, run.stats, datasets)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="Master Report.xlsx"'})
    raise HTTPException(404, "Unknown format")


# ----------------------------------------------------------------- Datasets

def _active(t):
    conn = connect()
    try:
        return repo.active_dataset(conn, t)
    finally:
        conn.close()


def _datasets_info() -> list[dict]:
    out = []
    for t, name in LISTS.items():
        d = _active(t)
        out.append({"type": t.value, "name": name, "loaded": bool(d),
                    "effective_date": d["effective_date"] if d else None,
                    "record_count": d["record_count"] if d else 0,
                    "downloaded_at": d["downloaded_at"] if d else None})
    return out


@app.get("/api/datasets")
def datasets():
    return {"datasets": _datasets_info(), "update": {"running": _ds_job["running"],
            "state": _ds_job["state"], "messages": _ds_job["messages"]}}


@app.post("/api/datasets/update")
def datasets_update():
    if _ds_job["running"]:
        return {"ok": False, "message": "An update is already running."}
    _ds_job.update(running=True, state="running", messages=[])
    threading.Thread(target=_run_dataset_update, daemon=True).start()
    return {"ok": True}


def _run_dataset_update():
    conn = connect()
    try:
        for t, name in LISTS.items():
            try:
                res = dataset_manager.refresh(conn, t)
                _ds_job["messages"].append(res.message)
            except (FbrSourceError, dataset_manager.DatasetError) as e:
                _ds_job["messages"].append(f"{name} not updated: {e}")
        _ds_job["state"] = "done"
    finally:
        conn.close()
        _ds_job["running"] = False


# ----------------------------------------------------------------- Tab 2: IRIS

@app.post("/api/iris/upload")
def iris_upload(file: UploadFile = File(...)):
    data = file.file.read()
    iris_worker.WORK_DIR.mkdir(parents=True, exist_ok=True)
    preview = iris_worker.WORK_DIR / "._preview.xlsx"
    preview.write_bytes(data)
    try:
        df = iris_worker.xl.read_input(preview)
    except Exception as e:
        raise HTTPException(400, f"Could not read file: {e}")
    finally:
        preview.unlink(missing_ok=True)
    sid = uuid.uuid4().hex
    _iris_uploads[sid] = {"name": file.filename, "data": data, "columns": list(df.columns)}
    return {"session_id": sid, "columns": list(df.columns), "rows": len(df),
            "preview": df.head(3).astype(str).to_dict(orient="records")}


@app.post("/api/iris/start")
def iris_start(body: dict = Body(...)):
    if _iris_job["job"] and _iris_job["job"].state == "running":
        raise HTTPException(409, "A verification run is already active. Stop it first.")
    up = _iris_uploads.get(body.get("session_id"))
    if not up:
        raise HTTPException(404, "Upload a file first.")
    id_cols = body.get("id_cols") or []
    if not id_cols:
        raise HTTPException(400, "Pick at least one ID column.")
    import pandas as pd
    df = pd.DataFrame(columns=up["columns"])
    do_atl = bool(body.get("do_atl", True))
    do_profile = bool(body.get("do_profile", True))
    if not (do_atl or do_profile):
        raise HTTPException(400, "Enable at least one verification (ATL or Profile).")
    try:
        sel = cols.Selection(id_columns=cols.resolve_columns(df, [str(c) for c in id_cols]),
                             do_atl=do_atl, do_profile=do_profile)
        if do_atl:   # the Profile check needs no date; the ATL check does
            fixed = (body.get("fixed_date") or "").strip()
            date_col = (body.get("date_col") or "").strip()
            if fixed:
                iso = cols.parse_date(fixed)
                if not iso:
                    raise HTTPException(400, f"Date '{fixed}' is not valid (use DD/MM/YYYY).")
                sel.fixed_date = iso
            elif date_col:
                sel.date_column = cols.resolve_columns(df, [date_col])[0]
            else:
                raise HTTPException(400, "Pick a date column or enter a fixed date for the ATL check.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    job = iris_worker.start_job(up["name"], up["data"], sel)
    _iris_job["job"] = job
    return {"ok": True}


@app.post("/api/iris/stop")
def iris_stop():
    job = _iris_job["job"]
    if job:
        job.stop()
    return {"ok": True}


@app.post("/api/iris/pause")
def iris_pause():
    job = _iris_job["job"]
    if job:
        job.pause()
    return {"ok": True}


@app.post("/api/iris/resume")
def iris_resume():
    job = _iris_job["job"]
    if job:
        job.resume()
    return {"ok": True}


@app.post("/api/iris/clear")
def iris_clear():
    job = _iris_job["job"]
    if job and job.state in ("running", "paused"):
        raise HTTPException(409, "Stop the current run before clearing its data.")
    removed = iris_worker.clear_data()
    _iris_job["job"] = None
    _iris_uploads.clear()
    return {"ok": True, **removed}


@app.get("/api/iris/status")
def iris_status():
    job = _iris_job["job"]
    if not job:
        return {"state": "idle"}
    return job.snapshot()


@app.get("/api/iris/captcha")
def iris_captcha_image():
    job = _iris_job["job"]
    if not job or not job.snapshot()["captcha_pending"]:
        raise HTTPException(404, "No CAPTCHA awaiting.")
    return Response(job.captcha_image(), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/iris/captcha")
def iris_captcha_submit(body: dict = Body(...)):
    job = _iris_job["job"]
    if not job:
        raise HTTPException(404, "No active run.")
    text = iris_worker.CAPTCHA_SKIP if body.get("skip") else str(body.get("text", ""))
    ok = job.submit_captcha(text)
    return {"ok": ok}


def _iris_pdf_rels(job) -> set:
    """Archive-relative PDF paths ('atl/..', 'profile/..') generated by the current job."""
    rels = set()
    for r in (job.snapshot()["results"] if job else []):
        for k in ("atl_pdf", "profile_pdf"):
            if r.get(k):
                rels.add(r[k])
    return rels


@app.get("/api/iris/download/excel")
def iris_download_excel():
    job = _iris_job["job"]
    if not job or not job.out_path.exists():
        raise HTTPException(404, "No output yet.")
    data = iris_worker.xl.with_hyperlinks(job.out_path)   # PDF columns become clickable blue links
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{job.out_path.name}"'})


@app.get("/api/iris/download/pdfs")
def iris_download_pdfs():
    job = _iris_job["job"]
    rels = _iris_pdf_rels(job)
    if not rels:
        raise HTTPException(404, "No PDFs generated yet.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(rels):
            p = iris_worker.PDF_DIR / rel
            if p.exists():
                z.write(p, arcname=rel)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": 'attachment; filename="iris_pdfs.zip"'})


@app.get("/api/iris/download/bundle")
def iris_download_bundle():
    job = _iris_job["job"]
    if not job or not job.out_path.exists():
        raise HTTPException(404, "No output yet.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # hyperlinked sheet at the root; its links target pdfs/atl/.. and pdfs/profile/.. inside this archive
        z.writestr(job.out_path.name, iris_worker.xl.with_hyperlinks(job.out_path))
        for rel in sorted(_iris_pdf_rels(job)):
            p = iris_worker.PDF_DIR / rel
            if p.exists():
                z.write(p, arcname=f"pdfs/{rel}")
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": 'attachment; filename="iris_verification_bundle.zip"'})


@app.get("/api/iris/download/pdf/{kind}/{name}")
def iris_download_pdf(kind: str, name: str):
    if kind not in ("atl", "profile"):
        raise HTTPException(404, "PDF not found.")
    safe = Path(name).name  # strip any path components
    p = iris_worker.PDF_DIR / kind / safe
    if not p.exists() or p.suffix.lower() != ".pdf":
        raise HTTPException(404, "PDF not found.")
    return FileResponse(p, filename=safe, media_type="application/pdf")


# ----------------------------------------------------------------- static + startup

@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text(encoding="utf-8")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main() -> None:
    import uvicorn
    ip = _lan_ip()
    print("\n  FBR NTN Verifier (FastAPI)")
    print(f"  This computer:   http://127.0.0.1:8000")
    print(f"  On your network: http://{ip}:8000")
    if config.OPEN_ACCESS:
        print("  OPEN ACCESS: any device on the network can use this with no sign-in (FBR_OPEN_ACCESS=1).")
    elif access.password_usable(config.APP_PASSWORD):
        print("  Other devices sign in with FBR_APP_PASSWORD. This computer does not need it.")
    else:
        print("  WARNING: FBR_APP_PASSWORD is not set, so other devices are refused. Set it in .env for LAN use.")
    print("  Press Ctrl+C to stop.\n")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")


if __name__ == "__main__":
    main()
