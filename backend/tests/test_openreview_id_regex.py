import logging

import pytest
from pydantic import ValidationError

from app.schemas.auth import OPENREVIEW_ID_PATTERN, SignupRequest


@pytest.mark.parametrize(
    "openreview_id",
    [
        "~First_Last1",
        "~Jane_Smith42",
        "~Eugenio_Herrera-Berg1",
        "~Tomás_Vergara_Browne1",
        "~François_Léger1",
        "~Søren_Kierkegaard1",
        "~周_树人1",
        "~Mahdi_S._Hosseini1",
        "~Jean-François_Godbout1",
    ],
)
def test_real_shapes_of_ids_pass(openreview_id: str) -> None:
    assert OPENREVIEW_ID_PATTERN.match(openreview_id) is not None


@pytest.mark.parametrize(
    "openreview_id",
    [
        "First_Last1",
        "~",
        "",
        "~First Last1",
        "~First/Last1",
        "~First\\Last1",
        "~First\x00Last1",
        "~" + "a" * 101,
    ],
)
def test_what_cannot_be_an_id_is_refused(openreview_id: str) -> None:
    assert OPENREVIEW_ID_PATTERN.match(openreview_id) is None


def test_whether_an_id_exists_is_left_to_openreview() -> None:
    """Shapes we never saw are not refused here; OpenReview answers for them."""
    for openreview_id in ["~First_Last", "~1First1", "~_First1", "~O'Brien_Pat1"]:
        assert OPENREVIEW_ID_PATTERN.match(openreview_id) is not None


def test_surrounding_spaces_from_a_paste_are_dropped() -> None:
    request = SignupRequest(email="a@mcgill.ca", openreview_id=" ~Jane_Smith42 ")
    assert request.openreview_id == "~Jane_Smith42"


def test_a_malformed_id_is_logged(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="app.schemas.auth"):
        with pytest.raises(ValidationError):
            SignupRequest(email="a@mcgill.ca", openreview_id="Jane_Smith42")
    assert any("malformed_openreview_id" in r.getMessage() for r in caplog.records)
