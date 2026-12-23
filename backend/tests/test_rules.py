from datetime import UTC, datetime

import pytest

from app.tms.rules import (
    RuleError,
    is_pincode_format,
    valid_reattempt_dates,
    validate_pincode_format,
    validate_reattempt,
)

# Tuesday 22 Dec 2026
TUE = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)
# Saturday 26 Dec 2026
SAT = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)


def test_valid_dates_tuesday_window():
    dates = [d.isoformat() for d in valid_reattempt_dates(TUE)]
    assert dates == ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]


def test_valid_dates_skip_sunday():
    dates = [d.isoformat() for d in valid_reattempt_dates(SAT)]
    assert dates == ["2026-12-26", "2026-12-28", "2026-12-29"]
    assert "2026-12-27" not in dates


def test_validate_reattempt_ok():
    assert validate_reattempt("2026-12-23", "morning", now=TUE) == ("2026-12-23", "morning")


def test_sunday_rejected_with_alternatives():
    with pytest.raises(RuleError) as err:
        validate_reattempt("2026-12-27", "morning", now=SAT)
    assert err.value.code == "SUNDAY"
    assert "2026-12-28" in err.value.alternatives


def test_out_of_window_rejected():
    with pytest.raises(RuleError) as err:
        validate_reattempt("2026-12-26", "morning", now=TUE)
    assert err.value.code == "OUT_OF_WINDOW"
    assert err.value.alternatives == ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]


def test_past_date_rejected():
    with pytest.raises(RuleError) as err:
        validate_reattempt("2026-12-21", "evening", now=TUE)
    assert err.value.code == "OUT_OF_WINDOW"


def test_bad_slot():
    with pytest.raises(RuleError) as err:
        validate_reattempt("2026-12-23", "night", now=TUE)
    assert err.value.code == "BAD_SLOT"


def test_bad_date_format():
    with pytest.raises(RuleError) as err:
        validate_reattempt("tomorrow", "morning", now=TUE)
    assert err.value.code == "BAD_DATE"


@pytest.mark.parametrize(
    ("pin", "ok"),
    [("560038", True), ("110001", True), ("012345", False), ("56003", False), ("5600381", False), ("abcdef", False), ("", False)],
)
def test_pincode_format(pin, ok):
    assert is_pincode_format(pin) is ok


def test_validate_pincode_strips():
    assert validate_pincode_format(" 560038 ") == "560038"
    with pytest.raises(RuleError):
        validate_pincode_format(None)
