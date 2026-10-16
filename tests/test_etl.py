"""ETL tests: grain expansion, typing, FK reconciliation, and manifest proof."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from etl.extract import _build_manifest, _parse_rsc
from etl.transform import run_transform, transform_rate_plans, transform_reservations

DETAIL = {
    "reservation_id": "R1",
    "arrival_date": "2025-07-01",
    "departure_date": "2025-07-04",
    "reservation_status": "Confirmed",
    "create_datetime": "2025-05-10T08:30:00Z",
    "cancellation_datetime": None,
    "guest_country": "GB",
    "is_block": False,
    "is_walk_in": False,
    "number_of_spaces": 2,
    "space_type": "STD",
    "market_code": "OTA",
    "channel_code": "WEB",
    "source_name": "Booking.com",
    "rate_plan_code": "BAR",
    "nights": 3,
    "adr_room": 120,
    "lead_time": 52,
    "company_name": "",
    "travel_agent_name": None,
    "stay_rows": [
        {"stay_date": d, "property_date": d, "financial_status": "Posted",
         "daily_room_revenue_before_tax": 240, "daily_total_revenue_before_tax": 270.5}
        for d in ("2025-07-01", "2025-07-02", "2025-07-03")
    ],
}


def test_multi_night_reservation_expands_to_one_row_per_stay_date():
    rows = transform_reservations([{"reservation_id": "R1"}], {"R1": DETAIL})
    assert [r["stay_date"] for r in rows] == [date(2025, 7, 1), date(2025, 7, 2), date(2025, 7, 3)]
    assert {r["reservation_id"] for r in rows} == {"R1"}
    # number_of_spaces repeats per row: room nights = 3 rows × 2 rooms = 6
    assert sum(r["number_of_spaces"] for r in rows) == 6


def test_reservation_fields_are_typed():
    row = transform_reservations([{"reservation_id": "R1"}], {"R1": DETAIL})[0]
    assert row["create_datetime"] == datetime(2025, 5, 10, 8, 30, tzinfo=timezone.utc)
    assert row["daily_total_revenue_before_tax"] == Decimal("270.5")
    assert row["company_name"] is None          # empty string normalised to NULL
    assert row["cancellation_datetime"] is None


def test_missing_detail_fails_loudly():
    with pytest.raises(ValueError, match="Missing detail"):
        transform_reservations([{"reservation_id": "R2"}], {})


def test_commissionable_flag_parses_string_booleans():
    out = transform_rate_plans({"rate_plan_lookup": [
        {"rate_plan_code": "BAR", "plan_family": "Retail", "is_commissionable": " TRUE "},
        {"rate_plan_code": "COR", "plan_family": "Corp", "is_commissionable": "false"},
    ]})
    assert [r["is_commissionable"] for r in out] == [True, False]


def test_unknown_codes_get_placeholder_lookups_instead_of_dropping_rows():
    raw = {
        "reference": {
            "room_type_lookup": [{"space_type": "STD", "room_class": "Standard",
                                  "display_name": "Standard", "number_of_rooms": "20"}],
            "rate_plan_lookup": [],
            "market_code_lookup": [],
            "channel_code_lookup": [],
            "market_macro_group_history": [],
        },
        "list_items": [{"reservation_id": "R1"}],
        "details": [DETAIL],
        "manifest": {},
    }
    out = run_transform(raw)
    assert len(out["reservations"]) == 3
    assert out["market_code_lookup"] == [{"market_code": "OTA", "market_name": "Unknown",
                                          "macro_group": "Unknown", "description": None}]
    assert out["channel_code_lookup"][0]["channel_code"] == "WEB"


def test_manifest_hash_is_order_independent():
    a = _build_manifest(["R2", "R1"], pages_scraped=1)
    b = _build_manifest(["R1", "R2"], pages_scraped=1)
    assert a["reservation_ids_sha256"] == b["reservation_ids_sha256"]
    assert a["reservation_ids_sha256"] == hashlib.sha256(b"R1\nR2").hexdigest()
    assert a["reservation_ids_count"] == 2


def test_parse_rsc_extracts_payload_line():
    body = '0:{"a":"$@1","f":"","b":"x"}\n1:{"items":[{"reservation_id":"R1"}],"total":1}'
    assert _parse_rsc(body) == {"items": [{"reservation_id": "R1"}], "total": 1}
    with pytest.raises(ValueError):
        _parse_rsc('0:{"a":1}')
