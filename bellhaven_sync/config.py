"""All settings in one place. Values come from environment variables (or a .env file)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv():
    """Tiny .env reader so we don't need an extra dependency."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

SITE_URL = os.environ.get("BELLHAVEN_SITE_URL", "https://analyst-assessment-production.up.railway.app").rstrip("/")
API_URL = os.environ.get("BELLHAVEN_API_URL", SITE_URL + "/api/v1").rstrip("/")
TOKEN = os.environ.get("BELLHAVEN_TOKEN", "")

DB_PATH = Path(os.environ.get("BELLHAVEN_DB", ROOT / "data" / "bh_sync.db"))
SNAPSHOT_DIR = ROOT / "data" / "snapshots"

# The parent account every website location should sit under.
BELLHAVEN_PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Companies whose communities Bellhaven took over (from the website's About page).
# Used only as a tie-breaker when choosing which duplicate account to keep.
ACQUIRED_PARENT_NAMES = {
    "Harborview Care Group (Parent Account)",
    "Cedar Trail Communities (Parent Account)",
}

# Website wording -> CRM care_type vocabulary.
CARE_TYPE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}
CARE_TYPE_SEPARATOR = "; "

# Name similarity (0-1) above which a same-city account is treated as the same facility
# when the street address does not match (e.g. CRM holds a PO Box).
NAME_MATCH_THRESHOLD = 0.90
# Similarity above which we mention a same-city account as a "near miss" in the evidence.
NEAR_MISS_THRESHOLD = 0.50

# Safety valve for the daily run: if the scrape finds far fewer locations than last time,
# stop instead of proposing that half the portfolio has closed.
MIN_SCRAPE_RATIO = 0.8

NOTE_PREFIX = "[bh-sync]"


def crm_browser_url(account_id: str) -> str:
    return f"{SITE_URL}/crm/{TOKEN}/accounts/{account_id}"
