"""Investigation APIs for independent evidence and regional co-occurrence."""

from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_analyst, require_viewer
from app.core.config import settings
from app.core.database import get_db
from app.core.limiter import limiter
from app.ingestion.sources import AdsbLolSource
from app.models import AircraftAssessment, AircraftState, User
from app.provider_corroboration import compare_provider_positions
from app.telemetry_integrity import (
    GnssEvidenceRequest,
    ReceiverCheckRequest,
    SourceCheckRequest,
    evaluate_gnss_signal_evidence,
    receiver_consistency,
    regional_cooccurrence,
    source_consistency,
)

router = APIRouter(prefix="/integrity", tags=["Telemetry integrity research"])
adsb_lol_source = AdsbLolSource()


@router.get("/capabilities")
async def capabilities(user: User = Depends(require_viewer)):
    return {
        "calibrated_receiver_feed": "UNAVAILABLE",
        "independent_provider_feed": "UNAVAILABLE",
        "second_provider_cross_check": (
            "ON_DEMAND_ENABLED" if settings.ENABLE_ADSBLOL_CORROBORATION else "DISABLED"
        ),
        "gnss_interference_sensor": "UNAVAILABLE",
        "reason": "OpenSky vectors do not contain calibrated ranges or GNSS interference measurements. The optional ADSB.lol cross-check compares fresh positions on request, but receiver overlap means provider independence is not established. Cross-check results do not change live alerts.",
    }


@router.get("/provider-corroboration/{icao24}")
@limiter.limit("6/minute")
async def provider_corroboration(
    request: Request,
    icao24: str = Path(pattern=r"^[0-9a-fA-F]{6}$"),
    max_position_age_seconds: float = Query(15, gt=0, le=120),
    max_time_difference_seconds: float = Query(10, gt=0, le=120),
    max_separation_km: float = Query(5, gt=0, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    if not settings.ENABLE_ADSBLOL_CORROBORATION:
        return {
            "status": "UNAVAILABLE",
            "icao24": icao24.lower(),
            "reason": "On-demand second-provider comparison is disabled",
            "interpretation": "No provider request was made; no telemetry or alert records were changed.",
        }
    local = await db.scalar(
        select(AircraftState)
        .where(
            AircraftState.icao24 == icao24.lower(),
            AircraftState.is_synthetic.is_(False),
        )
        .order_by(AircraftState.received_at.desc(), AircraftState.id.desc())
        .limit(1)
    )
    if local is None:
        raise HTTPException(
            status_code=404,
            detail="No persisted non-synthetic position exists for this aircraft",
        )
    if local.latitude is None or local.longitude is None:
        return {
            "status": "UNAVAILABLE",
            "icao24": icao24.lower(),
            "reason": "The latest persisted observation has no position to compare",
            "interpretation": "No telemetry or alert records were changed.",
        }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(5.0),
            headers={"User-Agent": "AirGuard-research/1.0"},
        ) as client:
            provider = await adsb_lol_source.fetch(client, icao24)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            provider = None
        else:
            raise HTTPException(
                status_code=502, detail="Second-provider service returned an error"
            ) from exc
    except (httpx.HTTPError, ValueError, OverflowError) as exc:
        raise HTTPException(
            status_code=502, detail="Second-provider response is unavailable or invalid"
        ) from exc
    local_position = {
        "icao24": local.icao24,
        "source": local.source,
        "timestamp": local.received_at,
        "latitude": local.latitude,
        "longitude": local.longitude,
    }
    try:
        return compare_provider_positions(
            local_position,
            provider,
            max_position_age_seconds=max_position_age_seconds,
            max_time_difference_seconds=max_time_difference_seconds,
            max_separation_km=max_separation_km,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail="Second-provider position could not be compared"
        ) from exc


@router.post("/receiver-consistency")
async def check_receivers(
    payload: ReceiverCheckRequest, user: User = Depends(require_analyst)
):
    return receiver_consistency(payload)


@router.post("/source-consistency")
async def check_sources(
    payload: SourceCheckRequest, user: User = Depends(require_analyst)
):
    return source_consistency(payload)


@router.post("/gnss-signal-consistency")
async def check_gnss_signal_evidence(
    payload: GnssEvidenceRequest, user: User = Depends(require_analyst)
):
    return evaluate_gnss_signal_evidence(payload)


@router.get("/regional-cooccurrence")
async def regional_events(
    hours: int = Query(24, ge=1, le=168),
    radius_km: float = Query(100, gt=0, le=1000),
    window_seconds: float = Query(120, gt=0, le=3600),
    minimum_aircraft: int = Query(2, ge=2, le=20),
    include_synthetic: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_viewer),
):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(AircraftState).where(AircraftState.received_at >= cutoff)
    if not include_synthetic:
        query = query.where(AircraftState.is_synthetic.is_(False))
    states = list(
        (
            await db.execute(
                query.order_by(
                    AircraftState.received_at.desc(), AircraftState.id.desc()
                ).limit(2000)
            )
        ).scalars()
    )
    if not states:
        return {
            **regional_cooccurrence([], radius_km, window_seconds, minimum_aircraft),
            "searched_observations": 0,
            "truncated": False,
            "scope": (
                "persisted observations including explicitly synthetic fixtures"
                if include_synthetic
                else "persisted non-synthetic assessed observations"
            ),
            "contains_synthetic": False,
        }
    assessments = {
        item.aircraft_state_id: item
        for item in (
            await db.execute(
                select(AircraftAssessment).where(
                    AircraftAssessment.aircraft_state_id.in_(
                        [state.id for state in states]
                    )
                )
            )
        ).scalars()
    }
    rows = [
        {
            "observation_id": state.id,
            "icao24": state.icao24,
            "timestamp": state.received_at,
            "latitude": state.latitude,
            "longitude": state.longitude,
            "rule_flags": (
                (assessments[state.id].signals or {}).get("rule_flags", {})
                if state.id in assessments
                else {}
            ),
        }
        for state in states
    ]
    return {
        **regional_cooccurrence(rows, radius_km, window_seconds, minimum_aircraft),
        "searched_observations": len(states),
        "truncated": len(states) == 2000,
        "scope": (
            "persisted observations including explicitly synthetic fixtures"
            if include_synthetic
            else "persisted non-synthetic assessed observations"
        ),
        "contains_synthetic": any(state.is_synthetic for state in states),
    }
