"""
Central configuration for ARPA_Pro.

Every setting is read here, once, at import time. In production a missing or
empty required setting raises immediately: a clinical service must never start
up quietly pointing at the wrong database or without its API key.
"""
from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

load_dotenv()

# development | production. Anything that is not exactly "production" is
# treated as development, so a typo can never silently relax the checks.
ENV = os.getenv("ARPA_ENV", "development").strip().lower()
IS_PRODUCTION = ENV == "production"


class ConfigError(RuntimeError):
    """A required setting is missing or unusable."""


def _required(name: str, dev_default: str | None = None) -> str:
    """Required in production; falls back to dev_default elsewhere."""
    value = (os.getenv(name) or "").strip()
    if value:
        return value
    if IS_PRODUCTION:
        raise ConfigError(
            f"{name} is not set. ARPA refuses to start in production without it."
        )
    if dev_default is None:
        raise ConfigError(f"{name} is not set and has no development default.")
    return dev_default


def _int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}")


def _float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {raw!r}")


# --- Database -------------------------------------------------------------
# No silent fallback to a local database in production: pointing a live
# service at an empty dev database is exactly how checks start passing
# vacuously.
DATABASE_URL = _required("ARPA_DATABASE_URL", dev_default="dbname=arpa_pro")
DB_POOL_MIN = _int("ARPA_DB_POOL_MIN", 1)
DB_POOL_MAX = _int("ARPA_DB_POOL_MAX", 10)

# --- Gemini ---------------------------------------------------------------
# Not _required(): the app must still boot and serve the database-only paths
# when the key is absent. Routes that need it return 503 (they already do).
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_SCRIBE_MODEL = os.getenv("GEMINI_SCRIBE_MODEL", GEMINI_MODEL)
# Handwriting reading is interactive: a doctor is waiting with a stylus in
# hand, so fail fast and let them type instead.
GEMINI_SCRIBE_TIMEOUT_S = _float("ARPA_GEMINI_SCRIBE_TIMEOUT_S", 8.0)
GEMINI_BRIEF_TIMEOUT_S = _float("ARPA_GEMINI_BRIEF_TIMEOUT_S", 20.0)

# --- Web ------------------------------------------------------------------
# Comma-separated list. Never "*" in production: the API is authenticated by
# cookie, and a wildcard origin would hand it to any site.
ALLOWED_ORIGINS = [
    o.strip() for o in (os.getenv("ARPA_ALLOWED_ORIGINS") or "").split(",") if o.strip()
]
SESSION_SECRET = _required("ARPA_SESSION_SECRET", dev_default="dev-only-not-a-secret")
SESSION_HOURS = _int("ARPA_SESSION_HOURS", 12)
# Cookies are marked Secure in production (HTTPS only).
COOKIE_SECURE = IS_PRODUCTION

# --- Clinical safety ------------------------------------------------------
# Allows a closed demo to run without logins. Must stay False in production;
# the check below enforces that.
AUTH_DISABLED = (os.getenv("ARPA_AUTH_DISABLED") or "").strip().lower() in {"1", "true", "yes"}

# Live brand sync calls the Eka API inside the request. Off by default: it
# makes latency unbounded and the same prescription non-reproducible.
LIVE_SYNC_DEFAULT = (os.getenv("ARPA_LIVE_SYNC_DEFAULT") or "").strip().lower() in {"1", "true", "yes"}

# Rate limit for the expensive handwriting endpoint (per session, per minute)
# and a hard daily ceiling so a loop cannot run up the Gemini bill.
SCRIBE_RATE_PER_MIN = _int("ARPA_SCRIBE_RATE_PER_MIN", 60)
SCRIBE_RATE_PER_DAY = _int("ARPA_SCRIBE_RATE_PER_DAY", 2000)

LOG_LEVEL = os.getenv("ARPA_LOG_LEVEL", "INFO").upper()
LOG_JSON = IS_PRODUCTION

# Apollo brand list (brand -> ingredients) and the ARPA formulation sheet
# (ingredients -> WHO ATC code), used by apollo_atc.py. Not in git (data_sources/).
_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_sources", "apollo")
APOLLO_CSV = os.getenv("ARPA_APOLLO_CSV", os.path.join(_DATA_DIR, "apollo_medicines.csv"))
ATC_XLSX = os.getenv("ARPA_ATC_XLSX", os.path.join(_DATA_DIR, "Final_arpa_database.xlsx"))

# The three reference workbooks (FDA CYP/transporter lists and quantitative PK,
# measured ChEMBL constants, ChEMBL pharmacodynamics). Loaded once by
# importers/import_duet_reference_data.py. Not in git (data_sources/).
DUET_REFERENCE_DIR = os.getenv(
    "ARPA_REFERENCE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_sources", "reference"),
)


def check() -> list[str]:
    """Settings that are wrong rather than merely missing. Fatal in production."""
    problems: list[str] = []
    if IS_PRODUCTION:
        if AUTH_DISABLED:
            problems.append(
                "ARPA_AUTH_DISABLED is set in production. Patient data would be "
                "served to anyone who finds the URL."
            )
        if SESSION_SECRET == "dev-only-not-a-secret":
            problems.append("ARPA_SESSION_SECRET is still the development value.")
        if len(SESSION_SECRET) < 32:
            problems.append("ARPA_SESSION_SECRET must be at least 32 characters.")
        if not ALLOWED_ORIGINS:
            problems.append("ARPA_ALLOWED_ORIGINS is empty in production.")
        if "*" in ALLOWED_ORIGINS:
            problems.append("ARPA_ALLOWED_ORIGINS must not contain '*'.")
    if DB_POOL_MIN > DB_POOL_MAX:
        problems.append("ARPA_DB_POOL_MIN is greater than ARPA_DB_POOL_MAX.")
    return problems


def enforce() -> None:
    problems = check()
    if problems:
        for p in problems:
            print(f"CONFIG ERROR: {p}", file=sys.stderr)
        raise ConfigError(f"{len(problems)} configuration problem(s); refusing to start.")
