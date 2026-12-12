"""Application settings. Override any value with an environment variable or a .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _path(name: str, default: Path) -> Path:
    p = Path(os.getenv(name, str(default)))
    p.mkdir(parents=True, exist_ok=True)
    return p


DATA_DIR = _path("FBR_DATA_DIR", BASE_DIR / "data")
ATL_INCOME_DIR = _path("FBR_ATL_INCOME_DIR", DATA_DIR / "atl_income")
ATL_SALES_DIR = _path("FBR_ATL_SALES_DIR", DATA_DIR / "atl_sales_tax")
EXPORT_DIR = _path("FBR_EXPORT_DIR", BASE_DIR / "exports")
DB_PATH = Path(os.getenv("FBR_DB_PATH", str(DATA_DIR / "fbr_verifier.db")))
LOG_PATH = DATA_DIR / "app.log"
LOG_LEVEL = os.getenv("FBR_LOG_LEVEL", "INFO").upper()

# Required before the app can be used through Cloudflare Tunnel or any other proxy (12+ characters).
APP_PASSWORD = os.getenv("FBR_APP_PASSWORD", "")

# Set to 1/true to drop the password gate entirely: EVERY device that can reach this server gets in with no
# sign-in. Only safe on a trusted private LAN — never expose such an instance to the internet or a tunnel.
OPEN_ACCESS = os.getenv("FBR_OPEN_ACCESS", "").strip().lower() in ("1", "true", "yes")

# Set to 1/true only when the app sits behind YOUR OWN reverse proxy that sets X-Forwarded-For. It lets the
# login rate-limiter key on that header. Leave off otherwise, so a forwarded header is never trusted.
TRUSTED_PROXY = os.getenv("FBR_TRUSTED_PROXY", "").strip().lower() in ("1", "true", "yes")

# Set to 1/true only when the app is actually deployed behind Cloudflare. Then, and only then, the login
# rate-limiter trusts Cf-Connecting-Ip (which Cloudflare sets). Off by default, since any client can forge
# Cloudflare headers when the app is reached directly.
BEHIND_CLOUDFLARE = os.getenv("FBR_BEHIND_CLOUDFLARE", "").strip().lower() in ("1", "true", "yes")

# Official FBR sources (verified 2026-12-11).
# fbr.gov.pk "Download Active Taxpayer List (ATL)" page links these as Downloads/?id=3901 (IT) and id=77772 (ST),
# which 301-redirect to the files below. No login or CAPTCHA is required on these public links.
ATL_INCOME_URL = os.getenv("FBR_ATL_INCOME_URL", "https://download.fbr.gov.pk/IT/ATL_IT.xlsx")
ATL_SALES_URL = os.getenv("FBR_ATL_SALES_URL", "https://download.fbr.gov.pk/ST/ATL_ST.xlsx")
ATL_DOWNLOAD_PAGE = "https://www.fbr.gov.pk/download-atl/132041"
IRIS_VERIFICATIONS_URL = "https://iris.fbr.gov.pk/#verifications"

HTTP_TIMEOUT = (15, 60)  # connect, read seconds
HTTP_MAX_RETRIES = int(os.getenv("FBR_HTTP_MAX_RETRIES", "30"))  # FBR's server drops long transfers; we resume
HTTP_RETRY_DELAY = float(os.getenv("FBR_HTTP_RETRY_DELAY", "3"))
USER_AGENT = "fbr-ntn-verifier/1.0 (local batch verification tool)"

MAX_INPUT_RECORDS = int(os.getenv("FBR_MAX_INPUT_RECORDS", "1000"))
