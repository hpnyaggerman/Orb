"""Mood-fragment and interactive-fragment CRUD routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ...core import DECISION_COLUMNS, RESERVED_FRAGMENT_IDS
from ...core.utils import match_folded
from ...database import (
    InteractiveFragmentReorderLaneMismatch,
    create_interactive_fragment,
    create_mood_fragment,
    delete_interactive_fragment,
    delete_mood_fragment,
    get_interactive_fragment,
    get_interactive_fragments,
    get_mood_fragments,
    reorder_interactive_fragments,
    update_interactive_fragment,
    update_mood_fragment,
)
from ..fragments import DecisionProblems, checked_interactive_write
from ..schemas import (
    InteractiveFragmentCreate,
    InteractiveFragmentReorder,
    InteractiveFragmentUpdate,
    MoodFragmentCreate,
    MoodFragmentUpdate,
)

router = APIRouter()


def _missing_profile(error: Exception) -> HTTPException | None:
    """The 404 for a profile that names no endpoint, or None for any other failure."""
    return HTTPException(status_code=404, detail="Profile not found") if "FOREIGN KEY constraint failed" in str(error) else None


def _checked(payload: dict, existing: dict[str, Any] | None = None) -> dict:
    try:
        return checked_interactive_write(payload, existing)
    except DecisionProblems as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


# Mood Fragments --


@router.get("/api/fragments")
async def api_list_mood_fragments():
    return await get_mood_fragments()


@router.post("/api/fragments")
async def api_create_mood_fragment(data: MoodFragmentCreate):
    taken = match_folded(data.id, [row["id"] for row in await get_mood_fragments()])
    if taken is not None:
        raise HTTPException(status_code=400, detail=f"Mood fragment ID '{data.id}' is read as the existing '{taken}'")
    return await create_mood_fragment(data.model_dump())


@router.put("/api/fragments/{fid}")
async def api_update_mood_fragment(fid: str, data: MoodFragmentUpdate):
    result = await update_mood_fragment(fid, data.model_dump(exclude_none=True))
    if not result:
        raise HTTPException(status_code=404, detail="Mood fragment not found")
    return result


@router.delete("/api/fragments/{fid}")
async def api_delete_mood_fragment(fid: str):
    if not await delete_mood_fragment(fid):
        raise HTTPException(status_code=404, detail="Mood fragment not found or is built-in")
    return {"ok": True}


# Interactive Fragments --


@router.get("/api/interactive-fragments")
async def api_list_interactive_fragments():
    return await get_interactive_fragments()


@router.post("/api/interactive-fragments")
async def api_create_interactive_fragment(data: InteractiveFragmentCreate):
    reserved = match_folded(data.id, sorted(RESERVED_FRAGMENT_IDS))
    if reserved is not None:
        raise HTTPException(status_code=400, detail=f"'{data.id}' is read as the reserved fragment ID '{reserved}'")
    taken = match_folded(data.id, [row["id"] for row in await get_interactive_fragments()])
    if taken is not None:
        raise HTTPException(status_code=400, detail=f"Interactive fragment ID '{data.id}' is read as the existing '{taken}'")
    try:
        result = await create_interactive_fragment(_checked(data.model_dump()))
    except Exception as error:
        if (missing := _missing_profile(error)) is not None:
            raise missing from error
        raise
    if not result:
        raise HTTPException(status_code=500, detail="Failed to create interactive fragment")
    return result


@router.put("/api/interactive-fragments/reorder")
async def api_reorder_interactive_fragments(data: InteractiveFragmentReorder):
    try:
        placed = await reorder_interactive_fragments(data.ids)
    except InteractiveFragmentReorderLaneMismatch as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if placed is None:
        raise HTTPException(status_code=404, detail="One or more interactive fragments no longer exist")
    return {"sort_orders": placed}


@router.put("/api/interactive-fragments/{fid}")
async def api_update_interactive_fragment(fid: str, data: InteractiveFragmentUpdate):
    existing = await get_interactive_fragment(fid)
    if not existing:
        raise HTTPException(status_code=404, detail="Interactive fragment not found")
    # For legacy fields, null means "not supplied". Decision fields use null to
    # clear values such as the threshold when switching to roll mode.
    payload = {
        key: value
        for key, value in data.model_dump(exclude_unset=True).items()
        if value is not None or key in DECISION_COLUMNS or key == "profile_endpoint_id"
    }
    payload = _checked(payload, dict(existing))
    try:
        result = await update_interactive_fragment(fid, payload)
    except Exception as error:
        if (missing := _missing_profile(error)) is not None:
            raise missing from error
        raise
    if not result:
        raise HTTPException(status_code=404, detail="Interactive fragment not found")
    return result


@router.delete("/api/interactive-fragments/{fid}")
async def api_delete_interactive_fragment(fid: str):
    if not await delete_interactive_fragment(fid):
        raise HTTPException(status_code=404, detail="Interactive fragment not found")
    return {"ok": True}
