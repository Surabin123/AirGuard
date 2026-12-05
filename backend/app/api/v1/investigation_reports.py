"""Read-only structured investigation reports from persisted evidence."""

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_viewer
from app.api.v1.alert_explanation import _explanation
from app.core.database import get_db
from app.models import AircraftAssessment, AircraftState, Alert, User

router = APIRouter(prefix="/investigation-reports", tags=["Investigation reports"])


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


@router.get("/aircraft/{icao24}")
async def aircraft_report(
    icao24: str = Path(pattern=r"^[0-9a-fA-F]{6}$"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    icao = icao24.lower()
    states = list(
        reversed(
            (
                await db.execute(
                    select(AircraftState)
                    .where(AircraftState.icao24 == icao)
                    .order_by(AircraftState.received_at.desc(), AircraftState.id.desc())
                    .limit(200)
                )
            )
            .scalars()
            .all()
        )
    )
    if not states:
        raise HTTPException(404, "No persisted observations for aircraft")
    ids = [state.id for state in states]
    assessments = {
        item.aircraft_state_id: item
        for item in (
            await db.execute(
                select(AircraftAssessment).where(
                    AircraftAssessment.aircraft_state_id.in_(ids)
                )
            )
        ).scalars()
    }
    alerts = list(
        (
            await db.execute(
                select(Alert)
                .where(Alert.aircraft_state_id.in_(ids))
                .order_by(Alert.detected_at, Alert.id)
            )
        ).scalars()
    )
    timeline = []
    for state in states:
        assessment = assessments.get(state.id)
        quality = state.data_quality or {}
        timeline.append(
            {
                "observation_id": state.id,
                "timestamp": state.received_at.isoformat(),
                "source": state.source,
                "is_synthetic": state.is_synthetic,
                "position": {"latitude": state.latitude, "longitude": state.longitude},
                "measurements": {
                    "altitude_m": (
                        state.altitude_m
                        if "altitude" in quality.get("observed_fields", [])
                        else None
                    ),
                    "velocity_ms": (
                        state.velocity_ms
                        if "velocity" in quality.get("observed_fields", [])
                        else None
                    ),
                    "vertical_rate_ms": (
                        state.vertical_rate_ms
                        if "vertical_rate" in quality.get("observed_fields", [])
                        else None
                    ),
                },
                "observed_fields": quality.get("observed_fields", []),
                "missing_fields": quality.get("missing_fields", []),
                "assessment_status": assessment.status if assessment else None,
                "rule_flags": (
                    (assessment.signals or {}).get("rule_flags", {})
                    if assessment
                    else {}
                ),
                "detector_version": assessment.detector_version if assessment else None,
            }
        )
    alert_summaries = [
        {
            "alert_id": alert.id,
            "observation_id": alert.aircraft_state_id,
            "detected_at": alert.detected_at.isoformat(),
            "rules_triggered": alert.rule_flags,
            "reason": alert.reason_text,
            "heuristic_risk_index": alert.combined_risk_score,
            "is_synthetic": alert.is_synthetic,
        }
        for alert in alerts
    ]
    missing = sorted({field for item in timeline for field in item["missing_fields"]})
    return {
        "title": "AirGuard aircraft investigation report",
        "report_type": "aircraft",
        "aircraft": {"icao24": icao, "callsign": states[-1].callsign},
        "observation_range": {
            "first": timeline[0]["timestamp"],
            "last": timeline[-1]["timestamp"],
            "count": len(timeline),
            "limited_to_latest": 200,
        },
        "evidence_timeline": timeline,
        "alerts": alert_summaries,
        "triggered_rules": sorted(
            {flag for alert in alerts for flag in alert.rule_flags}
        ),
        "missing_evidence": [
            f"Source field {field} is absent in at least one observation"
            for field in missing
        ]
        + [
            "Independent receiver corroboration and labeled ground truth are unavailable"
        ],
        "limitations": [
            "This report covers at most the latest 200 persisted observations for this address.",
            "An ICAO address can be reused; this report does not establish a single continuous physical flight.",
            "A behavior flag is not proof of spoofing or hostile intent.",
        ],
        "reproducibility": {
            "observation_ids": ids,
            "alert_ids": [alert.id for alert in alerts],
            "evidence_hash": _hash({"timeline": timeline, "alerts": alert_summaries}),
        },
    }


@router.get("/alerts/{alert_id}")
async def alert_report(
    alert_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    explanation = await _explanation(db, alert_id)
    timeline = explanation["timeline"]
    return {
        "title": "AirGuard alert investigation report",
        "report_type": "alert",
        "aircraft": {
            "icao24": explanation["icao24"],
            "callsign": explanation["callsign"],
        },
        "alert": {
            "id": alert_id,
            "detected_at": explanation["detected_at"],
            "is_synthetic": explanation["is_synthetic"],
            "summary": explanation["summary"],
            "assessment_status": explanation["assessment_status"],
            "heuristic_risk_index": explanation["heuristic_risk_index"],
        },
        "observation_range": {
            "first": timeline[0]["timestamp"] if timeline else None,
            "last": timeline[-1]["timestamp"] if timeline else None,
            "count": len(timeline),
        },
        "evidence_timeline": timeline,
        "triggered_rules": [
            rule for rule in explanation["rules"] if rule["outcome"] == "FLAG"
        ],
        "supporting_evidence": explanation["supporting_evidence"],
        "conflicting_evidence": explanation["conflicting_evidence"],
        "missing_evidence": explanation["unavailable_evidence"],
        "limitations": [explanation["interpretation"], explanation["severity_basis"]],
        "related_replay_run_ids": explanation["replay_run_ids"],
        "reproducibility": {
            "alert_reference": explanation["provenance"]["alert_reference"],
            "observation_reference": explanation["provenance"]["observation_reference"],
            "evidence_hash": _hash(explanation),
        },
        "explanation": explanation,
    }
