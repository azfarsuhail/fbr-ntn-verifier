"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = document.createElement(tag);
  Object.assign(n, props);
  for (const k of kids) n.append(k);
  return n;
};
async function api(path, opts) {
  const r = await fetch(path, opts);
  if (r.status === 401) { showLogin(); throw new Error("Sign in required."); }
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  return (r.headers.get("content-type") || "").includes("application/json") ? r.json() : r;
}
const jpost = (path, body) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function badgeClass(v) {
  if (["Active", "Registered", "Verified"].includes(v)) return "green";
  if (["Not Found", "Pending", "Skipped"].includes(v)) return "amber";
  if (["Inactive", "Not Registered", "Failed", "Captcha Failed", "Error"].includes(v)) return "red";
  return "gray";
}
const sClass = (v) => "s-" + String(v).replace(/[^A-Za-z]/g, "");

function headRow(headers) {
  const tr = el("tr");
  headers.forEach((h) => tr.append(el("th", { textContent: h })));
  return el("thead", {}, tr);
}
function tableFrom(columns, rows, statusCols = []) {
  const table = el("table");
  table.append(headRow(columns));
  const tb = el("tbody");
  for (const row of rows) {
    const tr = el("tr");
    for (const c of columns) {
      const td = el("td", { textContent: row[c] == null ? "" : String(row[c]) });
      if (statusCols.includes(c)) td.className = sClass(row[c]);
      tr.append(td);
    }
    tb.append(tr);
  }
  table.append(tb);
  return table;
}

// -------------------- tabs --------------------
document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("is-active", x === t));
    document.querySelectorAll(".panel").forEach((p) =>
      p.classList.toggle("is-active", p.id === "tab-" + t.dataset.tab));
  }));

// ==================== TAB 1: BULK ====================
let bulkSession = null;

async function loadDatasets() {
  try {
    const d = await api("/api/datasets");
    renderDatasets(d);
  } catch (e) { $("datasets-list").textContent = "Could not load dataset status."; }
}
function renderDatasets(d) {
  const box = $("datasets-list");
  box.textContent = "";
  for (const ds of d.datasets) {
    const label = ds.loaded ? "Loaded" : "Not loaded";
    const cls = ds.loaded ? "green" : "red";
    const info = ds.loaded ? ` published ${ds.effective_date}, ${ds.record_count.toLocaleString()} IDs` : "";
    box.append(el("div", { className: "dataset" },
      el("strong", { textContent: ds.name }),
      el("span", { className: "badge " + cls, textContent: label }),
      el("span", { className: "hint", textContent: info })));
  }
  $("datasets-msg").textContent = (d.update && d.update.messages || []).join("  |  ");
  $("btn-update-lists").disabled = d.update && d.update.running;
}
$("btn-update-lists").addEventListener("click", async () => {
  $("datasets-msg").textContent = "Checking FBR for newer lists. The Income Tax list can take several minutes.";
  await jpost("/api/datasets/update", {});
  const poll = setInterval(async () => {
    const d = await api("/api/datasets");
    renderDatasets(d);
    if (!(d.update && d.update.running)) clearInterval(poll);
  }, 2000);
});

$("bulk-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  $("bulk-upload-msg").className = "msg";
  $("bulk-upload-msg").textContent = "Reading file...";
  try {
    const fd = new FormData();
    fd.append("file", file);
    const d = await api("/api/bulk/upload", { method: "POST", body: fd });
    bulkSession = d.session_id;
    renderDatasets({ datasets: d.datasets, update: {} });
    const sel = $("bulk-column");
    sel.textContent = "";
    for (const c of d.columns)
      sel.append(el("option", { value: c.name, textContent: `${c.name}  (match ${c.score.toFixed(2)})` }));
    if (d.detected) sel.value = d.detected;
    $("bulk-preview").textContent = "";
    $("bulk-preview").append(tableFrom(Object.keys(d.preview[0] || {}), d.preview));
    $("bulk-config-card").classList.remove("hidden");
    $("bulk-upload-msg").textContent = `${d.rows} rows loaded.`;
    $("bulk-upload-msg").className = "msg ok";
  } catch (err) {
    $("bulk-upload-msg").textContent = err.message;
    $("bulk-upload-msg").className = "msg err";
  }
});

let bulkCols = [], bulkRows = [];
const BULK_STATUS_COLS = ["Income Tax ATL Status", "Sales Tax Registration", "Sales Tax ATL Status", "Profile Verification"];

$("btn-run").addEventListener("click", async () => {
  $("btn-run").disabled = true;
  $("btn-run").textContent = "Checking...";
  try {
    const d = await jpost("/api/bulk/verify", {
      session_id: bulkSession,
      column: $("bulk-column").value,
      income_tax: $("opt-it").checked,
      sales_tax: $("opt-st").checked,
      profile: $("opt-profile").checked,
      mode: $("bulk-mode").value,
    });
    bulkCols = d.columns; bulkRows = d.rows;
    renderStats($("bulk-stats"), d.stats);
    renderBulkResults();
    $("bulk-results-card").classList.remove("hidden");
  } catch (err) {
    alert(err.message);
  } finally {
    $("btn-run").disabled = false;
    $("btn-run").textContent = "Run check";
  }
});

function renderStats(box, stats) {
  box.textContent = "";
  for (const [k, v] of Object.entries(stats))
    box.append(el("div", { className: "stat" },
      el("div", { className: "n", textContent: v }), el("div", { className: "k", textContent: k })));
}

function filterBulk(rows) {
  const f = $("bulk-filter").value;
  const get = (r, c) => r[c] || "";
  const preds = {
    "All": () => true,
    "Income tax active": (r) => get(r, "Income Tax ATL Status") === "Active",
    "Not on income tax ATL": (r) => ["Inactive", "Not Found"].includes(get(r, "Income Tax ATL Status")),
    "Sales tax active": (r) => get(r, "Sales Tax ATL Status") === "Active",
    "Unverified": (r) => get(r, "Profile Verification") === "Pending" ||
      get(r, "Income Tax ATL Status") === "Unknown" || get(r, "Sales Tax ATL Status") === "Unknown",
    "Failed": (r) => get(r, "Profile Verification") === "Failed" || /error|invalid|no .* dataset/i.test(get(r, "Error / Remarks")),
  };
  let out = rows.filter(preds[f] || (() => true));
  const q = $("bulk-search").value.trim().toLowerCase();
  if (q) out = out.filter((r) => Object.values(r).some((v) => String(v).toLowerCase().includes(q)));
  return out;
}
function renderBulkResults() {
  const box = $("bulk-results");
  box.textContent = "";
  box.append(tableFrom(bulkCols, filterBulk(bulkRows), BULK_STATUS_COLS));
}
$("bulk-filter").addEventListener("change", renderBulkResults);
$("bulk-search").addEventListener("input", renderBulkResults);
$("btn-xlsx").addEventListener("click", () => window.location = `/api/bulk/export.xlsx?session_id=${bulkSession}`);
$("btn-csv").addEventListener("click", () => window.location = `/api/bulk/export.csv?session_id=${bulkSession}`);

// ==================== TAB 2: IRIS ====================
let irisSession = null, irisPoll = null, captchaBusy = false;

$("iris-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  $("iris-upload-msg").className = "msg";
  $("iris-upload-msg").textContent = "Reading file...";
  try {
    const fd = new FormData();
    fd.append("file", file);
    const d = await api("/api/iris/upload", { method: "POST", body: fd });
    irisSession = d.session_id;
    for (const id of ["iris-id1", "iris-id2", "iris-datecol"]) {
      const sel = $(id);
      const keep = id === "iris-id2" ? [el("option", { value: "", textContent: "(none)" })] : [];
      sel.textContent = "";
      keep.forEach((o) => sel.append(o));
      d.columns.forEach((c) => sel.append(el("option", { value: c, textContent: c })));
    }
    $("iris-preview").textContent = "";
    $("iris-preview").append(tableFrom(d.columns, d.preview));
    $("iris-config-card").classList.remove("hidden");
    $("iris-upload-msg").textContent = `${d.rows} rows loaded.`;
    $("iris-upload-msg").className = "msg ok";
  } catch (err) {
    $("iris-upload-msg").textContent = err.message;
    $("iris-upload-msg").className = "msg err";
  }
});

$("iris-do-atl").addEventListener("change", () => {
  $("iris-date-fieldset").style.display = $("iris-do-atl").checked ? "" : "none";
});

$("btn-iris-start").addEventListener("click", async () => {
  const idCols = [$("iris-id1").value];
  if ($("iris-id2").value) idCols.push($("iris-id2").value);
  const doAtl = $("iris-do-atl").checked, doProfile = $("iris-do-profile").checked;
  const body = { session_id: irisSession, id_cols: idCols, do_atl: doAtl, do_profile: doProfile };
  if (doAtl) {
    const mode = document.querySelector('input[name="iris-datemode"]:checked').value;
    if (mode === "fixed") body.fixed_date = $("iris-fixeddate").value;
    else body.date_col = $("iris-datecol").value;
  }
  $("iris-start-msg").className = "msg";
  $("iris-start-msg").textContent = "Starting the browser on the host computer...";
  try {
    await jpost("/api/iris/start", body);
    $("iris-run-card").classList.remove("hidden");
    $("iris-start-msg").textContent = "";
    startIrisPolling();
  } catch (err) {
    $("iris-start-msg").textContent = err.message;
    $("iris-start-msg").className = "msg err";
  }
});
$("btn-iris-stop").addEventListener("click", () => jpost("/api/iris/stop", {}));
$("btn-iris-pause").addEventListener("click", () => jpost("/api/iris/pause", {}));
$("btn-iris-resume").addEventListener("click", () => jpost("/api/iris/resume", {}));
$("btn-iris-clear").addEventListener("click", async () => {
  if (!confirm("Delete the current/unfinished output sheet and all generated PDFs? This cannot be undone.")) return;
  $("iris-clear-msg").className = "msg";
  $("iris-clear-msg").textContent = "Clearing...";
  try {
    const d = await jpost("/api/iris/clear", {});
    $("iris-clear-msg").className = "msg ok";
    $("iris-clear-msg").textContent = `Cleared ${d.work} sheet(s) and ${d.pdfs} PDF(s). Upload a file to start fresh.`;
    $("iris-run-card").classList.add("hidden");
    $("iris-config-card").classList.add("hidden");
    if (irisPoll) { clearInterval(irisPoll); irisPoll = null; }
  } catch (err) {
    $("iris-clear-msg").className = "msg err";
    $("iris-clear-msg").textContent = err.message;
  }
});

function startIrisPolling() {
  if (irisPoll) clearInterval(irisPoll);
  irisPoll = setInterval(refreshIris, 1000);
  refreshIris();
}
async function refreshIris() {
  let s;
  try { s = await api("/api/iris/status"); } catch (_) { return; }
  if (s.state === "idle") return;
  const c = s.counts || {};
  renderStats($("iris-stats"), {
    "Verified": c.verified || 0, "Skipped dummy": c.skipped_dummy || 0,
    "Failed": c.failed || 0, "Remaining": c.remaining || 0, "Total": s.total || 0,
  });
  const running = !["done", "stopped", "error"].includes(s.state);
  $("btn-iris-pause").classList.toggle("hidden", !running || s.paused);
  $("btn-iris-resume").classList.toggle("hidden", !running || !s.paused);
  $("btn-iris-stop").classList.toggle("hidden", !running);
  const cur = s.current || {};
  $("iris-current").textContent = s.paused ? `Paused (row ${cur.row || "-"})`
    : (cur.row ? `Row ${cur.row}: ${cur.type || ""} ${cur.id || ""}`
               : (s.state === "running" ? "Working..." : `State: ${s.state}`));

  renderCaptcha(s);

  const cols = ["row", "type", "id", "status", "date", "registration", "name", "business", "checking_date",
                "profile_name", "profile_category", "profile_status", "profile_branches", "atl_pdf", "profile_pdf"];
  const head = ["Row", "Type", "ID", "ATL Status", "ATL Date", "Reg No", "Name", "Business", "Checking Date",
                "Profile Name", "Category", "Profile Status", "Branches", "ATL PDF", "Profile PDF"];
  const box = $("iris-results"); box.textContent = "";
  const table = el("table");
  table.append(headRow(head));
  const tb = el("tbody");
  for (const r of s.results) {
    const tr = el("tr");
    cols.forEach((k) => {
      if (k === "atl_pdf" || k === "profile_pdf") {
        const td = el("td");
        if (r[k]) td.append(el("a", { href: `/api/iris/download/pdf/${r[k]}`,
          textContent: k === "atl_pdf" ? "ATL PDF" : "Profile PDF", target: "_blank" }));
        tr.append(td);
      } else {
        const td = el("td", { textContent: r[k] == null ? "" : String(r[k]) });
        if (k === "status" || k === "profile_status") td.className = sClass(r[k]);
        tr.append(td);
      }
    });
    tb.append(tr);
  }
  table.append(tb); box.append(table);

  $("iris-log").textContent = (s.log || []).join("\n");
  $("iris-log").scrollTop = $("iris-log").scrollHeight;

  if (["done", "stopped", "error"].includes(s.state)) {
    clearInterval(irisPoll); irisPoll = null;
    if (s.error) $("iris-current").textContent = "Error: " + s.error;
  }
}

function renderCaptcha(s) {
  const panel = $("iris-captcha");
  if (s.captcha_pending) {
    if (panel.classList.contains("hidden")) {
      $("iris-captcha-img").src = "/api/iris/captcha?ts=" + Date.now();
      $("iris-captcha-input").value = "";
      $("iris-captcha-input").focus();
    }
    panel.classList.remove("hidden");
  } else {
    panel.classList.add("hidden");
  }
}
async function submitCaptcha(payload) {
  if (captchaBusy) return;
  captchaBusy = true;
  try { await jpost("/api/iris/captcha", payload); } finally { captchaBusy = false; }
}
$("btn-captcha-submit").addEventListener("click", () => {
  submitCaptcha({ text: $("iris-captcha-input").value });
  $("iris-captcha").classList.add("hidden");
});
$("iris-captcha-input").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btn-captcha-submit").click(); });
$("btn-captcha-refresh").addEventListener("click", () => submitCaptcha({ text: "" }));
$("btn-captcha-skip").addEventListener("click", () => { submitCaptcha({ skip: true }); $("iris-captcha").classList.add("hidden"); });
$("btn-iris-bundle").addEventListener("click", () => window.location = "/api/iris/download/bundle");
$("btn-iris-xlsx").addEventListener("click", () => window.location = "/api/iris/download/excel");
$("btn-iris-pdfs").addEventListener("click", () => window.location = "/api/iris/download/pdfs");

// -------------------- auth --------------------
function showLogin(msg) {
  $("login-overlay").classList.remove("hidden");
  if (msg) $("login-err").textContent = msg;
  $("login-pass").focus();
}
async function init() {
  let who;
  try { who = await (await fetch("/api/whoami")).json(); } catch (_) { return; }
  if (who.authorized && !who.local) $("btn-logout").classList.remove("hidden");
  if (who.authorized) { loadDatasets(); return; }
  if (!who.password_set) {
    $("login-msg").textContent =
      "Remote access is off. Set FBR_APP_PASSWORD (12 or more characters) on the host computer and restart.";
    $("login-pass").classList.add("hidden");
    $("btn-login").classList.add("hidden");
  }
  showLogin();
}
async function doLogin() {
  $("login-err").textContent = "";
  const r = await fetch("/api/login", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: $("login-pass").value }),
  });
  if (r.ok) {
    $("login-overlay").classList.add("hidden");
    $("login-pass").value = "";
    loadDatasets();
    return;
  }
  let detail = "Sign in failed.";
  try { detail = (await r.json()).detail || detail; } catch (_) {}
  $("login-err").textContent = detail;
}
$("btn-login").addEventListener("click", doLogin);
$("login-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
$("btn-logout").addEventListener("click", async () => {
  await fetch("/api/logout", { method: "POST" });
  location.reload();
});

init();
