"""
Apollo brand -> ATC lookup API, with the doctor's selection.

Endpoints
  GET  /apollo                     -> selection page (static/apollo.html)
  GET  /api/apollo/search?q=...    -> brand choices, each with its ATC resolution
  GET  /api/apollo/product/{id}    -> one product with its ATC resolution
  POST /api/apollo/confirm         -> the doctor's pick (+ ATC choice where needed)

Nothing here is auto-accepted: search always returns needs_confirmation=true,
and confirm refuses an ATC code that is not one of that ingredient's options or
an ingredient left unchosen. See apollo_atc.py for the matching rules.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from apollo_atc import Catalogue, get_catalogue
from auth import current_user

logger = logging.getLogger("arpa.apollo")

router = APIRouter()


def _catalogue() -> Catalogue:
    try:
        return get_catalogue()
    except Exception as exc:
        # Loud, not silent: the page shows this text in its red strip.
        logger.error("Apollo/ATC data could not be loaded: %s", exc, exc_info=True)
        raise HTTPException(status_code=503,
                            detail=f"Apollo/ATC data could not be loaded: {exc}")


class ConfirmRequest(BaseModel):
    product_id: str = Field(min_length=3, max_length=40)
    # component index (as a string, JSON keys are strings) -> chosen ATC code
    selections: dict[str, str] = Field(default_factory=dict)


@router.get("/apollo", include_in_schema=False)
def serve_apollo_page():
    from app import STATIC_DIR
    page = STATIC_DIR / "apollo.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="static/apollo.html not found")
    return FileResponse(page)


@router.get("/api/apollo/search")
def apollo_search(q: str = Query(..., min_length=1, max_length=120),
                  limit: int = Query(8, ge=1, le=25),
                  user: dict = Depends(current_user)):
    return _catalogue().search_brand(q, limit=limit)


@router.get("/api/apollo/product/{product_id}")
def apollo_product(product_id: str, user: dict = Depends(current_user)):
    try:
        return _catalogue().describe(product_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="No such Apollo product.")


@router.post("/api/apollo/confirm")
def apollo_confirm(body: ConfirmRequest, user: dict = Depends(current_user)):
    cat = _catalogue()
    if body.product_id not in cat.products:
        raise HTTPException(status_code=404, detail="No such Apollo product.")
    try:
        sel = {int(k): v for k, v in body.selections.items()}
    except ValueError:
        raise HTTPException(status_code=422, detail="selections keys must be component numbers.")
    result = cat.confirm(body.product_id, sel)
    if not result["ok"]:
        raise HTTPException(status_code=422, detail=" ".join(result["problems"]))
    result["confirmed_by"] = user.get("email") or user.get("user_id")
    logger.info("apollo confirm: %s -> %s by %s", result["drug_name"], result["atc_codes"],
                result["confirmed_by"])
    return result
