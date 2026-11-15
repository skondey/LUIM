"""Task 2.1: the Logo plate rule (design Part C). Example tests only; Property 56 is task 2.2."""

from __future__ import annotations

from ddi_ai.branding.contrast import ratio
from ddi_ai.branding.plate import BLACK, WHITE, logo_plate, logo_plate_for, plate_candidates

TOKENS = {"text": "#F6F3ED", "background": "#070a10"}


def test_no_plate_when_rep_reaches_3_to_1_on_surface() -> None:
    assert ratio("#edcf8b", "#070a10") >= 3.0
    assert logo_plate_for("#edcf8b", "#070a10", TOKENS) is None


def test_first_passing_candidate_is_used() -> None:
    # A dark navy Logo on the dark default background needs a plate; the light text token wins.
    assert ratio("#081a45", "#070a10") < 3.0
    assert logo_plate_for("#081a45", "#070a10", TOKENS) == "#f6f3ed"


def test_candidate_order_is_respected() -> None:
    # Both #ffffff and #f6f3ed pass against navy; the earlier one in the list is chosen.
    assert logo_plate("#081a45", "#070a10", ["#ffffff", "#f6f3ed"]) == WHITE


def test_failing_candidates_fall_back_to_better_of_white_and_black() -> None:
    # #777777 is about 4.48:1 on white and 4.69:1 on black.
    assert logo_plate("#777777", "#777777", ["#777777"]) == BLACK
    assert logo_plate("#3a3a3a", "#3a3a3a", []) == WHITE


def test_plate_candidates_order_and_case() -> None:
    assert plate_candidates(TOKENS) == ["#f6f3ed", "#070a10", WHITE, BLACK]


def test_returned_plate_is_lower_case() -> None:
    assert logo_plate("#081a45", "#070a10", ["#FFFFFF"]) == "#ffffff"
