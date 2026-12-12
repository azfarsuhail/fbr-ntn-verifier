"""Drive the IRIS Active Taxpayer List (Income Tax) form and save an evidence PDF per row.

Selectors verified live on 2026-12-12 against https://iris.fbr.gov.pk/#verifications:
  Parameter Type  custom select; open .select-box__current, click option label[for="1"]=NTN / [for="2"]=CNIC
  Registration No #regNo   (maxlength is set from the chosen type, so pick the type first)
  Date            #date    (HTML date input, value = yyyy-mm-dd)
  CAPTCHA image   canvas.captcha-canvas (200x30) -> element screenshot -> PNG bytes
  CAPTCHA input   .R2C2C1-Body input[placeholder="Enter "]
  Refresh         app-captcha-for-ovs button
  Verify          .verifyBTN button
  Result          .FLIPPER .back result card, rendered as label:value pairs (NOT a <table>):
                    Registration No / Name / Business Name / Filing Status / Filing Status Checking Date;
                    "No record exists" when the taxpayer is not on the list.
"""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PwTimeout

_OPTION_ID = {"NTN": "1", "CNIC": "2"}
# FBR renders an alert for a bad CAPTCHA; these fragments mark "try again".
_CAPTCHA_FAIL = re.compile(r"captcha|invalid|incorrect|not\s*match", re.I)


@dataclass
class Form:
    """One IRIS verification form. Both forms reuse the same widgets (verified live 2026-12-12); only the tab
    scope and the Date field differ — ATL is '.TAB.ATL-IT' with a Date, Profile Inquiry is '.TAB.TPI' without."""
    scope: str
    menu: str            # sidebar label (clicked by visible text)
    has_date: bool
    kind: str            # "atl" | "profile"

    def sel(self) -> dict:
        s = self.scope
        return {
            "select_current": f"{s} .select-box__current",
            "option": lambda n: f"{s} .select-box__list label[for='{n}']",
            "regno": f"{s} #regNo",
            "date": f"{s} #date",
            "canvas": f"{s} canvas.captcha-canvas",
            "captcha_input": f'{s} .R2C2C1-Body input[placeholder="Enter "]',
            "refresh": f"{s} app-captcha-for-ovs button",
            "verify": f"{s} .verifyBTN button",
        }


ATL_FORM = Form(".TAB.ATL-IT", "Active Taxpayer List (Income Tax)", True, "atl")
PROFILE_FORM = Form(".TAB.TPI", "Taxpayer Profile Inquiry", False, "profile")


@dataclass
class IrisResult:
    status: str = ""                       # Active / Inactive / Not Found / Error / Captcha Failed
    taxpayer_name: str = ""
    business_name: str = ""
    registration_no: str = ""
    checking_date: str = ""                # "Filing Status Checking Date" IRIS echoed back
    rows: list[tuple[str, str]] = field(default_factory=list)  # label/value pairs, for the evidence PDF
    note: str = ""
    raw_ok: bool = False                   # True if IRIS returned a real result (not a captcha/timeout error)


@dataclass
class ProfileResult:
    status: str = ""                       # OK / Not Found / Error / Captcha Failed
    fields: dict = field(default_factory=dict)          # "Profile_<Name>" -> value (known labels + extras)
    branches: list = field(default_factory=list)        # [[sr, name, address, activity], ...]
    rows: list[tuple[str, str]] = field(default_factory=list)  # label/value for the evidence PDF
    note: str = ""
    raw_ok: bool = False


def open_form(page: Page, url: str, nav_timeout_s: int) -> None:
    """Initial navigation; lands on the ATL (Income Tax) form."""
    page.goto(url, wait_until="domcontentloaded", timeout=nav_timeout_s * 1000)
    goto_form(page, ATL_FORM, nav_timeout_s)


def goto_form(page: Page, form: "Form", nav_timeout_s: int) -> None:
    """Switch to a verification form via the left sidebar (menu by visible text) and wait for its fields."""
    page.wait_for_selector(f"text={form.menu}", timeout=nav_timeout_s * 1000)
    page.click(f"text={form.menu}")
    page.wait_for_selector(form.sel()["regno"], timeout=nav_timeout_s * 1000)


def _select_param_type(page: Page, sel: dict, param_type: str) -> None:
    page.click(sel["select_current"])
    page.click(sel["option"](_OPTION_ID[param_type]), timeout=5000)


def fill_row(page: Page, param_type: str, reg_no: str, iso_date: str | None = None,
             form: "Form" = ATL_FORM) -> None:
    sel = form.sel()
    _select_param_type(page, sel, param_type)
    page.fill(sel["regno"], "")
    page.fill(sel["regno"], reg_no)
    if form.has_date and iso_date:
        # HTML date input takes yyyy-mm-dd; clear first so the default date is replaced.
        page.fill(sel["date"], "")
        page.fill(sel["date"], iso_date)


def captcha_png(page: Page, form: "Form" = ATL_FORM) -> bytes:
    return page.locator(form.sel()["canvas"]).screenshot()


def refresh_captcha(page: Page, form: "Form" = ATL_FORM) -> None:
    page.click(form.sel()["refresh"])
    page.wait_for_timeout(600)


def fill_captcha(page: Page, text: str, form: "Form" = ATL_FORM) -> None:
    sel = form.sel()
    page.fill(sel["captcha_input"], "")
    page.fill(sel["captcha_input"], text)


# Find the result card by CONTENT, not by class name (IRIS's markup varies): it's the smallest element that
# contains BOTH "Registration No" and "Filing Status". The left form has "Registration No" but never
# "Filing Status", so it's excluded, and the smallest-match rule skips the card+footer wrapper.
_RESULT_JS = r"""() => {
    const want = (s) => /Registration No/i.test(s) && /Filing Status/i.test(s);
    let best = null, bestLen = Infinity;
    for (const el of document.querySelectorAll('div,section,table,td,li,span,p,article,main,dl,form,fieldset')) {
        const tc = el.textContent || '';
        if (tc.length < bestLen && want(tc)) { best = el; bestLen = tc.length; }
    }
    if (best) {
        const rows = Array.from(best.querySelectorAll('tr')).map(tr => {
            const cells = tr.querySelectorAll('td,th');
            return cells.length >= 2 ? [cells[0].innerText.trim(), cells[1].innerText.trim()] : null;
        }).filter(Boolean);
        return { text: (best.innerText || best.textContent || '').trim(), rows };
    }
    if (/No record exists/i.test(document.body ? document.body.textContent || '' : '')) {
        return { text: 'No record exists', rows: [] };
    }
    return { text: '', rows: [] };
}"""


def result_dom_debug(page: Page, scope: str = ".TAB.ATL-IT") -> str:
    """Structure only (tag#id.class, NO text/values) around the result area, so a residual parse miss can be
    fixed without ever logging a taxpayer's name or CNIC."""
    try:
        return page.evaluate(r"""(scope) => {
            const out = [];
            const walk = (el, d) => {
                if (d > 4 || out.length > 45) return;
                for (const c of el.children) {
                    const cls = (c.className && c.className.toString() || '').trim().slice(0, 50);
                    out.push('  '.repeat(d) + c.tagName.toLowerCase()
                             + (c.id ? '#' + c.id : '') + (cls ? '.' + cls.replace(/\s+/g, '.') : ''));
                    walk(c, d + 1);
                }
            };
            walk(document.querySelector(scope) || document.body, 0);
            return out.join('\n');
        }""", scope) or "(no structure)"
    except Exception as e:
        return f"(debug failed: {e})"

# Longest labels first so "Business Name" wins over "Name" and the date label over "Filing Status".
_LABELS = [
    ("Filing Status Checking Date", "checking_date"),
    ("Business Name", "business_name"),
    ("Filing Status", "filing_status"),
    ("Registration No", "registration_no"),
    ("Name", "name"),
]
_LABEL_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k, _ in _LABELS) + r")\b\s*:?", re.I)
_RESULT_READY = re.compile(r"filing\s*status|registration\s*no|no\s*record\s*exists", re.I)


def _await_submit(page: Page, sel: dict, result_timeout_s: int) -> tuple[str, str]:
    """Click Verify and wait for the outcome. Returns (state, message): 'done' (form reset = success),
    'captcha' (bad CAPTCHA alert), or 'error' (timeout/other). A successful Verify clears #regNo — a
    content-independent signal that also fires when two consecutive rows have identical results."""
    dialog_text = {"msg": ""}
    page.once("dialog", lambda d: (dialog_text.update(msg=d.message), d.accept()))
    page.click(sel["verify"])
    deadline = time.monotonic() + result_timeout_s
    while time.monotonic() < deadline:
        if dialog_text["msg"]:
            break
        done = page.evaluate("(s) => { const e = document.querySelector(s); return !e || !e.value; }", sel["regno"])
        if done:
            return "done", ""
        page.wait_for_timeout(300)
    msg = dialog_text["msg"]
    if msg and _CAPTCHA_FAIL.search(msg):
        return "captcha", msg
    return "error", msg or "No result rendered before timeout"


def _read_card_text(page: Page, finder_js: str, ready_re: re.Pattern, timeout_s: int = 10) -> tuple[str, list]:
    """Poll the result card (found by content) until it shows the expected labels; the card can lag the
    form reset on slow rows."""
    text, rows = "", []
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        data = page.evaluate(finder_js)
        text, rows = data.get("text", ""), data.get("rows", [])
        if ready_re.search(text):
            break
        page.wait_for_timeout(250)
    return text, rows


def submit_and_read(page: Page, result_timeout_s: int, form: "Form" = ATL_FORM) -> IrisResult:
    """ATL (Income Tax) form: Verify, then read the Active-Taxpayer result card."""
    state, msg = _await_submit(page, form.sel(), result_timeout_s)
    if state == "captcha":
        return IrisResult(status="Captcha Failed", note=msg)
    if state == "error":
        return IrisResult(status="Error", note=msg)
    text, rows = _read_card_text(page, _RESULT_JS, _RESULT_READY)
    return _read_result(text, [(str(a), str(b)) for a, b in rows])


def submit_and_read_profile(page: Page, result_timeout_s: int, form: "Form" = PROFILE_FORM) -> ProfileResult:
    """Taxpayer Profile Inquiry form: Verify, then read the full profile card + branch table."""
    state, msg = _await_submit(page, form.sel(), result_timeout_s)
    if state == "captcha":
        return ProfileResult(status="Captcha Failed", note=msg)
    if state == "error":
        return ProfileResult(status="Error", note=msg)
    data = {"text": "", "pairs": [], "branches": [], "found": False}
    deadline = time.monotonic() + 10          # the card can lag the form reset on slow rows
    while time.monotonic() < deadline:
        data = page.evaluate(_PROFILE_JS)
        if data.get("found") or _PROFILE_READY.search(data.get("text", "")):
            break
        page.wait_for_timeout(250)
    return _parse_profile(data)


def _parse_fields(text: str) -> dict:
    """Pull label:value pairs out of the card's text. Each value runs from after its label to the next label."""
    slug = {k.lower(): s for k, s in _LABELS}
    marks = [(m.start(), m.end(), m.group(1).lower()) for m in _LABEL_RE.finditer(text)]
    out: dict[str, str] = {}
    for i, (_s, e, label) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        value = text[e:end].strip(" \t\r\n:|").split("\n")[0].strip()
        key = slug.get(label)
        if key and key not in out:          # first occurrence wins
            out[key] = value
    return out


def _read_result(text: str, rows: list[tuple[str, str]]) -> IrisResult:
    f = _parse_fields(text)
    if not f and rows:                       # legacy table layout, if IRIS ever reverts to one
        f = {k.strip().rstrip(":").lower().replace(" ", "_"): v for k, v in rows}
        f.setdefault("checking_date", f.get("filing_status_checking_date", ""))
    if not f:
        if re.search(r"no\s*record\s*exists", text, re.I):
            return IrisResult(status="Not Found", note="No record exists", raw_ok=True)
        return IrisResult(status="Error", note="Result pane empty")
    status = _status_text(f.get("filing_status", ""))
    pairs = [("Registration No", f.get("registration_no", "")), ("Name", f.get("name", "")),
             ("Business Name", f.get("business_name", "")), ("Filing Status", f.get("filing_status", "") or status),
             ("Filing Status Checking Date", f.get("checking_date", ""))]
    return IrisResult(
        status=status,
        taxpayer_name=f.get("name", ""),
        business_name=f.get("business_name", ""),
        registration_no=f.get("registration_no", ""),
        checking_date=f.get("checking_date", ""),
        rows=pairs,                          # all five labels, so the fallback PDF matches FBR's layout
        raw_ok=True,
    )


def _status_text(v: str) -> str:
    low = v.strip().lower()
    if not low:
        return "Unknown"
    if "in-active" in low or "inactive" in low or "non" in low:
        return "Inactive"
    if "active" in low:
        return "Active"
    return v.strip()


# ---------------- Taxpayer Profile Inquiry ----------------
# Same strategy as ATL: find the card by content (it has "Reference No" + "Category", which the form lacks),
# pull label:value pairs (DOM 2-column rows preferred, else a positional text parse of known labels), and
# serialize the Business/Branch table. Unknown labels are still captured as Profile_<label> (dynamic fallback).
_PROFILE_JS = r"""() => {
    const want = (s) => /Reference No/i.test(s) && /Category/i.test(s);
    let card = null, cardLen = Infinity;
    for (const el of document.querySelectorAll('div,section,table,td,li,span,p,article,main,dl,fieldset')) {
        const tc = el.textContent || '';
        if (tc.length < cardLen && want(tc)) { card = el; cardLen = tc.length; }
    }
    if (!card) {
        if (/No record exists/i.test(document.body ? document.body.textContent || '' : '')) {
            return { text: 'No record exists', pairs: [], branches: [], found: false };
        }
        return { text: '', pairs: [], branches: [], found: false };
    }
    // Classify EACH row on its own — the top fields and the Business/Branch table often share one <table>,
    // so excluding the whole table would drop the fields too. A branch data row has a numeric Sr. in cell 0;
    // a field row is a label + exactly one value (label | value | maybe-empty-trailing-cell).
    const pairs = [], branches = [];
    for (const tr of card.querySelectorAll('tr')) {
        const cells = Array.from(tr.querySelectorAll('td,th')).map(td => td.innerText.trim());
        const nonEmpty = cells.filter(x => x).length;
        if (cells.length >= 3 && /^\d+$/.test(cells[0])) {
            branches.push(cells);                                           // branch data row (Sr. numeric)
        } else if (cells.length >= 2 && cells[0] && !/^\d+$/.test(cells[0]) && nonEmpty === 2) {
            pairs.push([cells[0], cells.slice(1).find(x => x) || '']);      // field row: label + its value
        }
    }
    for (const dt of card.querySelectorAll('dt')) {                          // non-table fallback
        const dd = dt.nextElementSibling;
        if (dd) pairs.push([dt.innerText.trim(), dd.innerText.trim()]);
    }
    // top-fields text only (cut before the branch table) for the positional fallback parser
    let text = card.innerText.trim();
    const cut = text.search(/Business\s*\/?\s*Branch\s*Name|Principal Activity/i);
    if (cut > 0) text = text.slice(0, cut);
    return { text, pairs, branches, found: true };
}"""
_PROFILE_READY = re.compile(r"reference\s*no|registration\s*status|category|no\s*record\s*exists", re.I)

# Known labels (longest/most-specific first so the alternation doesn't match a shorter one inside a longer).
_PROFILE_LABELS = [
    ("Registered for Sales Tax", "Registered_For_Sales_Tax"),
    ("PP/REG/INC No", "PP_REG_INC_No"),
    ("Registration Status", "Registration_Status"),
    ("Registration No", "Registration_No"),
    ("Reference No", "Reference_No"),
    ("Registered On", "Registered_On"),
    ("Tax Office", "Tax_Office"),
    ("Category", "Category"),
    ("Address", "Address"),
    ("Email", "Email"),
    ("STRN", "STRN"),
    ("Name", "Name"),
    ("Cell", "Cell"),
]


def _parse_labeled(text: str, label_pairs: list) -> dict:
    """Generic positional label:value parser → {slug: value}. Value runs from after a label to the next one,
    with internal whitespace/newlines collapsed to single spaces (profile addresses wrap over lines)."""
    label_re = re.compile(r"\b(" + "|".join(re.escape(k) for k, _ in label_pairs) + r")\b\s*:?", re.I)
    slug = {k.lower(): s for k, s in label_pairs}
    marks = [(m.start(), m.end(), m.group(1).lower()) for m in label_re.finditer(text)]
    out: dict[str, str] = {}
    for i, (_s, e, label) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        value = re.sub(r"\s+", " ", text[e:end]).strip(" :|").strip()
        key = slug.get(label)
        if key and key not in out:
            out[key] = value
    return out


def _slugify(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", label.strip().rstrip(":")).strip("_")


def _parse_profile(data: dict) -> ProfileResult:
    text = data.get("text", "")
    pairs = data.get("pairs") or []
    branches = data.get("branches") or []
    if not data.get("found"):
        if re.search(r"no\s*record\s*exists", text, re.I):
            return ProfileResult(status="Not Found", note="No record exists", raw_ok=True)
        return ProfileResult(status="Error", note="Profile pane empty")

    known_slug = {k.lower(): s for k, s in _PROFILE_LABELS}
    label_for = {s: k for k, s in _PROFILE_LABELS}
    fields: dict[str, str] = {}
    display_rows: list[tuple[str, str]] = []

    def put(label: str, value: str, slug: str | None = None):
        label = (label or "").strip().rstrip(":.").strip()   # FBR writes "PP/REG/INC No." with a trailing dot
        if not label or not re.search(r"[A-Za-z]", label) or len(label) > 45:
            return
        s = slug or known_slug.get(label.lower()) or _slugify(label)
        col = "Profile_" + s
        if col not in fields:
            fields[col] = (value or "").strip()
            display_rows.append((label, (value or "").strip()))

    for k, v in pairs:                       # 1) clean DOM pairs (known + extras)
        put(k, v)
    for slug, value in _parse_labeled(text, _PROFILE_LABELS).items():   # 2) fill gaps from the card text
        col = "Profile_" + slug
        if col not in fields and value:
            fields[col] = value
            display_rows.append((label_for.get(slug, slug), value))

    names, addrs, acts, serialized = [], [], [], []
    for b in branches:
        nm = b[1] if len(b) > 1 else ""
        ad = b[2] if len(b) > 2 else ""
        ac = b[3] if len(b) > 3 else ""
        if nm:
            names.append(nm)
        if ad:
            addrs.append(ad)
        if ac:
            acts.append(ac)
        serialized.append(" — ".join(c for c in b[1:] if c))   # drop the Sr column from the serialization
    fields["Profile_Branches_Count"] = str(len(branches))
    fields["Profile_Business_Names"] = " | ".join(names)
    fields["Profile_Business_Addresses"] = " | ".join(addrs)
    fields["Profile_Principal_Activities"] = " | ".join(acts)
    fields["Profile_All_Branches"] = " ; ".join(f"{i + 1}) {s}" for i, s in enumerate(serialized))

    status = fields.get("Profile_Registration_Status") or "OK"
    known_cols = {"Profile_" + s for _, s in _PROFILE_LABELS}
    note = "" if any(fields.get(c) for c in known_cols) else "Profile fields not parsed"
    return ProfileResult(status=status, fields=fields, branches=branches, rows=display_rows,
                         note=note, raw_ok=True)


# ---------------- evidence PDF ----------------
# Clicking IRIS's printer icon opens a print window (about:blank) holding FBR's own letterhead template and
# calls window.print()/window.close(); the worker neutralises both (context.add_init_script) so the window
# stays open. We then render THAT window to PDF so the saved file is FBR's real printout, not a lookalike.

_PDF_MARGIN = {"top": "10mm", "bottom": "10mm", "left": "10mm", "right": "10mm"}


def _print_selectors(scope: str) -> list[str]:
    return [
        f'{scope} [title*="print" i]',
        f'{scope} [aria-label*="print" i]',
        f'{scope} .FLIPPER [class*="print" i]',
        f'{scope} .FLIPPER a[class*="print" i], {scope} .FLIPPER button[class*="print" i]',
    ]


def _click_print(page: Page, scope: str) -> bool:
    for sel in _print_selectors(scope):
        loc = page.locator(sel).first
        try:
            if loc.count() and loc.is_visible():
                loc.click(timeout=2000)
                return True
        except Exception:
            continue
    return False


def print_controls_debug(page: Page, scope: str = ".TAB.ATL-IT") -> str:
    """Structure-only (no taxpayer values) dump of clickable controls in the result card, so the printer
    selector can be confirmed when capture falls back. Button/link/icon markup holds no CNIC/name text."""
    try:
        return page.evaluate(
            """(scope) => Array.from(document.querySelectorAll(
                   scope + ' .FLIPPER button, ' + scope + ' .FLIPPER a, ' + scope + ' .FLIPPER i, '
                   + scope + ' [title], ' + scope + ' [class*="print" i]'))
                   .slice(0, 20).map(e => e.outerHTML.replace(/\\s+/g, ' ').slice(0, 140)).join('\\n')""",
            scope,
        ) or "(no controls found)"
    except Exception as e:
        return f"(debug failed: {e})"


def save_pdf(page: Page, pdf_path: Path, result, title: str = "Active Taxpayer List (Income Tax)",
             scope: str = ".TAB.ATL-IT") -> str:
    """Save the evidence PDF. Returns 'real' if it captured IRIS's own print output, 'rebuilt' if it fell
    back to a reproduced layout, or '' on total failure. Works for an IrisResult or a ProfileResult
    (both expose .rows and .status)."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    # Preferred: capture IRIS's real print window.
    try:
        with page.context.expect_page(timeout=6000) as popup:
            if not _click_print(page, scope):
                raise RuntimeError("no print control found")
        view = popup.value
        try:
            try:
                view.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                view.wait_for_load_state("load", timeout=2000)
            view.wait_for_timeout(400)          # let FBR logos paint
            view.pdf(path=str(pdf_path), format="A4", print_background=True, margin=_PDF_MARGIN)
            return "real"
        finally:
            try:
                view.close()
            except Exception:
                pass
    except Exception:
        pass
    # Fallback: reproduce the FBR print layout (clearly not the original — no official logo).
    doc = _pdf_html(title, result.rows, result.status == "Not Found")
    pdf_page = page.context.new_page()
    try:
        pdf_page.set_content(doc, wait_until="load")
        pdf_page.pdf(path=str(pdf_path), format="A4", print_background=True, margin=_PDF_MARGIN)
        return "rebuilt"
    except Exception:
        try:
            pdf_page.screenshot(path=str(pdf_path.with_suffix(".png")), full_page=True)
        except Exception:
            return ""
        return ""
    finally:
        pdf_page.close()


_SMS_NOTE = ("You can also check your Active Taxpayer Status (ATL status) by sending SMS, type "
             "ATL &lt;space&gt; Registration Number (e.g. ATL 1234567890123) and send SMS to 9966.")


def _pdf_html(title: str, rows: list[tuple[str, str]], not_found: bool) -> str:
    printed_on = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    body_rows = "".join(
        f'<tr><td class="LEFT">{html.escape(t)}</td><td class="RIGHT">{html.escape(v)}</td></tr>'
        for t, v in rows
    ) or '<tr><td style="padding:10px;">No record exists</td></tr>'
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>FBR Active Taxpayer Verification</title>
<style>*{{font-family:'Roboto',Arial,sans-serif}} body{{margin:0;color:#111}}
.wrap{{padding:24px}} h4{{text-align:center;font-size:20px;margin:8px 0}}
.printed{{text-align:right;font-size:13px;margin:0 2px 12px}}
table{{width:100%;font-size:14px;border-collapse:collapse}}
td{{border-bottom:1px solid #e6e6e6;padding:7px 4px}} td.LEFT{{font-weight:bold;width:45%}}
.head{{text-align:center;font-size:22px;font-weight:bold;color:#0b5d3b}}
.sub{{text-align:center;font-size:12px;color:#555;margin-bottom:10px}}
.sms{{font-size:13px;color:#333;margin-top:18px;line-height:1.5}}</style></head>
<body><div class="wrap">
<div class="head">Federal Board of Revenue</div>
<div class="sub">Online Verification System</div>
<h4>{html.escape(title)}</h4>
<div class="printed"><b>Printed On:</b> {printed_on}</div>
<table>{body_rows}</table>
<div class="sms">{_SMS_NOTE}</div>
</div></body></html>"""
