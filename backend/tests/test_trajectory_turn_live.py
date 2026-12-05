"""Synthetic motion fixtures for the live behavior detector."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.detection.rules import RuleConfig, check_trajectory_turn
from app.detection.service import DetectionService
from app.models import AircraftAssessment, Alert


def track():
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    points = [(0, 0), (0, 0.01), (0.01, 0.01)]
    return [
        {
            "icao24": "a1b2c3",
            "callsign": "SYNTEST",
            "latitude": lat,
            "longitude": lon,
            "altitude_m": 9000.0,
            "velocity_ms": 200.0,
            "heading_deg": 90.0,
            "vertical_rate_ms": 0.0,
            "on_ground": False,
            "source": "synthetic_test_fixture",
            "received_at": start + timedelta(seconds=10 * i),
            "metadata": {"is_synthetic": True},
        }
        for i, (lat, lon) in enumerate(points)
    ]


def test_turn_rule_requires_three_comparable_moving_positions():
    rows = track()
    flagged, _, evidence = check_trajectory_turn(*rows, RuleConfig())
    assert flagged is True
    assert evidence["turn_rate_deg_s"] > evidence["threshold_deg_s"]
    assert check_trajectory_turn(None, rows[1], rows[2], RuleConfig())[0] is None
    stale = dict(rows[2], received_at=rows[1]["received_at"])
    assert check_trajectory_turn(rows[0], rows[1], stale, RuleConfig())[0] is None
    stationary = dict(
        rows[1], latitude=rows[0]["latitude"], longitude=rows[0]["longitude"]
    )
    assert check_trajectory_turn(rows[0], stationary, rows[2], RuleConfig())[0] is None


def test_instant_assessment_exposes_rule_without_claiming_spoofing():
    service = DetectionService(rule_config=RuleConfig())
    outcomes = [service.evaluate_record_instant(row) for row in track()]
    assert "rule_trajectory_turn" in outcomes[-1]["rules_triggered"]
    assert outcomes[-1]["alert_triggered"] is True
    assert (
        outcomes[0]["rule_assessment_coverage"]
        < outcomes[-1]["rule_assessment_coverage"]
    )


@pytest.mark.asyncio
async def test_persisted_live_assessment_carries_turn_evidence_and_threshold():
    session = AsyncMock()
    session.add = MagicMock()
    session.__aenter__.return_value = session
    factory = MagicMock(return_value=session)
    service = DetectionService(db_session_maker=factory, rule_config=RuleConfig())
    for row in track():
        await service.process_record(row)
    added = [call.args[0] for call in session.add.call_args_list]
    assessments = [item for item in added if isinstance(item, AircraftAssessment)]
    alerts = [item for item in added if isinstance(item, Alert)]
    assert assessments[-1].signals["rule_flags"]["trajectory_turn"] is True
    assert len(alerts) == 1
    assert alerts[0].rule_flags == ["rule_trajectory_turn"]
    evidence = alerts[0].shap_explanation["evidence"]
    assert evidence["rule_config"]["max_turn_rate_deg_s"] == 3
    assert evidence["rule_flags"]["trajectory_turn"]["turn_rate_deg_s"] > 3
    assert alerts[0].is_synthetic is True


@pytest.mark.asyncio
async def test_instant_preview_then_persistence_uses_distinct_history():
    session = AsyncMock()
    session.add = MagicMock()
    session.__aenter__.return_value = session
    service = DetectionService(
        db_session_maker=MagicMock(return_value=session), rule_config=RuleConfig()
    )
    for row in track():
        service.evaluate_record_instant(row)
        await service.process_record(row)
    alerts = [
        call.args[0]
        for call in session.add.call_args_list
        if isinstance(call.args[0], Alert)
    ]
    assert len(alerts) == 1
    assert alerts[0].rule_flags == ["rule_trajectory_turn"]
    assert len(service.instant_history["a1b2c3"]) == len(service.history["a1b2c3"]) == 3
