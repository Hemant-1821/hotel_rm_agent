"""Tool-layer tests: input validation, query construction, and derived metrics.

The database is replaced with a FakeDB so these run without Postgres; they
assert on the SQL each tool sends and on how it turns rows into metrics.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from tools import (
    get_as_of_otb,
    get_block_vs_transient_mix,
    get_otb_summary,
    get_pickup_delta,
    get_segment_mix,
)
from tools import pickup_delta as pickup_module
from tools.as_of_otb import _parse_as_of_utc

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
VIEWS = {"vw_all_posted", "vw_stay_night_base", "vw_segment_stay_night"}


# ── Semantic-layer invariants ────────────────────────────────────────────────

def test_tools_never_query_raw_fact_table():
    for path in TOOLS_DIR.glob("*.py"):
        src = path.read_text()
        assert not re.search(r"\bfrom\s+public\.reservations\b", src, re.I), path.name
        assert not re.search(r"\bjoin\s+public\.reservations\b", src, re.I), path.name


def test_no_raw_sql_tool_is_exported():
    import tools

    assert set(tools.__all__) == {
        "get_otb_summary",
        "get_segment_mix",
        "get_pickup_delta",
        "get_as_of_otb",
        "get_block_vs_transient_mix",
    }
    for tool in (get_otb_summary, get_segment_mix, get_pickup_delta,
                 get_as_of_otb, get_block_vs_transient_mix):
        assert not any("sql" in arg.lower() or "query" in arg.lower() for arg in tool.args)


@pytest.mark.parametrize("tool", [get_otb_summary, get_segment_mix,
                                  get_block_vs_transient_mix])
@pytest.mark.parametrize("bad_month", ["2026-13", "2026-7", "July", "2026/07", ""])
def test_month_tools_reject_malformed_stay_month(tool, bad_month):
    with pytest.raises(ValueError, match="YYYY-MM"):
        tool.func(stay_month=bad_month)


# ── get_otb_summary ──────────────────────────────────────────────────────────

def test_otb_summary_default_uses_base_view_and_half_open_month(fake_db):
    db = fake_db("tools.otb_summary", [(10, 4, 12, 1500.0, 1800.0)])
    out = get_otb_summary.func("2025-12")

    sql, params = db.queries[0]
    assert "vw_stay_night_base" in sql
    assert params == {"start": date(2025, 12, 1), "end": date(2026, 1, 1)}  # Dec → Jan rollover
    assert out == {
        "stay_month": "2025-12", "exclude_cancelled": True, "row_count": 10,
        "reservation_count": 4, "room_nights": 12,
        "room_revenue": 1500.0, "total_revenue": 1800.0,
    }


def test_otb_summary_include_cancelled_switches_to_all_posted_view(fake_db):
    db = fake_db("tools.otb_summary", [(0, 0, 0, 0, 0)])
    get_otb_summary.func("2025-07", exclude_cancelled=False)
    assert "vw_all_posted" in db.queries[0][0]
    assert "vw_stay_night_base" not in db.queries[0][0]


def test_otb_summary_room_type_breakdown_derives_adr_from_revenue(fake_db):
    fake_db("tools.otb_summary", [
        (5, 3, 6, 900.0, 1000.0),
        [("STD", "Standard", "Standard", 2, 4, 500.0, 560.0),
         ("EXE", "Executive", "Executive", 1, 0, 0.0, 0.0)],
    ])
    rows = get_otb_summary.func("2025-07", breakdown="room_type")["breakdown_rows"]
    assert rows[0]["adr"] == 125.0          # 500 / 4 room nights, not adr_room
    assert rows[1]["adr"] == 0.0            # no division by zero


def test_otb_summary_rejects_unknown_breakdown():
    with pytest.raises(ValueError, match="breakdown"):
        get_otb_summary.func("2025-07", breakdown="channel")


# ── get_segment_mix ──────────────────────────────────────────────────────────

def test_segment_mix_shares_sum_to_one(fake_db):
    fake_db("tools.segment_mix", [[
        ("OTA", "Online Travel Agent", "Retail", 30, 6000.0, 50, 10000.0),
        ("COR", "Corporate", "Business", 20, 4000.0, 50, 10000.0),
    ]])
    out = get_segment_mix.func("2025-07")
    assert out["denominator_revenue"] == 10000.0
    assert [s["share_of_revenue"] for s in out["segments"]] == [0.6, 0.4]
    assert sum(s["share_of_room_nights"] for s in out["segments"]) == pytest.approx(1.0)


def test_segment_mix_macro_filter_is_bound_parameter(fake_db):
    db = fake_db("tools.segment_mix", [[]])
    out = get_segment_mix.func("2025-07", macro_group="Retail'; drop table x;--")
    sql, params = db.queries[0]
    assert "effective_macro_group = %(macro_group)s" in sql
    assert "drop table" not in sql
    assert params["macro_group"].startswith("Retail")
    assert out["segments"] == [] and out["denominator_revenue"] == 0.0


# ── get_block_vs_transient_mix ───────────────────────────────────────────────

def test_block_mix_shares_and_top_company_concentration(fake_db):
    fake_db("tools.block_transient", [
        (60, 40, 7000.0, 3000.0, 10000.0),
        [("Acme Corp", 4000.0), ("Transient", 3000.0)],
    ])
    out = get_block_vs_transient_mix.func("2025-07", top_n_companies=2)
    assert out["block_share_of_room_nights"] == 0.6
    assert out["block_share_of_revenue"] == 0.7
    assert out["top_companies"][0] == {
        "company_name": "Acme Corp", "total_revenue": 4000.0, "revenue_share": 0.4,
    }
    assert out["top_companies_revenue_share"] == 0.7


@pytest.mark.parametrize("bad", [0, -1, "3"])
def test_block_mix_rejects_invalid_top_n(bad):
    with pytest.raises(ValueError, match="top_n_companies"):
        get_block_vs_transient_mix.func("2025-07", top_n_companies=bad)


# ── get_pickup_delta ─────────────────────────────────────────────────────────

class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 6, 25, 13, 0, tzinfo=timezone.utc)  # 14:00 BST


def test_pickup_window_starts_at_london_midnight(monkeypatch):
    monkeypatch.setattr(pickup_module, "datetime", _FrozenDatetime)
    start, end = pickup_module._window_bounds(7)
    assert start == datetime(2026, 6, 17, 23, 0, tzinfo=timezone.utc)  # 18 Jun 00:00 BST
    assert end == datetime(2026, 6, 25, 13, 0, tzinfo=timezone.utc)


def test_pickup_window_in_winter_has_no_offset(monkeypatch):
    class Winter(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(pickup_module, "datetime", Winter)
    start, _ = pickup_module._window_bounds(1)
    assert start == datetime(2026, 1, 14, 0, 0, tzinfo=timezone.utc)


def test_pickup_filters_on_create_datetime_and_future_stays(fake_db):
    db = fake_db("tools.pickup_delta", [
        (3, 7, 900.0),
        [("OTA", "Online Travel Agent", "Retail", 2, 5, 600.0)],
    ])
    out = get_pickup_delta.func(booking_window_days=7, future_stay_from="2026-07-01")
    summary_sql, params = db.queries[0]
    assert "create_datetime >= %(w_start)s" in summary_sql
    assert "stay_date      >= %(stay_from)s" in summary_sql
    assert params["stay_from"] == date(2026, 7, 1)
    assert "vw_segment_stay_night" in db.queries[1][0]
    assert out["new_room_nights"] == 7
    assert out["by_segment"][0]["effective_macro_group"] == "Retail"


@pytest.mark.parametrize("kwargs", [
    {"booking_window_days": 0, "future_stay_from": "2026-07-01"},
    {"booking_window_days": 7, "future_stay_from": "01/07/2026"},
])
def test_pickup_rejects_bad_inputs(kwargs):
    with pytest.raises(ValueError):
        get_pickup_delta.func(**kwargs)


# ── get_as_of_otb ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("2026-06-20T10:00:00Z", datetime(2026, 6, 20, 10, tzinfo=timezone.utc)),
    ("2026-06-20T11:00:00+01:00", datetime(2026, 6, 20, 10, tzinfo=timezone.utc)),
    ("2026-06-20T10:00:00", datetime(2026, 6, 20, 10, tzinfo=timezone.utc)),  # naive → UTC
])
def test_as_of_utc_is_normalised_to_utc(raw, expected):
    assert _parse_as_of_utc(raw) == expected


def test_as_of_utc_rejects_garbage():
    with pytest.raises(ValueError, match="ISO 8601"):
        _parse_as_of_utc("last tuesday")


def test_as_of_otb_reinstates_rows_cancelled_after_reference_time(fake_db):
    db = fake_db("tools.as_of_otb", [(8, 3, 9, 1200.0, 1300.0)])
    out = get_as_of_otb.func("2025-07", "2025-06-01T00:00:00Z")
    sql, params = db.queries[0]
    assert "vw_all_posted" in sql                       # cancelled rows must be visible
    assert "create_datetime  <= %(as_of)s" in sql
    assert "cancellation_datetime > %(as_of)s" in sql
    assert params["as_of"] == datetime(2025, 6, 1, tzinfo=timezone.utc)
    assert out["as_of_utc"] == "2025-06-01T00:00:00+00:00"
    assert out["reservation_count"] == 3
