"""
ARPA Scribe - stylus prescription pad API (Android tablet demo).

Endpoints
  GET  /scribe                  -> tablet UI (static/scribe.html)
  POST /api/scribe/recognize    -> one handwritten line (PNG) -> medicine candidates
  POST /api/scribe/match        -> typed text (e.g. from Gboard / S Pen handwriting) -> candidates

Recognition design (safety first):
  1. Gemini reads the handwriting and returns up to 3 possible spellings.
  2. Each spelling is matched ONLY against the ARPA drug database.
  3. The doctor must tap to confirm a candidate. Nothing is auto-accepted.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import config
import ratelimit
from auth import current_user
from db import get_conn

logger = logging.getLogger("arpa.scribe")

router = APIRouter()

MAX_IMAGE_BYTES = 1_500_000
MIN_MATCH_SCORE = 0.45   # below this an ordinary candidate is not shown
WEAK_SCORE = 0.80        # at or below this, widen the search (see _near_miss_candidates)
NEAR_MISS_SCORE = 0.40   # score given to a near-miss hit: always shown as low confidence

# Characters a handwriting reader confuses. Variants are cheap to try and hit the
# fast indexed path, so "Dolo 65O" still finds "Dolo 650".
_CONFUSIONS = {"o": "0", "0": "o", "l": "1", "1": "l", "i": "1",
               "s": "5", "5": "s", "b": "6", "g": "9", "z": "2", "2": "z"}


def _confusion_variants(text: str, cap: int = 6) -> list[str]:
    """Single-character substitutions of the digits/letters a reader mixes up."""
    low = text.lower()
    out: list[str] = []
    for i, ch in enumerate(low):
        sub = _CONFUSIONS.get(ch)
        if sub:
            v = low[:i] + sub + low[i + 1:]
            if v != low and v not in out:
                out.append(v)
        if len(out) >= cap:
            break
    return out


class HandwritingUnreadable(Exception):
    """Gemini answered, but not with anything we could parse.

    This used to return an empty list, which is indistinguishable from "the
    line was blank" -- so on the tablet a failed read looked like an empty
    chip row, with nothing telling the doctor to write again or type.
    """


class RecognizeRequest(BaseModel):
    image: str = Field(..., description="PNG as data URL or raw base64; one handwritten medicine line")


class MatchRequest(BaseModel):
    text: str = Field(..., min_length=2, max_length=80)


def _db_url() -> str:
    return os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")


def _decode_png(data: str) -> bytes:
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Image is not valid base64.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image too large for one line.")
    if not raw.startswith(b"\x89PNG"):
        raise HTTPException(status_code=400, detail="Image must be PNG.")
    return raw


def _read_handwriting(png: bytes) -> list[str]:
    """Ask Gemini for up to 3 possible readings of one handwritten medicine line."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY not set in .env")

    from google import genai
    from google.genai import types

    class Readings(BaseModel):
        readings: list[str]

    prompt = (
        "The image is one line from a doctor's handwritten prescription in India. "
        "It contains ONE medicine: a brand name (e.g. Dolo 650, Pan 40, Augmentin 625) "
        "or a generic name (e.g. paracetamol), sometimes with a strength or form like Tab/Cap/Syp. "
        "Return up to 3 possible readings, most likely first. Keep the strength number if written. "
        "Drop dosing instructions like 1-0-1, BD, TDS, x5d. "
        "If the line is blank or not a medicine, return an empty list. Never guess a drug that is not written."
    )
    # Explicit timeout: a doctor is standing there with a stylus. Fail fast and
    # let them type rather than holding a worker open on a slow call.
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=int(config.GEMINI_SCRIBE_TIMEOUT_S * 1000)
        ),
    )
    resp = client.models.generate_content(
        model=config.GEMINI_SCRIBE_MODEL,
        contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Readings,
            temperature=0.0,
        ),
    )
    try:
        parsed = json.loads(resp.text or "{}")
    except json.JSONDecodeError:
        logger.warning("handwriting reader returned unparseable output")
        raise HandwritingUnreadable("The reader returned an unexpected response.")
    out: list[str] = []
    for r in parsed.get("readings", [])[:3]:
        r = str(r).strip()
        if len(r) >= 2 and r.lower() not in (x.lower() for x in out):
            out.append(r)
    return out


def _composition_map(cur: psycopg.Cursor, product_ids: list[str]) -> dict[str, str]:
    if not product_ids:
        return {}
    cur.execute(
        """
        SELECT pi.product_id,
               STRING_AGG(
                   TRIM(i.generic_name::text || ' ' || COALESCE(
                       TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM pi.strength_value::text))
                       || CASE WHEN COALESCE(pi.strength_unit,'') <> '' THEN ' ' || pi.strength_unit ELSE '' END,
                       '')),
                   ' + ' ORDER BY i.generic_name)
        FROM product_ingredients pi
        JOIN ingredients i ON i.ingredient_id = pi.ingredient_id
        WHERE pi.product_id = ANY(%s) AND pi.is_active = TRUE
        GROUP BY pi.product_id
        """,
        (product_ids,),
    )
    return {pid: comp for pid, comp in cur.fetchall()}


def _near_miss_candidates(cur: psycopg.Cursor, text: str, limit: int) -> list[dict]:
    """Brands the ordinary search misses because the reading is a near-miss spelling.

    Trigram similarity drops below its threshold for an inserted letter
    ("azitral" vs "Azithral" scores 0.27), so the right brand disappears from the
    list entirely. This adds brands whose first word is within one edit of the
    reading, plus word_similarity hits. They are returned at a deliberately low
    score so the UI marks them low-confidence and the doctor must choose.
    Requires the fuzzystrmatch extension; returns [] without it.
    """
    first = re.split(r"[\s-]+", text.strip().lower())[0]
    if len(first) < 4:
        return []
    SELECT_COLS = """
        SELECT p.product_id, p.brand_name::text, COALESCE(p.manufacturer, 'Unknown'),
               COALESCE(p.dosage_form, p.product_type, 'Unknown')
        FROM drug_products p
    """
    rows: list[tuple] = []

    # a) brands whose first word is within one edit of the reading (needs fuzzystrmatch)
    try:
        cur.execute(
            SELECT_COLS + """
            WHERE levenshtein_less_equal(split_part(LOWER(p.brand_name::text), ' ', 1), %(first)s, 1) <= 1
            ORDER BY LENGTH(p.brand_name::text), p.brand_name
            LIMIT %(limit)s
            """,
            {"first": first, "limit": limit},
        )
        rows += cur.fetchall()
    except psycopg.errors.UndefinedFunction:
        cur.connection.rollback()  # extension not installed; the next query still helps

    # b) brands containing a word close to the reading
    cur.execute(
        SELECT_COLS + """
        WHERE LOWER(p.brand_name::text) %%> %(q)s
        ORDER BY word_similarity(%(q)s, LOWER(p.brand_name::text)) DESC,
                 LENGTH(p.brand_name::text), p.brand_name
        LIMIT %(limit)s
        """,
        {"q": text.strip().lower(), "limit": limit},
    )
    rows += cur.fetchall()

    out: dict[str, dict] = {}
    for r in rows:
        out.setdefault(r[0], {
            "kind": "brand", "product_id": r[0], "label": r[1], "dosage_form": r[3],
            "manufacturer": r[2], "match_score": NEAR_MISS_SCORE, "from_reading": text,
            "near_miss": True,
        })
    return list(out.values())[:limit]


def _strength_bonus(reading: str, label: str) -> float:
    """Reward a candidate whose name carries the same strength number as the reading.

    "Thyronorn 50" should offer Thyronorm 50 mcg ahead of the 25/75/100 strengths;
    picking the wrong strength is a dosing error, so the number is worth ranking on.
    """
    nums = set(re.findall(r"\d+", reading))
    if not nums:
        return 0.0
    label_nums = set(re.findall(r"\d+", label))
    return 0.06 if nums & label_nums else 0.0


def _match_readings(readings: list[str], limit: int = 4) -> list[dict]:
    """Match readings against the ARPA database. Best score per product wins."""
    from app import find_brand_candidates, resolve_direct_ingredient  # lazy: avoids circular import

    best: dict[str, dict] = {}
    generics: list[dict] = []
    with get_conn() as conn:
        with conn.cursor() as cur:
            for rank, text in enumerate(readings):
                penalty = 0.03 * rank  # later readings are less likely
                variants = [text] + (_confusion_variants(text) if rank == 0 else [])
                for vi, variant in enumerate(variants):
                    for c in find_brand_candidates(cur, variant, limit=limit):
                        # A hit found only after fixing a misread character is not
                        # as trustworthy as one from the reading as written.
                        score = round(max(0.0, c["match_score"] - penalty - (0.10 if vi else 0.0)), 2)
                        if score < MIN_MATCH_SCORE:
                            continue
                        prev = best.get(c["product_id"])
                        if not prev or score > prev["match_score"]:
                            best[c["product_id"]] = {
                                "kind": "brand",
                                "product_id": c["product_id"],
                                "label": c["brand_name"],
                                "dosage_form": c["dosage_form"],
                                "manufacturer": c["manufacturer"],
                                "match_score": score,
                                "from_reading": variant if vi else text,
                                "near_miss": False,
                            }
                if not generics:
                    g = resolve_direct_ingredient(cur, text)
                    if g and g.get("composition"):
                        generics.append({
                            "kind": "generic",
                            "product_id": None,
                            "label": g["composition"][0]["generic_name"],
                            "dosage_form": "Generic molecule",
                            "manufacturer": "",
                            # app.resolve_direct_ingredient always reports 1.0, even for fuzzy hits,
                            # so score exact spellings 1.0 and fuzzy ones 0.75.
                            "match_score": round(
                                (1.0 if g["composition"][0]["generic_name"].lower() == text.lower() else 0.75)
                                - penalty, 2),
                            "from_reading": text,
                        })
            # Nothing confident found: widen the search so the right brand is at
            # least offered, instead of the doctor seeing only wrong neighbours.
            top = max((c["match_score"] for c in best.values()), default=0.0)
            if top <= WEAK_SCORE and readings:
                for nm in _near_miss_candidates(cur, readings[0], limit + 2):
                    best.setdefault(nm["product_id"], nm)

            show = limit if top > WEAK_SCORE else limit + 2
            primary = readings[0] if readings else ""
            for cand in best.values():
                cand["match_score"] = round(
                    min(1.0, cand["match_score"] + _strength_bonus(primary, cand["label"])), 2
                )
            ranked = sorted(best.values(), key=lambda x: (-x["match_score"], len(x["label"])))[:show]
            comps = _composition_map(cur, [c["product_id"] for c in ranked])
    for c in ranked:
        c["composition"] = comps.get(c["product_id"], "")
    for g in generics:
        g["composition"] = g["label"]
        g.setdefault("near_miss", False)
    return (ranked + generics)[: show + 1]


@router.get("/scribe", include_in_schema=False)
def serve_scribe():
    from app import STATIC_DIR
    page = STATIC_DIR / "scribe.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="static/scribe.html not found")
    return FileResponse(page)


@router.get("/pad", include_in_schema=False)
def serve_pad():
    """The new prescribing pad. scribe.html stays untouched at /scribe so the
    working demo keeps working while this one is being tried out."""
    from app import STATIC_DIR
    page = STATIC_DIR / "pad.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="static/pad.html not found")
    return FileResponse(page)


@router.post("/api/scribe/recognize")
def scribe_recognize(body: RecognizeRequest, user: dict = Depends(current_user)):
    # Every call here is an image sent to Gemini, so it costs money: cap it per
    # account so a loop in the tablet UI cannot run up a bill overnight.
    ratelimit.check(
        f"scribe:{user.get('user_id')}",
        config.SCRIBE_RATE_PER_MIN,
        config.SCRIBE_RATE_PER_DAY,
    )
    t0 = time.perf_counter()
    png = _decode_png(body.image)
    try:
        readings = _read_handwriting(png)
    except HTTPException:
        raise
    except HandwritingUnreadable as exc:
        # 422, not 502: the service answered, we just could not use it. The UI
        # shows "could not read - write again or type".
        raise HTTPException(
            status_code=422,
            detail=f"Could not read that line. Write it again, or type the name. ({exc})",
        )
    except Exception as exc:
        logger.error("handwriting service error: %s", exc, exc_info=True)
        raise HTTPException(status_code=502, detail=f"Handwriting service error: {type(exc).__name__}")
    t1 = time.perf_counter()
    candidates = _match_readings(readings) if readings else []
    t2 = time.perf_counter()
    return {
        "readings": readings,
        "candidates": candidates,
        "needs_confirmation": True,
        "timing_ms": {"handwriting": round((t1 - t0) * 1000), "match": round((t2 - t1) * 1000)},
    }


@router.post("/api/scribe/match")
def scribe_match(body: MatchRequest, user: dict = Depends(current_user)):
    t0 = time.perf_counter()
    text = body.text.strip()
    candidates = _match_readings([text])
    return {
        "readings": [text],
        "candidates": candidates,
        "needs_confirmation": True,
        "timing_ms": {"handwriting": 0, "match": round((time.perf_counter() - t0) * 1000)},
    }
