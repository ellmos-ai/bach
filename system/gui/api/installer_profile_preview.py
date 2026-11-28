"""Authenticated GET surface for selection-only installer profile previews."""
from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from hub._services.installer_profile_preview_service import preview_selection_profile

router = APIRouter(tags=["installer-preview"])
_PROFILE_ID = re.compile(r"[a-z][a-z0-9-]{0,79}\Z")


@router.get("/installer/profiles/{profile_id}/preview")
def get_installer_profile_preview(profile_id: str, request: Request) -> dict:
    """Return a read-only selection preview; this endpoint cannot install."""
    from .unified_api import _require_memory_device

    _require_memory_device(request)
    if not _PROFILE_ID.fullmatch(profile_id):
        raise HTTPException(status_code=422, detail="Ungültige Profil-ID")
    return preview_selection_profile(profile_id)



@router.get("/installer/onboarding/preview")
def get_onboarding_preview(
    request: Request,
    edition: Literal["bach", "ocean"] = "ocean",
    step: Literal["all", "1", "2", "3", "4"] = "all",
    extent: Literal["rinnsal", "bach", "meer"] = "bach",
    tier: Literal["full-ocean", "ocean-dev", "ocean-admin"] = "full-ocean",
) -> dict:
    """Return the native onboarding plan without applying configuration."""
    from .unified_api import _require_memory_device

    _require_memory_device(request)
    try:
        from ellmos_installer.onboarding import build_onboarding_plan
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="installer_onboarding_unavailable") from exc

    return build_onboarding_plan(edition=edition, step=step, extent_profile=extent, tier=tier)
