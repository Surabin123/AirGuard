"""Persisted-evidence alert explanation and case attachment API."""

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alert_explanation import explain_alert
from app.api.deps import require_analyst, require_viewer
from app.core.database import get_db
from app.models import (
    AircraftAssessment,
    AircraftState,
    AirspaceEventCase,
    AirspaceEventCaseReview,
    Alert,
    AuditLog,
    EvidenceReplayRun,
    User,
)

router = APIRouter(prefix="/alerts", tags=["Alert explanations"])


def _matches_replay_observation(state: AircraftState, item: dict[str, Any]) -> bool:
    """An imported pack can reuse database IDs, so compare source facts too."""
    return (
        item.get("id") == state.id
        and item.get("icao24") == state.icao24
        and item.get("received_at") == state.received_at.isoformat()
        and item.get("latitude") == state.latitude
        and item.get("longitude") == state.longitude
        and item.get("source") == state.source
        and item.get("is_synthetic") is False
        and state.is_synthetic is False
    )


async def _explanation(db: AsyncSession, alert_id: int) -> dict[str, Any]:
    alert = await db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    state = await db.get(AircraftState, alert.aircraft_state_id)
    assessment = None
    observations: list[AircraftState] = []
    if state is not None:
        assessment = (
            await db.execute(
                select(AircraftAssessment).where(
                    AircraftAssessment.aircraft_state_id == state.id
                )
            )
        ).scalar_one_or_none()
        start = state.received_at - timedelta(minutes=5)
        end = state.received_at + timedelta(minutes=5)
        observations = list(
            (
                await db.execute(
                    select(AircraftState)
                    .where(
                        AircraftState.icao24 == alert.icao24,
                        AircraftState.is_synthetic == alert.is_synthetic,
                        AircraftState.received_at >= start,
                        AircraftState.received_at <= end,
                    )
                    .order_by(AircraftState.received_at, AircraftState.id)
                    .limit(100)
                )
            )
            .scalars()
            .all()
        )
    replay_rows = (
        (
            await db.execute(
                select(EvidenceReplayRun)
                .where(EvidenceReplayRun.icao24 == alert.icao24)
                .order_by(EvidenceReplayRun.created_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    replay_run_ids = [
        run.id
        for run in replay_rows
        if state is not None
        and any(
            _matches_replay_observation(state, item)
            for item in run.result.get("original", [])
        )
    ]
    case_rows = (
        (
            await db.execute(
                select(AirspaceEventCase)
                .order_by(AirspaceEventCase.created_at.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    case_ids = [
        case.id
        for case in case_rows
        if alert.id in (case.evidence_snapshot or {}).get("alert_ids", [])
    ]
    return explain_alert(
        alert, state, assessment, observations, replay_run_ids, case_ids
    )


@router.get("/{alert_id}/explanation", response_model=dict[str, Any])
async def get_alert_explanation(
    alert_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    return await _explanation(db, alert_id)


@router.post("/{alert_id}/explanation/cases/{case_id}", response_model=dict[str, Any])
async def attach_alert_explanation(
    alert_id: int,
    case_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_analyst),
):
    explanation = await _explanation(db, alert_id)
    if explanation["is_synthetic"]:
        raise HTTPException(
            422,
            [
                {
                    "loc": ["path", "alert_id"],
                    "msg": "Synthetic alerts cannot be attached to operational cases",
                    "type": "value_error",
                }
            ],
        )
    case = await db.get(AirspaceEventCase, case_id)
    if case is None:
        raise HTTPException(404, "Airspace event case not found")
    snapshot = dict(case.evidence_snapshot or {})
    if alert_id not in snapshot.get("alert_ids", []):
        raise HTTPException(409, "This alert is not part of the case evidence snapshot")
    if case.status == "CLOSED":
        raise HTTPException(409, "Closed cases cannot accept new explanations")
    attachments = dict(snapshot.get("alert_explanations") or {})
    if str(alert_id) in attachments:
        raise HTTPException(409, "An explanation is already attached for this alert")
    now = datetime.now(timezone.utc)
    attachments[str(alert_id)] = {
        "captured_at": now.isoformat(),
        "explanation": explanation,
    }
    snapshot["alert_explanations"] = attachments
    case.evidence_snapshot = snapshot
    case.updated_at = now
    db.add(
        AirspaceEventCaseReview(
            case_id=case_id,
            reviewer_id=user.id,
            action="EXPLANATION_ATTACHED",
            previous_status=case.status,
            new_status=case.status,
            previous_disposition=case.disposition,
            new_disposition=case.disposition,
            notes=f"Attached evidence explanation for alert {alert_id}.",
            ip_address=request.client.host if request.client else None,
            created_at=now,
        )
    )
    db.add(
        AuditLog(
            user_id=user.id,
            action="attach_explanation",
            target_type="airspace_event_case",
            target_id=str(case_id),
            ip_address=request.client.host if request.client else None,
            timestamp=now,
        )
    )
    await db.commit()
    return {"case_id": case_id, "alert_id": alert_id, "captured_at": now.isoformat()}
