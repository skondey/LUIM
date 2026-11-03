"""API routers. Each module exposes ``router``; :func:`ddi_ai.api.main.create_app` includes :data:`ROUTERS`.

Every route declares exactly one access Policy (Req 7.8): public routes with
``@policy(PUBLIC)``, others with ``Depends(require(...))`` or
``Depends(require_user(...))``. The startup check
(:func:`ddi_ai.access.registry.enforce_route_policies`) fails in dev/test when
one is missing.
"""

from __future__ import annotations

from fastapi import APIRouter

from ddi_ai.api.routers import (
    access,
    admin,
    assistant,
    auth,
    billing,
    catalogue,
    courses,
    legal,
    me,
    media,
    privacy,
    programs,
    runs,
    voice,
    voice_upload,
    voice_verification,
)

ROUTERS: tuple[APIRouter, ...] = (
    auth.router,
    me.router,
    access.router,
    billing.router,  # paid-access task 9.14
    catalogue.router,  # paid-access task 10.1
    media.router,
    courses.router,
    runs.router,
    programs.router,  # paid-access task 10.7 (Program_Builder estimate, start, approval)
    voice.router,
    voice_upload.router,  # task 31.2
    voice_verification.router,  # live verification, Req 11.2
    privacy.router,  # paid-access tasks 13.1, 13.7
    legal.router,  # paid-access task 13.7
    assistant.router,  # paid-access task 14.9
    admin.router,  # paid-access task 11.7
)

__all__ = [
    "ROUTERS",
    "access",
    "admin",
    "assistant",
    "auth",
    "billing",
    "catalogue",
    "courses",
    "legal",
    "me",
    "media",
    "privacy",
    "programs",
    "runs",
    "voice",
    "voice_upload",
    "voice_verification",
]
