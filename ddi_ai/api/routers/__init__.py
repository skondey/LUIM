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
    branding,
    catalogue,
    courses,
    learning,
    legal,
    me,
    media,
    practice_exam,
    privacy,
    programs,
    quiz_grading,
    runs,
    search,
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
    practice_exam.router,  # luim task 7.1 (practice-exam runs)
    quiz_grading.router,  # luim task 7.2 (server-side quiz grading)
    voice.router,
    voice_upload.router,  # task 31.2
    voice_verification.router,  # live verification, Req 11.2
    privacy.router,  # paid-access tasks 13.1, 13.7
    legal.router,  # paid-access task 13.7
    assistant.router,  # paid-access task 14.9
    admin.router,  # paid-access task 11.7
    branding.router,  # luim task 4.1 (Org_Branding, overrides, Brand_Assets)
    learning.router,  # luim task 5.7 (completions, events, stats, Saved_List, goals, Certificates)
    search.router,  # luim task 5.7 (header Search_Box)
)

__all__ = [
    "ROUTERS",
    "access",
    "admin",
    "assistant",
    "auth",
    "billing",
    "branding",
    "catalogue",
    "courses",
    "learning",
    "legal",
    "me",
    "media",
    "practice_exam",
    "privacy",
    "programs",
    "quiz_grading",
    "runs",
    "search",
    "voice",
    "voice_upload",
    "voice_verification",
]
