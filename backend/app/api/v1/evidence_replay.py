"""Evidence Replay Lab API. Counterfactual data stays in experiment storage."""

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_analyst, require_viewer
from app.core.config import settings
from app.core.database import get_db
from app.detection.rules import RuleConfig
from app.evidence_replay import (
    ExperimentConfig,
    _digest,
    evaluate_saved_runs,
    run_experiment,
)
from app.label_signatures import verify_external_label_signature
from app.labeled_evaluation import EvaluationRequest, evaluate_labeled_runs
from app.models import (
    AircraftState,
    AuditLog,
    EvidenceReplayReview,
    EvidenceReplayRun,
    User,
)
from app.replay_analysis import ComparisonConfig, analyze_recording, compare_run

router = APIRouter(prefix="/evidence-replay", tags=["Evidence Replay Lab"])
DEMO_PROVENANCE = "AirGuard built-in deterministic SYNTHETIC DEMO; no real flight or provider evidence"


def _invalid(location: list[str], message: str) -> HTTPException:
    """Match FastAPI's documented 422 validation response shape."""
    return HTTPException(
        422, [{"loc": location, "msg": message, "type": "value_error"}]
    )


class RecordingPack(BaseModel):
    icao24: str = Field(pattern=r"^[0-9a-fA-F]{6}$")
    provenance: str
    observations: list[dict[str, Any]] = Field(min_length=3, max_length=200)
    signature: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class RunRequest(BaseModel):
    icao24: str = Field(pattern=r"^[0-9a-fA-F]{6}$")
    config: ExperimentConfig
    recording: RecordingPack | None = None


class ReviewRequest(BaseModel):
    status: Literal["NEW", "INVESTIGATING", "RESOLVED", "FALSE POSITIVE"] = "NEW"
    note: str = Field(default="", max_length=5000)


def _signature(icao24: str, provenance: str, observations: list[dict[str, Any]]) -> str:
    def canonical(value: Any) -> Any:
        # JSON clients serialize 20.0 as 20. Keep signed exports stable after
        # a browser parses and re-serializes the recording.
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, dict):
            return {key: canonical(item) for key, item in value.items()}
        if isinstance(value, list):
            return [canonical(item) for item in value]
        return value

    payload = json.dumps(
        canonical(
            {
                "icao24": icao24.lower(),
                "provenance": provenance,
                "observations": observations,
            }
        ),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return hmac.new(settings.SECRET_KEY.encode(), payload, hashlib.sha256).hexdigest()


def _serialize(state: AircraftState) -> dict[str, Any]:
    return {
        "id": state.id,
        "icao24": state.icao24,
        "callsign": state.callsign,
        "source": state.source,
        "received_at": state.received_at.isoformat(),
        "latitude": state.latitude,
        "longitude": state.longitude,
        "altitude_m": state.altitude_m,
        "velocity_ms": state.velocity_ms,
        "heading_deg": state.heading_deg,
        "vertical_rate_ms": state.vertical_rate_ms,
        "on_ground": state.on_ground,
        "data_quality": state.data_quality or {},
        "is_synthetic": False,
    }


async def _recording(db: AsyncSession, icao24: str) -> list[dict[str, Any]]:
    result = await db.execute(
        select(AircraftState)
        .where(
            AircraftState.icao24 == icao24.lower(),
            AircraftState.is_synthetic.is_(False),
            AircraftState.source.like("%live"),
        )
        .order_by(AircraftState.received_at.desc())
        .limit(200)
    )
    rows = list(reversed(result.scalars().all()))
    return [_serialize(row) for row in rows]


@router.get("/recordings")
async def list_recordings(
    db: AsyncSession = Depends(get_db), user: User = Depends(require_viewer)
):
    result = await db.execute(
        select(
            AircraftState.icao24,
            func.count(AircraftState.id),
            func.max(AircraftState.received_at),
        )
        .where(
            AircraftState.is_synthetic.is_(False), AircraftState.source.like("%live")
        )
        .group_by(AircraftState.icao24)
        .having(func.count(AircraftState.id) >= 3)
        .order_by(func.max(AircraftState.received_at).desc())
        .limit(50)
    )
    return [
        {
            "icao24": icao,
            "observations": count,
            "latest_at": latest,
            "source_kind": "persisted_real_feed",
        }
        for icao, count, latest in result.all()
    ]


@router.get("/demo-recording")
async def get_demo_recording(user: User = Depends(require_viewer)):
    """A fixed synthetic baseline for a self-contained offline walkthrough."""
    icao = "d3e0a1"
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    from datetime import timedelta

    rows = [
        {
            "id": -(i + 1),
            "icao24": icao,
            "callsign": "SYNDEMO",
            "source": "airguard_synthetic_demo",
            "received_at": (start + timedelta(seconds=10 * i)).isoformat(),
            "latitude": 20 + i * 0.001,
            "longitude": 77 + i * 0.001,
            "altitude_m": 9000.0,
            "velocity_ms": 220.0,
            "heading_deg": 45.0,
            "vertical_rate_ms": 0.0,
            "on_ground": False,
            "data_quality": {
                "observed_fields": [
                    "altitude",
                    "velocity",
                    "heading",
                    "vertical_rate",
                    "on_ground",
                ],
                "missing_fields": [],
            },
            "is_synthetic": True,
        }
        for i in range(12)
    ]
    return {
        "icao24": icao,
        "provenance": DEMO_PROVENANCE,
        "observations": rows,
        "signature": _signature(icao, DEMO_PROVENANCE, rows),
    }


@router.get("/recordings/{icao24}")
async def get_recording(
    icao24: str = Path(pattern=r"^[0-9a-fA-F]{6}$"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    rows = await _recording(db, icao24)
    if len(rows) < 3:
        raise HTTPException(
            404, "No usable recorded trajectory with at least three observations"
        )
    provenance = "Exported from AirGuard persisted non-synthetic live-feed observations; provider authenticity is not independently verified"
    return {
        "icao24": icao24.lower(),
        "provenance": provenance,
        "observations": rows,
        "signature": _signature(icao24, provenance, rows),
    }


@router.get("/recordings/{icao24}/behavior")
async def get_recording_behavior(
    icao24: str = Path(pattern=r"^[0-9a-fA-F]{6}$"),
    max_gap_seconds: float = Query(120, gt=0, le=3600),
    max_turn_rate_deg_s: float = Query(3, gt=0, le=180),
    max_step_multiple: float = Query(5, gt=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    rows = await _recording(db, icao24)
    if len(rows) < 3:
        raise HTTPException(
            404, "No usable recorded trajectory with at least three observations"
        )
    return analyze_recording(
        rows,
        ComparisonConfig(
            max_gap_seconds=max_gap_seconds,
            max_turn_rate_deg_s=max_turn_rate_deg_s,
            max_step_multiple=max_step_multiple,
        ),
    )


@router.post("/runs", status_code=201)
async def create_run(
    payload: RunRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_analyst),
):
    icao = payload.icao24.lower()
    if payload.recording:
        pack = payload.recording
        if pack.icao24.lower() != icao or not hmac.compare_digest(
            pack.signature, _signature(icao, pack.provenance, pack.observations)
        ):
            raise _invalid(
                ["body", "recording", "signature"],
                "Recording export signature is invalid",
            )
        rows = pack.observations
        source_kind = (
            "synthetic_demo"
            if pack.provenance == DEMO_PROVENANCE
            and all(
                row.get("is_synthetic") is True
                and row.get("source") == "airguard_synthetic_demo"
                for row in rows
            )
            else "signed_recording_export"
        )
    else:
        rows = await _recording(db, icao)
        source_kind = "persisted_real_feed"
    if len(rows) < 3:
        raise HTTPException(404, "No usable recorded trajectory")
    if any(
        row.get("icao24") != icao
        or row.get("is_synthetic") is not (source_kind == "synthetic_demo")
        for row in rows
    ):
        raise _invalid(
            ["body", "recording", "observations"],
            "Recording contains an invalid or synthetic observation",
        )
    try:
        result = run_experiment(rows, payload.config)
    except (ValueError, TypeError, KeyError) as exc:
        raise _invalid(["body", "config"], str(exc)) from exc
    record = EvidenceReplayRun(
        owner_id=user.id,
        icao24=icao,
        source_kind=source_kind,
        input_hash=result["input_hash"],
        experiment_hash=result["experiment_hash"],
        configuration=payload.config.model_dump(),
        result=result,
        created_at=datetime.now(timezone.utc),
    )
    db.add(record)
    if source_kind == "synthetic_demo":
        db.add(
            AuditLog(
                user_id=user.id,
                action="run_synthetic_detection",
                target_type="evidence_replay_run",
                target_id=str(record.id),
                timestamp=datetime.now(timezone.utc),
            )
        )
    await db.commit()
    await db.refresh(record)
    return {
        "id": record.id,
        "created_at": record.created_at,
        "source_kind": source_kind,
        "configuration": record.configuration,
        "result": result,
    }


@router.get("/runs")
async def list_runs(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
    limit: int = Query(default=20, ge=1, le=100),
):
    result = await db.execute(
        select(EvidenceReplayRun)
        .order_by(EvidenceReplayRun.created_at.desc())
        .limit(limit)
    )
    return [
        {
            "id": row.id,
            "icao24": row.icao24,
            "source_kind": row.source_kind,
            "scenario": row.configuration.get("scenario"),
            "created_at": row.created_at,
            "experiment_hash": row.experiment_hash,
        }
        for row in result.scalars()
    ]


@router.get("/evaluation")
async def get_evaluation(
    db: AsyncSession = Depends(get_db), user: User = Depends(require_viewer)
):
    result = await db.execute(
        select(EvidenceReplayRun)
        .order_by(EvidenceReplayRun.created_at.desc())
        .limit(500)
    )
    return evaluate_saved_runs(
        [
            {
                "icao24": row.icao24,
                "configuration": row.configuration,
                "result": row.result,
            }
            for row in result.scalars()
        ]
    )


@router.post("/labeled-evaluation")
async def post_labeled_evaluation(
    payload: EvaluationRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_analyst),
):
    signature_verified = False
    if payload.label_origin == "independent_external_review":
        try:
            verify_external_label_signature(
                payload, settings.EVALUATION_REVIEWER_PUBLIC_KEYS
            )
            signature_verified = True
        except ValueError as exc:
            raise _invalid(["body", "signature"], str(exc)) from exc
    ids = {label.run_id for label in payload.labels}
    if len(ids) > 1000:
        raise _invalid(["body", "labels"], "At most 1000 saved runs can be evaluated")
    rows = (
        (
            await db.execute(
                select(EvidenceReplayRun).where(EvidenceReplayRun.id.in_(ids))
            )
        )
        .scalars()
        .all()
    )
    runs = {
        row.id: {
            "icao24": row.icao24,
            "source_kind": row.source_kind,
            "result": row.result,
        }
        for row in rows
    }
    try:
        return evaluate_labeled_runs(
            payload, runs, signature_verified=signature_verified
        )
    except ValueError as exc:
        raise _invalid(["body", "labels"], str(exc)) from exc


@router.get("/runs/{run_id}")
async def get_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    row = await db.get(EvidenceReplayRun, run_id)
    if row is None:
        raise HTTPException(404, "Experiment not found")
    return {
        "id": row.id,
        "icao24": row.icao24,
        "created_at": row.created_at,
        "source_kind": row.source_kind,
        "configuration": row.configuration,
        "result": row.result,
    }


@router.get("/runs/{run_id}/review")
async def get_run_review(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    run_result = await db.execute(
        select(EvidenceReplayRun).where(
            EvidenceReplayRun.id == run_id,
            EvidenceReplayRun.source_kind == "synthetic_demo",
        )
    )
    if run_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Synthetic case not found")
    result = await db.execute(
        select(EvidenceReplayReview).where(
            EvidenceReplayReview.run_id == run_id,
            EvidenceReplayReview.reviewer_id == user.id,
        )
    )
    review = result.scalar_one_or_none()
    return {
        "status": review.status if review else "NEW",
        "note": review.note if review else "",
    }


@router.put("/runs/{run_id}/review")
async def update_run_review(
    request: Request,
    run_id: int,
    payload: ReviewRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_analyst),
):
    run_result = await db.execute(
        select(EvidenceReplayRun).where(
            EvidenceReplayRun.id == run_id,
            EvidenceReplayRun.source_kind == "synthetic_demo",
        )
    )
    if run_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Synthetic case not found")
    result = await db.execute(
        select(EvidenceReplayReview).where(
            EvidenceReplayReview.run_id == run_id,
            EvidenceReplayReview.reviewer_id == user.id,
        )
    )
    review = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if review is None:
        review = EvidenceReplayReview(
            run_id=run_id,
            reviewer_id=user.id,
            status=payload.status,
            note=payload.note.strip(),
            updated_at=now,
        )
        db.add(review)
    else:
        review.status = payload.status
        review.note = payload.note.strip()
        review.updated_at = now
    await db.flush()
    await db.execute(
        insert(AuditLog).values(
            user_id=user.id,
            action="update_synthetic_case_review",
            target_type="evidence_replay_run",
            target_id=str(run_id),
            ip_address=request.client.host if request.client else None,
            timestamp=now,
        )
    )
    await db.commit()
    return {
        "status": review.status,
        "note": review.note,
        "updated_at": review.updated_at,
    }


@router.get("/runs/{run_id}/analysis")
async def get_run_analysis(
    run_id: int,
    max_gap_seconds: float = Query(120, gt=0, le=3600),
    max_turn_rate_deg_s: float = Query(3, gt=0, le=180),
    max_step_multiple: float = Query(5, gt=1, le=100),
    max_implied_speed_kmh: float | None = Query(None, gt=0, le=5000),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    row = await db.get(EvidenceReplayRun, run_id)
    if row is None:
        raise HTTPException(404, "Experiment not found")
    rules = RuleConfig.model_validate(row.configuration.get("rule_config", {}))
    if max_implied_speed_kmh is not None:
        rules.max_implied_speed_kmh = max_implied_speed_kmh
    config = ComparisonConfig(
        max_gap_seconds=max_gap_seconds,
        max_turn_rate_deg_s=max_turn_rate_deg_s,
        max_step_multiple=max_step_multiple,
        rule_config=rules,
    )
    comparison = compare_run(row.result, row.configuration, config)
    if row.source_kind == "synthetic_demo":
        comparison["scope"] = (
            "fully synthetic demonstration baseline and simulated modifications"
        )
    comparison["source_kind"] = row.source_kind
    return comparison


@router.get("/runs/{run_id}/report")
async def get_run_report(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    row = await db.get(EvidenceReplayRun, run_id)
    if row is None:
        raise HTTPException(404, "Experiment not found")
    analysis = compare_run(
        row.result,
        row.configuration,
        ComparisonConfig(
            rule_config=RuleConfig.model_validate(
                row.configuration.get("rule_config", {})
            )
        ),
    )
    original = row.result["original"]
    trajectory_comparison = [
        {
            "index": change["index"],
            "timestamp": change["timestamp"],
            "fields": {
                field: {
                    "recorded": original[change["index"]].get(field),
                    "simulated": row.result["modified"][change["index"]].get(field),
                }
                for field in change["fields"]
            },
        }
        for change in analysis["changed_observations"]
    ]
    demo = row.source_kind == "synthetic_demo"
    return {
        "title": "AirGuard investigation report",
        "report_type": "controlled_evidence_replay",
        "aircraft": {"icao24": row.icao24, "source_kind": row.source_kind},
        "experiment": {
            "id": row.id,
            "scenario": row.configuration["scenario"],
            "configuration": row.configuration,
            "experiment_hash": row.experiment_hash,
            "input_hash": row.input_hash,
            "scenario_version": row.result.get("scenario_version"),
            "created_at": row.created_at,
        },
        "observation_range": {
            "first": original[0]["received_at"],
            "last": original[-1]["received_at"],
            "count": len(original),
        },
        "evidence_timeline": [
            {
                "index": i,
                "observation_id": item.get("id"),
                "timestamp": item["received_at"],
                "source": item.get("source"),
                "is_simulated": demo,
            }
            for i, item in enumerate(original)
        ],
        "original_data_kind": (
            "synthetic_demo" if demo else "signed_or_persisted_recording"
        ),
        "simulated_changes": analysis["changed_observations"],
        "trajectory_comparison": trajectory_comparison,
        "detector_comparison": analysis["detectors"],
        "scenario_summary": row.result["summary"],
        "missing_evidence": [
            "Independent benign and attack ground truth",
            "Receiver-level verification and raw RF signal",
        ],
        "limitations": [
            analysis["metrics_unavailable"],
            (
                "The baseline and all modifications are synthetic demonstration data."
                if demo
                else "Recorded feed provenance is not independently authenticated; synthetic changes are isolated from live observations and alerts."
            ),
        ],
        "reproducibility": {
            "endpoint": f"/api/v1/evidence-replay/runs/{row.id}/reproduce",
            "experiment_hash": row.experiment_hash,
        },
    }


@router.post("/runs/{run_id}/reproduce")
async def reproduce(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_analyst),
):
    row = await db.get(EvidenceReplayRun, run_id)
    if row is None:
        raise HTTPException(404, "Experiment not found")
    rerun = run_experiment(
        row.result["original"], ExperimentConfig.model_validate(row.configuration)
    )
    # Older saved configurations predate the live turn-rule settings. Those
    # settings do not affect Replay v1 assessments, but model validation adds
    # defaults to model_dump(), changing its hash unless we use the saved input.
    if "max_turn_rate_deg_s" not in row.configuration.get("rule_config", {}):
        rerun["config_hash"] = _digest(row.configuration)
        rerun["experiment_hash"] = _digest(
            {
                "input": rerun["original"],
                "config": row.configuration,
                "version": rerun["scenario_version"],
                "detector": rerun["detector_version"],
            }
        )
    # PostgreSQL JSONB converts tuple-shaped rule evidence to JSON arrays.
    # Compare JSON representations, as returned to clients, rather than Python
    # container identities before and after persistence.
    same_result = json.dumps(rerun, sort_keys=True, default=str) == json.dumps(
        row.result, sort_keys=True, default=str
    )
    return {
        "reproduced": rerun["experiment_hash"] == row.experiment_hash and same_result,
        "experiment_hash": rerun["experiment_hash"],
        "result": rerun,
    }
