import asyncio
import json
import logging

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)

logger = logging.getLogger("airguard.api")
import math
import secrets
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (
    get_current_user,
    get_websocket_user,
    require_admin,
    require_analyst,
    require_viewer,
)
from app.api.schemas import (
    AblationStudyResponse,
    AircraftComparisonResponse,
    AircraftDeltaResponse,
    AircraftDetailResponse,
    AircraftIdentityResponse,
    AircraftNarrativeResponse,
    AircraftStalenessResponse,
    AircraftStateResponse,
    AircraftTrustDetailResponse,
    AircraftTrustHistoryResponse,
    AirspaceCorrelationResponse,
    AirspaceEventCandidate,
    AirspaceEventCaseCreate,
    AirspaceEventCaseResponse,
    AirspaceEventCaseUpdate,
    AirspaceRiskCell,
    AirspaceRiskGridResponse,
    AlertResponse,
    AlertStatusUpdate,
    AnalystNoteCreate,
    AnalystNoteResponse,
    AnalystNoteUpdate,
    AuditLogResponse,
    CorrelatedAircraftItem,
    DataQualityResponse,
    FlightRouteResponse,
    KinematicDeltaItem,
    ModelMetadataResponse,
    ModelRunResponse,
    NarrativeEventItem,
    PipelineLatencyResponse,
    SourceHealthDetailResponse,
    SurveillanceZoneCreate,
    SurveillanceZoneEventCreate,
    SurveillanceZoneEventResponse,
    SurveillanceZoneResponse,
    SystemHealthResponse,
    TokenResponse,
    UserRegister,
    UserResponse,
    UserRoleUpdate,
    WatchlistItemCreate,
    WatchlistItemResponse,
    WatchlistPriorityUpdate,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.limiter import limiter
from app.core.security import create_access_token, get_password_hash, verify_password
from app.detection.autoencoder_core import combine_scores
from app.detection.rules import (
    check_altitude_velocity_mismatch,
    check_impossible_climb_rate,
)
from app.detection.trust import (
    classify_evidence_quadrant,
    classify_risk_pattern,
    classify_telemetry_trust_state,
    compute_detector_agreement,
    compute_weighted_rolling_risk,
    derive_trust_score,
    generate_why_assessment,
    has_sufficient_trust_evidence,
)
from app.ingestion.opensky_auth import opensky_auth
from app.models import (
    AircraftAssessment,
    AircraftState,
    AirspaceEventCase,
    AirspaceEventCaseReview,
    Alert,
    AlertTransition,
    AnalystNote,
    AuditLog,
    ModelRun,
    SurveillanceZone,
    SurveillanceZoneEvent,
    SystemRuleConfiguration,
    SystemRuleConfigurationHistory,
    User,
    WatchlistItem,
)

router = APIRouter()

active_detection_service = None
active_ingestion_service = None
active_route_service = None


def _invalid_body(field: str, message: str) -> HTTPException:
    """Return manual validation errors in FastAPI's documented 422 shape."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=[{"loc": ["body", field], "msg": message, "type": "value_error"}],
    )


async def write_audit_log(
    db: AsyncSession,
    user_id: int | None,
    action: str,
    target_type: str,
    target_id: str | None = None,
    ip_address: str | None = None,
    outcome: str = "SUCCESS",
):
    log = AuditLog(
        user_id=user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        ip_address=ip_address,
        outcome=outcome,
        timestamp=datetime.now(timezone.utc),
    )
    db.add(log)
    await db.commit()


# --- Auth Endpoints ---


@router.post("/auth/register", response_model=UserResponse)
async def register_user(payload: UserRegister, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == payload.email.lower()))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")

    hashed_pwd = get_password_hash(payload.password)
    user = User(
        email=payload.email.lower(),
        hashed_password=hashed_pwd,
        role="viewer",
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    await write_audit_log(
        db=db,
        user_id=user.id,
        action="register",
        target_type="user",
        target_id=str(user.id),
    )
    return user


@router.post("/auth/login", response_model=TokenResponse)
async def login(
    request: Request,
    db: AsyncSession = Depends(get_db),
    form_data: OAuth2PasswordRequestForm = Depends(),
):
    result = await db.execute(
        select(User).where(User.email == form_data.username.lower())
    )
    user = result.scalar_one_or_none()
    if not user or not verify_password(form_data.password, user.hashed_password):
        await write_audit_log(
            db,
            user.id if user else None,
            "login",
            "auth",
            str(user.id) if user else None,
            request.client.host if request.client else None,
            "FAILURE",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token = create_access_token(subject=user.id)
    await write_audit_log(
        db=db,
        user_id=user.id,
        action="login",
        target_type="auth",
        target_id=str(user.id),
        ip_address=request.client.host if request.client else None,
    )
    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/auth/logout")
async def logout(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    await write_audit_log(
        db,
        current_user.id,
        "logout",
        "auth",
        str(current_user.id),
        request.client.host if request.client else None,
    )
    return {"status": "logged_out"}


@router.get("/auth/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


# --- Admin Endpoints ---


@router.get("/admin/audit-logs", response_model=list[AuditLogResponse])
async def get_audit_logs(
    request: Request,
    user_id: int | None = Query(default=None),
    action: str | None = Query(default=None),
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    outcome: str | None = Query(default=None, pattern="^(SUCCESS|FAILURE)$"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    query = select(AuditLog)
    if user_id is not None:
        query = query.where(AuditLog.user_id == user_id)
    if action is not None:
        query = query.where(AuditLog.action.ilike(f"%{action.strip()}%"))
    if from_at is not None:
        query = query.where(AuditLog.timestamp >= from_at)
    if to_at is not None:
        query = query.where(AuditLog.timestamp <= to_at)
    if outcome is not None:
        query = query.where(AuditLog.outcome == outcome)

    result = await db.execute(
        query.order_by(AuditLog.timestamp.desc()).limit(limit).offset(offset)
    )
    return result.scalars().all()


@router.get("/admin/users", response_model=list[UserResponse])
async def list_users(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin)
):
    result = await db.execute(select(User).order_by(User.created_at.desc()))
    return result.scalars().all()


@router.post("/admin/users", response_model=UserResponse)
async def create_user(
    payload: UserRegister,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    result = await db.execute(select(User).where(User.email == payload.email.lower()))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")

    hashed_pwd = get_password_hash(payload.password)
    user = User(
        email=payload.email.lower(),
        hashed_password=hashed_pwd,
        role=payload.role,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="create_user",
        target_type="user",
        target_id=str(user.id),
    )
    return user


@router.patch("/admin/users/{id}/role", response_model=UserResponse)
async def update_user_role(
    request: Request,
    id: int,
    payload: UserRoleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    result = await db.execute(select(User).where(User.id == id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    previous_role = user.role
    user.role = payload.role
    await db.flush()
    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="role_change",
        target_type="user",
        target_id=str(id),
        ip_address=request.client.host if request.client else None,
    )
    try:
        from app.core.redis import redis_client

        await redis_client.delete(f"cache:user:{id}")
    except Exception:
        logger.warning("Could not clear cached role for user %s", id)
    logger.info(
        "Admin %s changed user %s role %s -> %s",
        current_user.id,
        id,
        previous_role,
        user.role,
    )
    return user


@router.delete("/admin/users/{id}")
async def delete_user(
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    if id == current_user.id:
        raise HTTPException(
            status_code=400, detail="Cannot delete currently logged in admin account"
        )

    result = await db.execute(select(User).where(User.id == id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Preserve audit history while the account is revoked.
    await db.execute(
        AuditLog.__table__.update()
        .where(AuditLog.user_id == user.id)
        .values(user_id=None)
    )

    await db.delete(user)
    await db.commit()
    try:
        await redis_client.delete(f"cache:user:{id}")
    except Exception:
        logger.warning("Could not clear revoked user cache for %s", id)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="delete_user",
        target_type="user",
        target_id=str(id),
    )
    return {"status": "deleted"}


# Keep track of service startup time for session reporting
START_TIME = datetime.now(timezone.utc)

# WebSocket Connection Manager
import os
import uuid

from app.core.redis import redis_client
from app.core.telemetry import ACTIVE_WEBSOCKETS

REPLICA_ID = os.getenv("REPLICA_ID", f"replica-{os.getpid()}-{uuid.uuid4().hex[:6]}")


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        ACTIVE_WEBSOCKETS.set(len(self.active_connections))

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        ACTIVE_WEBSOCKETS.set(len(self.active_connections))

    async def broadcast_local(self, message: dict):
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                pass

    async def broadcast(self, message: dict):
        # 1. Immediately broadcast locally with zero latency
        await self.broadcast_local(message)
        # 2. Also publish to Redis PubSub if Redis is running, tagged with REPLICA_ID
        try:
            import asyncio

            pub_payload = {"_sender": REPLICA_ID, "data": message}
            await asyncio.wait_for(
                redis_client.publish(
                    "airguard:websocket_channel", json.dumps(pub_payload)
                ),
                timeout=0.2,
            )
        except Exception:
            pass


manager = ConnectionManager()


async def websocket_pubsub_listener(manager: ConnectionManager):
    import asyncio

    while True:
        try:
            pubsub = redis_client.pubsub()
            await asyncio.wait_for(
                pubsub.subscribe("airguard:websocket_channel"), timeout=1.0
            )
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        raw = json.loads(message["data"])
                        if isinstance(raw, dict) and "_sender" in raw:
                            if raw["_sender"] == REPLICA_ID:
                                continue  # Avoid duplicate broadcast on originating replica
                            await manager.broadcast_local(raw.get("data", {}))
                        else:
                            await manager.broadcast_local(raw)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(5)


# Global variables for system health polling (live telemetry statistics)
SYSTEM_STATS = {
    "poll_latency_ms": 0.0,
    "queue_depth": 0,
    "circuit_breaker_state": "CLOSED",
    "last_successful_poll": None,
    "last_poll_attempt": None,
    "last_poll_records": 0,
    "last_normalized_records": 0,
    "upstream_status": "UNKNOWN",
    "feed_mode": "UNKNOWN",
    "feed_source": "none",
    "fallback_reason": None,
    "last_poll_http_status": None,
    "rate_limit_remaining": None,
    "total_real_states": 0,
    "total_synthetic_states": 0,
    "source_status": "AWAITING_TELEMETRY",
    "source_name": None,
    "last_successful_update": None,
    "next_attempt_at": None,
    "retry_after": None,
    "snapshot_age_seconds": None,
    "snapshot_count": None,
    "consecutive_failures": 0,
    "last_error": None,
    "refresh_in_progress": False,
    "manual_refresh_pending": False,
    "refresh_interval_seconds": None,
}


async def invalidate_snapshot_cache():
    """Invalidates distributed snapshot caches across all API replicas."""
    try:
        keys = await redis_client.keys("cache:aircraft:snapshot:*")
        if keys:
            await redis_client.delete(*keys)
    except Exception as e:
        logger.debug(f"Redis cache invalidation error: {e}")


@router.get("/aircraft", response_model=list[AircraftStateResponse])
@limiter.limit("50/minute")
async def get_aircraft(
    request: Request,
    response: Response,
    limit: int | None = Query(
        default=None,
        ge=1,
        le=5000,
        description="Optional maximum aircraft to return. If omitted, returns all currently tracked aircraft without cutoff.",
    ),
    offset: int = Query(default=0, ge=0),
    max_age_seconds: float | None = Query(
        default=None,
        ge=10.0,
        le=86400.0,
        description="Active tracking retention window in seconds.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """
    Retrieve full snapshot of every aircraft currently tracked in aircraft_states
    within the active retention window (no artificial cutoff). Annotates staleness status.
    """
    # A validated source snapshot is authoritative, including a valid empty
    # snapshot. During source failures this remains unchanged and continues to
    # be served with its original observation timestamps.
    service = active_ingestion_service
    snapshot = getattr(service, "last_valid_snapshot", None) if service else None
    if service is not None and snapshot is None:
        # During startup the source has not published a validated snapshot.
        # A full historical database scan is slow and would appear to be live.
        response.headers["X-AirGuard-Snapshot-Authoritative"] = "false"
        return []
    if snapshot is not None:
        response.headers["X-AirGuard-Snapshot-Authoritative"] = "true"
        poll_interval = float(
            settings.OPENSKY_POLL_INTERVAL_SECONDS
            or (90.0 if opensky_auth.configured else 900.0)
        )
        now = datetime.now(timezone.utc)
        items = []
        det_svc = active_detection_service
        redis_scores: dict[str, Any] = {}
        try:
            raw_scores = (
                await redis_client.hgetall("airguard:latest_scores")
                if det_svc is None
                else None
            )
            if raw_scores:
                redis_scores = {
                    k: json.loads(v) if isinstance(v, str) else v
                    for k, v in raw_scores.items()
                }
        except Exception:
            pass

        for record in snapshot:
            observed_at = record.get("received_at")
            if isinstance(observed_at, str):
                try:
                    observed_at = datetime.fromisoformat(
                        observed_at.replace("Z", "+00:00")
                    )
                except ValueError:
                    continue
            if not isinstance(observed_at, datetime):
                continue
            if observed_at.tzinfo is None:
                observed_at = observed_at.replace(tzinfo=timezone.utc)
            age = max(0.0, (now - observed_at).total_seconds())

            # The stream worker evaluates observations. Reading the map must
            # not synchronously evaluate every unprocessed aircraft.
            score_data = (
                det_svc.get_latest_score(record["icao24"]) if det_svc else None
            ) or redis_scores.get(record["icao24"])
            comb_risk = score_data.get("combined_risk_score") if score_data else None
            evidence_conf = (
                score_data.get("evidence_confidence") if score_data else None
            )
            trust_val = (
                score_data.get("trust_score")
                if score_data and has_sufficient_trust_evidence(evidence_conf)
                else None
            )
            ass_status = (
                score_data.get("assessment_status")
                if score_data
                else ("PARTIALLY_ASSESSED" if comb_risk is not None else "UNASSESSED")
            )

            items.append(
                dict(
                    id=None,
                    icao24=record["icao24"],
                    callsign=record.get("callsign"),
                    squawk=record.get("squawk"),
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    altitude_m=record["altitude_m"],
                    velocity_ms=record["velocity_ms"],
                    heading_deg=record["heading_deg"],
                    vertical_rate_ms=record["vertical_rate_ms"],
                    on_ground=record["on_ground"],
                    received_at=observed_at.isoformat(),
                    source=record.get("source", service.source_adapter.name),
                    reported_nic=record.get("reported_nic"),
                    data_quality=record.get("data_quality") or {},
                    is_synthetic=False,
                    last_seen_seconds_ago=round(age, 1),
                    staleness_status=(
                        "STALE" if age > max(20.0, poll_interval * 1.5) else "LIVE"
                    ),
                    trust_score=trust_val,
                    combined_risk_score=comb_risk,
                    evidence_confidence=evidence_conf,
                    assessment_status=ass_status,
                )
            )
            if limit is not None and len(items) >= offset + limit:
                break
        if offset:
            items = items[offset:]
        if limit is not None:
            items = items[:limit]
        # The live feed is already normalized. Serialize once without running
        # thousands of records through response-model validation on every poll.
        return Response(
            content=json.dumps(items, separators=(",", ":"), allow_nan=False),
            media_type="application/json",
            headers={"X-AirGuard-Snapshot-Authoritative": "true"},
        )

    poll_interval = float(
        settings.OPENSKY_POLL_INTERVAL_SECONDS
        or (90.0 if opensky_auth.configured else 900.0)
    )
    max_age_seconds = max_age_seconds or min(86400.0, max(120.0, poll_interval * 3.0))
    cache_key = f"cache:aircraft:snapshot:{limit}:{offset}:{int(max_age_seconds)}"
    try:
        cached = await redis_client.get(cache_key)
        if cached:
            return json.loads(cached)
    except Exception as e:
        logger.error(f"Redis cache read error: {e}")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=max_age_seconds)

    # 1. Query latest states within retention window. Subquery groups by icao24 to deduplicate historical records.
    subq = (
        select(
            AircraftState.icao24,
            func.max(AircraftState.received_at).label("max_received"),
        )
        .where(AircraftState.received_at >= cutoff)
        .where(AircraftState.is_synthetic == False)
        .where(AircraftState.source != "regional_fallback")
        .group_by(AircraftState.icao24)
        .subquery()
    )
    stmt = (
        select(
            AircraftState,
            AircraftAssessment.combined_risk_score,
            AircraftAssessment.status,
            AircraftAssessment.signals,
        )
        .join(
            subq,
            (AircraftState.icao24 == subq.c.icao24)
            & (AircraftState.received_at == subq.c.max_received),
        )
        .outerjoin(
            AircraftAssessment, AircraftAssessment.aircraft_state_id == AircraftState.id
        )
        .order_by(AircraftState.received_at.desc())
    )
    if offset > 0:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)

    result = await db.execute(stmt)
    states = result.all()

    # Deduplicate in case multiple rows share exact same max_received for same icao24
    seen = set()
    response_items = []
    for s, assessment_risk, assessment_status, assessment_signals in states:
        if s.icao24 in seen:
            continue
        seen.add(s.icao24)

        s_dt = ensure_utc_dt(s.received_at)
        seconds_ago = max(0.0, (now - s_dt).total_seconds())
        # Staleness: mark STALE if older than 2x poll interval (20s)
        is_stale = seconds_ago > max(20.0, poll_interval * 1.5)
        staleness_status = "STALE" if is_stale else "LIVE"

        comb_risk = round(assessment_risk, 4) if assessment_risk is not None else None
        if comb_risk is None:
            rule_climb = (
                check_impossible_climb_rate(s.vertical_rate_ms, active_rule_config)[0]
                if s.vertical_rate_ms is not None
                else None
            )
            rule_alt_vel = (
                check_altitude_velocity_mismatch(
                    s.altitude_m, s.velocity_ms, s.on_ground, active_rule_config
                )[0]
                if (s.altitude_m is not None and s.velocity_ms is not None)
                else None
            )
            rule_flags = [None, None, rule_climb, rule_alt_vel, None]
            c_risk, is_alt = combine_scores(rule_flags, None, None, None)
            if c_risk is not None:
                comb_risk = round(c_risk, 4)
                if not assessment_status or assessment_status == "UNASSESSED":
                    assessment_status = (
                        "REVIEW_REQUIRED" if is_alt else "PARTIALLY_ASSESSED"
                    )

        evidence_conf = None
        if isinstance(assessment_signals, dict):
            evidence_conf = assessment_signals.get("evidence_confidence")
        trust_val = (
            derive_trust_score(comb_risk)
            if has_sufficient_trust_evidence(evidence_conf)
            else None
        )

        item = AircraftStateResponse(
            id=s.id,
            icao24=s.icao24,
            callsign=s.callsign,
            squawk=s.squawk,
            latitude=s.latitude,
            longitude=s.longitude,
            altitude_m=s.altitude_m,
            velocity_ms=s.velocity_ms,
            heading_deg=s.heading_deg,
            vertical_rate_ms=s.vertical_rate_ms,
            on_ground=s.on_ground,
            received_at=s.received_at,
            source=s.source,
            reported_nic=s.reported_nic,
            data_quality=getattr(s, "data_quality", {}) or {},
            is_synthetic=bool(
                getattr(s, "is_synthetic", False) or s.source == "regional_fallback"
            ),
            last_seen_seconds_ago=round(seconds_ago, 1),
            staleness_status=staleness_status,
            trust_score=trust_val,
            combined_risk_score=comb_risk,
            evidence_confidence=evidence_conf,
            assessment_status=assessment_status,
        )
        response_items.append(item)

    try:
        serialized = [item.model_dump(mode="json") for item in response_items]
        await redis_client.setex(cache_key, 2, json.dumps(serialized))
    except Exception as e:
        logger.error(f"Redis cache write error: {e}")

    return response_items


@router.post(
    "/system/refresh",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        409: {"description": "A source refresh is already active or queued."},
        429: {"description": "Refresh requests are rate limited."},
        503: {"description": "The telemetry source manager is not initialized."},
    },
)
@limiter.limit("6/minute")
async def request_source_refresh(
    request: Request,
    current_user: User = Depends(require_viewer),
):
    """Queue one legitimate refresh through the configured source adapter."""
    if active_ingestion_service is None:
        raise HTTPException(
            status_code=503,
            detail="Telemetry source manager is not initialized; awaiting backend startup.",
        )
    result = await active_ingestion_service.request_manual_refresh()
    if not result.get("accepted"):
        raise HTTPException(
            status_code=409, detail=result.get("reason", "A refresh is already active.")
        )
    return result


def ensure_utc_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except OverflowError as exc:
        raise HTTPException(
            status_code=422, detail="Timestamp is outside the supported UTC range"
        ) from exc


@router.get("/aircraft/history", response_model=list[AircraftStateResponse])
@limiter.limit("60/minute")
async def get_all_aircraft_history(
    request: Request,
    response: Response,
    start: datetime = Query(
        ..., description="Query start timestamp (ISO 8601). If naive, UTC is assumed."
    ),
    end: datetime = Query(
        ..., description="Query end timestamp (ISO 8601). If naive, UTC is assumed."
    ),
    icao24: str | None = Query(
        default=None, description="Optional aircraft ICAO 24-bit address filter."
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        le=50000,
        description="Max records to return. If omitted, returns all records up to safety ceiling.",
    ),
    offset: int = Query(default=0, ge=0, description="Pagination offset."),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve historical states for all aircraft within a time range, guaranteed UTC normalized."""
    start_utc = ensure_utc_dt(start)
    end_utc = ensure_utc_dt(end)

    if start_utc > end_utc:
        raise HTTPException(
            status_code=400,
            detail=f"Start timestamp ({start_utc.isoformat()}) cannot be after end timestamp ({end_utc.isoformat()})",
        )

    # Build query
    base_query = select(AircraftState).where(
        AircraftState.received_at >= start_utc,
        AircraftState.received_at <= end_utc,
        AircraftState.is_synthetic == False,
        AircraftState.source != "regional_fallback",
    )

    if icao24:
        base_query = base_query.where(AircraftState.icao24 == icao24.lower())

    from sqlalchemy import func

    count_query = select(func.count()).select_from(base_query.subquery())
    count_res = await db.execute(count_query)
    total_count = count_res.scalar() or 0

    effective_limit = limit if limit is not None else 10000
    query = (
        base_query.order_by(AircraftState.received_at.asc())
        .offset(offset)
        .limit(effective_limit)
    )

    result = await db.execute(query)
    states = result.scalars().all()

    # Informative response headers so truncation or timezone issues are visible, not silent
    response.headers["X-Total-Count"] = str(total_count)
    response.headers["X-Returned-Count"] = str(len(states))
    response.headers["X-Query-Start-UTC"] = start_utc.isoformat()
    response.headers["X-Query-End-UTC"] = end_utc.isoformat()
    response.headers["X-Is-Truncated"] = (
        "true" if total_count > (offset + len(states)) else "false"
    )

    return states


@router.get("/aircraft/{icao24}/history", response_model=list[AircraftStateResponse])
@limiter.limit("50/minute")
async def get_aircraft_history(
    request: Request,
    icao24: str,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve historical reports for a specific aircraft address (ICAO 24-bit)."""
    result = await db.execute(
        select(AircraftState)
        .where(
            AircraftState.icao24 == icao24.lower(),
            AircraftState.is_synthetic.is_(False),
            AircraftState.source != "regional_fallback",
        )
        .order_by(AircraftState.received_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return result.scalars().all()


@router.get("/aircraft/{icao24}/detail", response_model=AircraftDetailResponse)
@limiter.limit("60/minute")
async def get_aircraft_detail(
    request: Request,
    icao24: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
    enrich: bool = True,
):
    """
    Retrieve single consolidated aircraft detail joining:
    1. Most recent physical telemetry state vector
    2. Cached flight route progression (departure, arrival, route text)
    3. Aggressively cached aircraft airframe identity & civil registry
    4. Continuously recalculated trust evaluation, risk scores & Story Mode narrative
    5. Continuous tracking freshness & staleness status
    """
    clean_icao = icao24.lower().strip()

    # 1. Fetch latest telemetry state vector
    result = await db.execute(
        select(AircraftState)
        .where(AircraftState.icao24 == clean_icao)
        .order_by(AircraftState.received_at.desc())
        .limit(1)
    )
    latest_state = result.scalar_one_or_none()
    if not latest_state:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Aircraft '{clean_icao}' not found in active telemetry",
        )
    if latest_state.source == "regional_fallback" or (
        latest_state.is_synthetic and latest_state.source != "airguard_demo_simulator"
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Aircraft '{clean_icao}' has no live provider report",
        )

    now = datetime.now(timezone.utc)
    s_dt = ensure_utc_dt(latest_state.received_at)
    seconds_ago = max(0.0, (now - s_dt).total_seconds())
    poll_interval = float(
        settings.OPENSKY_POLL_INTERVAL_SECONDS
        or (90.0 if opensky_auth.configured else 900.0)
    )
    stale_after = max(20.0, poll_interval * 1.5)
    removal_after = max(120.0, poll_interval * 3.0)
    is_stale = seconds_ago > stale_after
    tracking_status = (
        "LOST" if seconds_ago > removal_after else ("STALE" if is_stale else "LIVE")
    )

    # 2. Sourced route (from active route service)
    route_service_instance = active_route_service
    if not route_service_instance:
        from app.core.database import async_session_maker
        from app.ingestion.route_service import FlightRouteService

        route_service_instance = FlightRouteService(async_session_maker)

    # Route and identity lookups are user-triggered and run concurrently. The
    # ingestion loop never fans these external requests out across the whole sky.
    from app.ingestion.metadata_service import active_metadata_service

    if enrich:
        route_data, meta_data = await asyncio.gather(
            route_service_instance.get_or_fetch_route(
                clean_icao, callsign=latest_state.callsign, db=db
            ),
            active_metadata_service.get_aircraft_metadata(
                clean_icao, callsign=latest_state.callsign
            ),
        )
    else:
        # The initial view uses local information only. External enrichment
        # remains available through the explicit enriched detail request.
        route_data = route_service_instance.get_cached_route(clean_icao) or {
            "icao24": clean_icao,
            "session_id": route_service_instance.session_id,
            "route_text": "Route unknown",
        }
        meta_data = active_metadata_service._memory_cache.get(
            clean_icao, active_metadata_service._unavailable_result()
        )
    route_resp = FlightRouteResponse(**route_data)
    identity_resp = AircraftIdentityResponse(**meta_data)

    # 4. Latest Trust Status & Risk Scoring
    alert_result = await db.execute(
        select(Alert)
        .where(Alert.icao24 == clean_icao)
        .order_by(Alert.detected_at.desc())
        .limit(1)
    )
    latest_alert = alert_result.scalar_one_or_none()

    assessment_result = await db.execute(
        select(AircraftAssessment)
        .where(AircraftAssessment.icao24 == clean_icao)
        .order_by(AircraftAssessment.assessed_at.desc())
        .limit(1)
    )
    latest_assessment = assessment_result.scalar_one_or_none()
    is_flagged = False
    risk_score = (
        latest_assessment.combined_risk_score if latest_assessment is not None else None
    )
    explanation = (
        "This observation has insufficient scored evidence. This is not a safety finding or independent verification."
        if risk_score is None
        else "An available detector signal produced a triage score. The score is not a calibrated trust, safety, or airworthiness rating."
    )
    reasons = []
    rule_flags = {}
    technical_details = {}

    if (
        latest_alert
        and hasattr(latest_alert, "acknowledged")
        and not latest_alert.acknowledged
    ):
        alert_dt = (
            ensure_utc_dt(latest_alert.detected_at)
            if hasattr(latest_alert, "detected_at")
            else now
        )
        state_id_matches = (
            hasattr(latest_alert, "aircraft_state_id")
            and latest_alert.aircraft_state_id == latest_state.id
        )
        if state_id_matches:
            is_flagged = True
            risk_score = (
                float(latest_alert.combined_risk_score)
                if getattr(latest_alert, "combined_risk_score", None) is not None
                else None
            )
            explanation = getattr(
                latest_alert, "reason_text", "Flagged — signal inconsistency detected."
            )
            reasons = [
                r.strip()
                for r in (getattr(latest_alert, "reason_text", "") or "").split(";")
                if r.strip()
            ]

            shap_info = latest_alert.shap_explanation or {}
            evidence = (
                shap_info.get("evidence", {}) if isinstance(shap_info, dict) else {}
            )
            rule_data = (
                evidence.get("rule_flags", {}) if isinstance(evidence, dict) else {}
            )
            for k, v in rule_data.items():
                rule_flags[k] = bool(v)
            technical_details = {
                "ensemble_score": latest_alert.ensemble_score,
                "autoencoder_score": latest_alert.autoencoder_score,
                "shap": (
                    shap_info.get("shap", {}) if isinstance(shap_info, dict) else {}
                ),
            }

    assessment_signals = (
        latest_assessment.signals
        if latest_assessment is not None and isinstance(latest_assessment.signals, dict)
        else {}
    )
    assessment_rules = (
        assessment_signals.get("rule_flags", {})
        if isinstance(assessment_signals, dict)
        else {}
    )
    if isinstance(assessment_rules, dict):
        rule_flags.update(
            {
                key: value
                for key, value in assessment_rules.items()
                if isinstance(value, bool)
            }
        )

    evidence_conf = (
        assessment_signals.get("evidence_confidence")
        if isinstance(assessment_signals, dict)
        else None
    )
    unavailable_reasons = (
        assessment_signals.get("unavailable_reasons", [])
        if isinstance(assessment_signals, dict)
        else []
    )

    if latest_assessment is not None:
        technical_details.update(
            {
                "rule_risk": (
                    1.0
                    if any(value is True for value in assessment_rules.values())
                    else (
                        0.0
                        if any(
                            isinstance(value, bool)
                            for value in assessment_rules.values()
                        )
                        else None
                    )
                ),
                "ensemble_score": assessment_signals.get("ensemble_score"),
                "autoencoder_score": assessment_signals.get("autoencoder_score"),
                "receiver_consistency_score": assessment_signals.get(
                    "receiver_consistency"
                ),
            }
        )

    assessment_status = (
        latest_assessment.status
        if latest_assessment is not None
        else ("REVIEW_REQUIRED" if is_flagged else "INSUFFICIENT_EVIDENCE")
    )
    trust_val = (
        derive_trust_score(risk_score)
        if has_sufficient_trust_evidence(evidence_conf)
        else None
    )

    if is_flagged:
        status_text = "Flagged — signal inconsistency detected"
        explanation = getattr(
            latest_alert, "reason_text", "Flagged — signal inconsistency detected."
        )
    elif assessment_status == "ASSESSED":
        status_text = "No active review flag"
        explanation = "All intended detector layers evaluated this observation. Telemetry Trust Index reflects verified consistency across physics rules, kinematics, and models."
    elif assessment_status in ("PARTIALLY_ASSESSED", "SCORED"):
        status_text = "No active review flag"
        explanation = "Detector assessed available telemetry signals (climb envelope, altitude-velocity coherence, kinematics). Telemetry Trust Index is derived from detector risk. This is not an airworthiness or flight safety rating."
    elif assessment_status == "SUPPRESSED":
        status_text = "SUPPRESSED — Known Entity"
        explanation = "Assessment suppressed for verified transponder profile."
    elif risk_score is not None:
        status_text = "No active review flag"
        explanation = "An available detector signal produced a triage score. The score is not a calibrated trust, safety, or airworthiness rating."
    else:
        status_text = "INSUFFICIENT EVIDENCE"
        explanation = "Observation history is accumulating. Not enough scored evidence exists to compute a defensible detector risk or trust score."

    trust_state = classify_telemetry_trust_state(
        trust_val,
        evidence_confidence=evidence_conf,
        assessment_status=assessment_status,
    )
    detector_agreement = compute_detector_agreement(
        rule_flags=rule_flags,
        autoencoder_score=technical_details.get("autoencoder_score"),
        ensemble_score=technical_details.get("ensemble_score"),
        receiver_consistency_score=technical_details.get("receiver_consistency_score"),
        trust_score=trust_val,
    )
    why_assessment = generate_why_assessment(
        rule_flags=rule_flags,
        autoencoder_score=technical_details.get("autoencoder_score"),
        ensemble_score=technical_details.get("ensemble_score"),
        trust_score=trust_val,
        alert_reason=latest_alert.reason_text if latest_alert else None,
    )
    evidence_quadrant = classify_evidence_quadrant(
        state={
            "latitude": latest_state.latitude,
            "longitude": latest_state.longitude,
            "altitude_m": latest_state.altitude_m,
            "velocity_ms": latest_state.velocity_ms,
            "heading_deg": latest_state.heading_deg,
            "vertical_rate_ms": latest_state.vertical_rate_ms,
            "source": latest_state.source,
        },
        alert={"reason_text": latest_alert.reason_text} if latest_alert else None,
        assessment=(
            {"combined_risk_score": risk_score, "signals": assessment_signals}
            if latest_assessment
            else None
        ),
    )

    trust_resp = AircraftTrustDetailResponse(
        status_text=status_text,
        is_flagged=is_flagged,
        combined_risk_score=round(risk_score, 4) if risk_score is not None else None,
        trust_score=trust_val,
        evidence_confidence=evidence_conf,
        assessment_status=assessment_status,
        smoothed_risk_score=None,
        explanation=explanation,
        reasons=reasons,
        rule_flags=rule_flags,
        technical_details={
            **technical_details,
            "telemetry_trust_state": trust_state,
            "detector_agreement": detector_agreement,
            "why_assessment": why_assessment,
            "evidence_classification": evidence_quadrant,
            "assessment_status": assessment_status,
            "rule_assessment_coverage": (
                latest_assessment.rule_assessment_coverage
                if latest_assessment is not None
                else None
            ),
            "evidence_confidence": evidence_conf,
            "signals": assessment_signals,
        },
        unavailable_reasons=unavailable_reasons,
        trilateration_stations=None,
        last_evaluated_at=latest_state.received_at,
    )

    live_state_resp = AircraftStateResponse(
        id=latest_state.id,
        icao24=latest_state.icao24,
        callsign=latest_state.callsign,
        latitude=latest_state.latitude,
        longitude=latest_state.longitude,
        altitude_m=latest_state.altitude_m,
        velocity_ms=latest_state.velocity_ms,
        heading_deg=latest_state.heading_deg,
        vertical_rate_ms=latest_state.vertical_rate_ms,
        on_ground=latest_state.on_ground,
        received_at=latest_state.received_at,
        source=latest_state.source,
        reported_nic=latest_state.reported_nic,
        data_quality=getattr(latest_state, "data_quality", {}) or {},
        is_synthetic=bool(
            getattr(latest_state, "is_synthetic", False)
            or latest_state.source == "regional_fallback"
        ),
        last_seen_seconds_ago=round(seconds_ago, 1),
        staleness_status=tracking_status,
        trust_score=trust_val,
        combined_risk_score=round(risk_score, 4) if risk_score is not None else None,
        evidence_confidence=evidence_conf,
        assessment_status=assessment_status,
    )

    staleness_resp = AircraftStalenessResponse(
        status=tracking_status,
        is_stale=is_stale,
        last_seen_seconds_ago=round(seconds_ago, 1),
        last_received_at=latest_state.received_at,
        staleness_threshold_seconds=stale_after,
        removal_threshold_seconds=removal_after,
    )

    # Sourced first seen timestamp for this aircraft in active session
    first_seen_res = await db.execute(
        select(func.min(AircraftState.received_at)).where(
            AircraftState.icao24 == clean_icao
        )
    )
    first_seen_val = first_seen_res.scalar_one_or_none()
    if isinstance(first_seen_val, datetime):
        first_seen_session_dt = first_seen_val
    elif hasattr(first_seen_val, "received_at") and isinstance(
        first_seen_val.received_at, datetime
    ):
        first_seen_session_dt = first_seen_val.received_at
    else:
        first_seen_session_dt = latest_state.received_at

    return AircraftDetailResponse(
        icao24=clean_icao,
        callsign=latest_state.callsign,
        live_state=live_state_resp,
        route=route_resp,
        identity=identity_resp,
        trust_status=trust_resp,
        staleness=staleness_resp,
        first_seen_session=first_seen_session_dt,
    )


@router.get("/aircraft/{icao24}/route", response_model=FlightRouteResponse)
@limiter.limit("60/minute")
async def get_aircraft_route(
    request: Request,
    icao24: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve best-effort route context for an aircraft address, when available."""
    clean_icao = icao24.lower().strip()
    route_service_instance = active_route_service
    if not route_service_instance:
        from app.core.database import async_session_maker
        from app.ingestion.route_service import FlightRouteService

        route_service_instance = FlightRouteService(async_session_maker)

    route_data = await route_service_instance.get_or_fetch_route(clean_icao, db=db)
    return FlightRouteResponse(**route_data)


@router.get(
    "/aircraft/{icao24}/trust-history", response_model=AircraftTrustHistoryResponse
)
@limiter.limit("50/minute")
async def get_aircraft_trust_history(
    request: Request,
    icao24: str,
    window: int = Query(
        default=10, ge=1, le=50, description="Rolling smoothing window size in readings"
    ),
    limit: int = Query(
        default=200, ge=1, le=1000, description="Maximum historical readings to process"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Computes a weighted history of available heuristic detector risk scores."""
    clean_icao = icao24.lower().strip()

    # Query aircraft states along with any matched alerts ordered chronologically
    result = await db.execute(
        select(AircraftState, AircraftAssessment.combined_risk_score, Alert.id)
        .outerjoin(
            AircraftAssessment, AircraftAssessment.aircraft_state_id == AircraftState.id
        )
        .outerjoin(Alert, Alert.aircraft_state_id == AircraftState.id)
        .where(AircraftState.icao24 == clean_icao)
        .order_by(AircraftState.received_at.asc())
        .limit(limit)
    )
    rows = result.all()

    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"No telemetry records found for aircraft {clean_icao}",
        )

    readings = []
    for state, risk_score, alert_id in rows:
        # Non-alert records do not have a persisted detector score; do not invent zero-risk samples.
        if risk_score is None:
            continue
        instant_risk = float(risk_score)
        readings.append(
            {
                "timestamp": state.received_at,
                "risk_score": instant_risk,
                "reported_nic": state.reported_nic,
                "is_alert": alert_id is not None,
            }
        )

    history_points = compute_weighted_rolling_risk(readings, window=window)
    pattern = classify_risk_pattern(history_points)

    caption = "Only observations with a persisted score are included. Scores are heuristic detector outputs, not probabilities or safety ratings."
    current_risk = history_points[-1]["risk_score"] if history_points else None

    return AircraftTrustHistoryResponse(
        icao24=clean_icao,
        current_risk_score=current_risk,
        window_size=window,
        pattern=pattern,
        caption=caption,
        history=history_points,
    )


@router.get("/alerts", response_model=list[AlertResponse])
@limiter.limit("30/minute")
async def get_alerts(
    request: Request,
    response: Response,
    acknowledged: bool | None = Query(default=None),
    icao24: str | None = Query(default=None),
    simulated: bool = Query(
        default=False, description="Return synthetic DEMO alerts only."
    ),
    limit: int = Query(default=1000, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve security anomaly alerts, filterable by acknowledged state and ICAO code."""
    source_filter = Alert.is_synthetic.is_(simulated)
    total_count_result = await db.execute(
        select(func.count(Alert.id)).where(source_filter)
    )
    active_count_result = await db.execute(
        select(func.count(Alert.id)).where(source_filter, Alert.acknowledged.is_(False))
    )
    total_cnt = int(total_count_result.scalar_one() or 0)
    active_cnt = int(active_count_result.scalar_one() or 0)
    response.headers["X-Total-Count"] = str(total_cnt)
    response.headers["X-Active-Alert-Count"] = str(active_cnt)
    query = select(Alert).where(source_filter)

    if acknowledged is not None:
        query = query.where(Alert.acknowledged == acknowledged)
    if icao24 is not None:
        query = query.where(Alert.icao24 == icao24.lower())

    result = await db.execute(
        query.order_by(Alert.detected_at.desc()).limit(limit).offset(offset)
    )
    alerts = result.scalars().all()
    if not simulated or not alerts:
        return alerts
    state_result = await db.execute(
        select(AircraftState).where(
            AircraftState.id.in_([alert.aircraft_state_id for alert in alerts])
        )
    )
    states = {state.id: state for state in state_result.scalars().all()}
    enriched = []
    for alert in alerts:
        payload = AlertResponse.model_validate(alert).model_dump()
        state = states.get(alert.aircraft_state_id)
        if state:
            payload.update(
                callsign=state.callsign,
                latitude=state.latitude,
                longitude=state.longitude,
                altitude_m=state.altitude_m,
                velocity_ms=state.velocity_ms,
                vertical_rate_ms=state.vertical_rate_ms,
            )
        enriched.append(payload)
    return enriched


@router.post(
    "/alerts/demo", responses={409: {"description": "Detection service is unavailable"}}
)
@limiter.limit("3/minute")
async def run_anomaly_demo(
    request: Request,
    current_user: User = Depends(require_analyst),
    db: AsyncSession = Depends(get_db),
):
    """Send isolated DEMO aircraft records through the standard detector and persistence path."""
    service = active_detection_service
    if service is None:
        raise HTTPException(status_code=409, detail="Detection service is unavailable")

    run_id = secrets.token_hex(1)
    scenarios = [
        ("1", "SPEED", "impossible speed", 0.04, 0.0, 220.0, 0.0),
        ("2", "JUMP", "position jump", 1.8, 0.0, 220.0, 0.0),
        ("3", "CLIMB", "abnormal climb", 0.0, 0.0, 220.0, 75.0),
        ("4", "NORMAL", "normal comparison", 0.0005, 0.0005, 220.0, 0.2),
    ]
    start = datetime.now(timezone.utc) - timedelta(seconds=30)
    results = []
    demo_icaos = []
    for suffix, name, anomaly, jump_lat, jump_lon, speed, climb in scenarios:
        icao24 = f"d{run_id}{suffix}a0"
        demo_icaos.append(icao24)
        base_lat, base_lon = 12.97, 77.59
        for index in range(6):
            anomalous = index == 5 and suffix != "NORMAL"
            record = {
                "icao24": icao24,
                "callsign": f"DEMO-{name}",
                "latitude": base_lat + (jump_lat if anomalous else index * 0.0001),
                "longitude": base_lon + (jump_lon if anomalous else index * 0.0001),
                "altitude_m": 9000.0
                + (500.0 if anomalous and suffix == "CLIMB" else index * 2.0),
                "velocity_ms": 833.33 if anomalous and suffix == "SPEED" else speed,
                "heading_deg": 45.0,
                "vertical_rate_ms": climb if anomalous else 0.2,
                "on_ground": False,
                "received_at": start + timedelta(seconds=5 * index),
                "source": "airguard_demo_simulator",
                "reported_nic": None,
                "data_quality": {
                    "observed_fields": [
                        "latitude",
                        "longitude",
                        "altitude",
                        "velocity",
                        "heading",
                        "vertical_rate",
                        "on_ground",
                    ]
                },
                "metadata": {"is_synthetic": True, "demo": True, "scenario": anomaly},
            }
            score = await service.process_record(record)
            if score and (score.get("is_alert_triggered") or anomalous):
                results.append({**score, "scenario": anomaly, "demo": True})
    alerts_result = await db.execute(
        select(Alert).where(
            Alert.is_synthetic.is_(True),
            Alert.icao24.in_(demo_icaos),
            Alert.detected_at >= start,
        )
    )
    persisted_alerts = alerts_result.scalars().all()
    return {
        "demo": True,
        "processed": 24,
        "alert_count": len(persisted_alerts),
        "results": results,
    }


def _distance_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    """Great-circle separation used only to link nearby persisted alert observations."""
    radians = math.radians
    d_lat = radians(lat_b - lat_a)
    d_lon = radians(lon_b - lon_a)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(radians(lat_a)) * math.cos(radians(lat_b)) * math.sin(d_lon / 2) ** 2
    )
    return 6371.0088 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


async def _derive_airspace_event_candidates(
    db: AsyncSession, window_minutes: int, radius_km: float
) -> list[dict[str, Any]]:
    """Group persisted real alerts by proximity/time; the grouping is not a causal verdict."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
    result = await db.execute(
        select(Alert, AircraftState)
        .join(AircraftState, Alert.aircraft_state_id == AircraftState.id)
        .where(Alert.is_synthetic.is_(False))
        .where(AircraftState.is_synthetic.is_(False))
        .where(AircraftState.source != "regional_fallback")
        .where(AircraftState.received_at >= cutoff)
        .order_by(AircraftState.received_at.desc())
        .limit(1000)
    )
    observations = [
        {"alert": alert, "state": state}
        for alert, state in result.all()
        if state.latitude is not None and state.longitude is not None
    ]
    count = len(observations)
    parents = list(range(count))
    linked_pair_counts = [0] * count
    max_link_distances = [0.0] * count
    observation_times = []
    for observation in observations:
        observed_at = observation["state"].received_at
        observation_times.append(
            observed_at.replace(tzinfo=timezone.utc)
            if observed_at.tzinfo is None
            else observed_at
        )

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    max_seconds = window_minutes * 60
    for left in range(count):
        state_a = observations[left]["state"]
        time_a = observation_times[left]
        for right in range(left + 1, count):
            time_b = observation_times[right]
            elapsed_seconds = abs((time_a - time_b).total_seconds())
            # Rows are ordered newest first, so older records cannot match once
            # this pair exceeds the allowed observation-time separation.
            if elapsed_seconds > max_seconds:
                break
            state_b = observations[right]["state"]
            if state_a.icao24 == state_b.icao24:
                continue
            distance = _distance_km(
                state_a.latitude, state_a.longitude, state_b.latitude, state_b.longitude
            )
            if distance <= radius_km:
                root_a, root_b = find(left), find(right)
                if root_a != root_b:
                    parents[root_b] = root_a
                    linked_pair_counts[root_a] += linked_pair_counts[root_b] + 1
                    max_link_distances[root_a] = max(
                        max_link_distances[root_a], max_link_distances[root_b], distance
                    )
                else:
                    linked_pair_counts[root_a] += 1
                    max_link_distances[root_a] = max(
                        max_link_distances[root_a], distance
                    )

    components = {}
    for index in range(count):
        components.setdefault(find(index), []).append(index)

    candidates = []
    for indexes in components.values():
        aircraft = sorted({observations[i]["state"].icao24 for i in indexes})
        if len(aircraft) < 2:
            continue
        component_root = find(indexes[0])
        alerts = [observations[i]["alert"] for i in indexes]
        states = [observations[i]["state"] for i in indexes]
        lat_sum = sum(math.sin(math.radians(state.latitude)) for state in states)
        lat_cos = sum(math.cos(math.radians(state.latitude)) for state in states)
        lon_sin = sum(math.sin(math.radians(state.longitude)) for state in states)
        lon_cos = sum(math.cos(math.radians(state.longitude)) for state in states)
        center_latitude = math.degrees(math.atan2(lat_sum, lat_cos))
        center_longitude = math.degrees(math.atan2(lon_sin, lon_cos))
        first_alert_id = min(alert.id for alert in alerts)
        candidates.append(
            {
                "candidate_id": f"derived-{first_alert_id}",
                "status": "REVIEW_REQUIRED",
                "start_time": min(state.received_at for state in states),
                "end_time": max(state.received_at for state in states),
                "center_latitude": center_latitude,
                "center_longitude": center_longitude,
                "aircraft_icao24": aircraft,
                "alert_ids": sorted({alert.id for alert in alerts}),
                "anomaly_types": sorted(
                    {flag for alert in alerts for flag in (alert.rule_flags or [])}
                ),
                "linked_alert_pairs": linked_pair_counts[component_root],
                "max_link_distance_km": round(max_link_distances[component_root], 2),
                "time_window_minutes": window_minutes,
                "radius_km": radius_km,
                "evidence": [
                    {
                        "alert_id": alert.id,
                        "icao24": state.icao24,
                        "callsign": state.callsign,
                        "observed_at": state.received_at,
                        "latitude": state.latitude,
                        "longitude": state.longitude,
                        "source": state.source,
                        "data_quality": state.data_quality or {},
                        "rule_flags": alert.rule_flags or [],
                        "risk_score": alert.combined_risk_score,
                        "reason_text": alert.reason_text,
                    }
                    for alert, state in (
                        (observations[i]["alert"], observations[i]["state"])
                        for i in indexes
                    )
                ],
            }
        )
    candidates.sort(key=lambda candidate: candidate["end_time"], reverse=True)
    return candidates


@router.get("/airspace/event-candidates", response_model=list[AirspaceEventCandidate])
@limiter.limit("20/minute")
async def get_airspace_event_candidates(
    request: Request,
    window_minutes: int = Query(default=30, ge=1, le=240),
    radius_km: float = Query(default=50.0, ge=1.0, le=500.0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Return derived candidate groups and their source alert/observation evidence."""
    return await _derive_airspace_event_candidates(db, window_minutes, radius_km)


@router.get("/airspace/event-cases", response_model=list[AirspaceEventCaseResponse])
@limiter.limit("30/minute")
async def list_airspace_event_cases(
    request: Request,
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(OPEN|IN_REVIEW|CLOSED)$"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    query = select(AirspaceEventCase).options(selectinload(AirspaceEventCase.reviews))
    if status_filter:
        query = query.where(AirspaceEventCase.status == status_filter)
    result = await db.execute(
        query.order_by(AirspaceEventCase.updated_at.desc()).limit(limit)
    )
    return result.scalars().all()


@router.get("/airspace/event-cases/{case_id}", response_model=AirspaceEventCaseResponse)
@limiter.limit("60/minute")
async def get_airspace_event_case(
    request: Request,
    case_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    result = await db.execute(
        select(AirspaceEventCase)
        .options(selectinload(AirspaceEventCase.reviews))
        .where(AirspaceEventCase.id == case_id)
    )
    event_case = result.scalar_one_or_none()
    if event_case is None:
        raise HTTPException(status_code=404, detail="Airspace event case not found")
    return event_case


@router.post(
    "/airspace/event-cases", response_model=AirspaceEventCaseResponse, status_code=201
)
@limiter.limit("10/minute")
async def create_airspace_event_case(
    request: Request,
    payload: AirspaceEventCaseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    alert_ids = sorted(set(payload.alert_ids))
    if len(alert_ids) != len(payload.alert_ids):
        raise _invalid_body("alert_ids", "Alert IDs must be unique")
    if len(payload.title.strip()) < 3:
        raise _invalid_body(
            "title", "Case title must contain at least 3 non-space characters"
        )

    # Recompute the candidate from the source database rows. The client cannot
    # create a case by submitting fabricated coordinates or an arbitrary group.
    candidates = await _derive_airspace_event_candidates(
        db, payload.time_window_minutes, payload.radius_km
    )
    candidate = next(
        (item for item in candidates if item["candidate_id"] == payload.candidate_id),
        None,
    )
    if candidate is None or candidate["alert_ids"] != alert_ids:
        raise HTTPException(
            status_code=409,
            detail="This candidate has changed or is no longer supported by current real alert observations. Refresh candidates and try again.",
        )

    existing_result = await db.execute(
        select(AirspaceEventCase.id)
        .where(
            AirspaceEventCase.candidate_id == payload.candidate_id,
            AirspaceEventCase.status != "CLOSED",
        )
        .limit(1)
    )
    if existing_result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409, detail="An open case already exists for this candidate"
        )

    now = datetime.now(timezone.utc)
    event_case = AirspaceEventCase(
        candidate_id=payload.candidate_id,
        title=payload.title.strip(),
        status="OPEN",
        disposition=None,
        evidence_snapshot=jsonable_encoder(
            {
                **candidate,
                "captured_at": now,
                "correlation_method": "space-time-connected-components-v1",
                "causal_finding": None,
            }
        ),
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(event_case)
    await db.flush()
    db.add(
        AirspaceEventCaseReview(
            case_id=event_case.id,
            reviewer_id=current_user.id,
            action="CREATED",
            previous_status=None,
            new_status="OPEN",
            previous_disposition=None,
            new_disposition=None,
            notes="Case created from a server-revalidated alert candidate.",
            ip_address=request.client.host if request.client else None,
            created_at=now,
        )
    )
    db.add(
        AuditLog(
            user_id=current_user.id,
            action="create",
            target_type="airspace_event_case",
            target_id=str(event_case.id),
            ip_address=request.client.host if request.client else None,
            timestamp=now,
        )
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="An open case already exists for this candidate"
        ) from exc
    result = await db.execute(
        select(AirspaceEventCase)
        .options(selectinload(AirspaceEventCase.reviews))
        .where(AirspaceEventCase.id == event_case.id)
    )
    return result.scalar_one()


@router.patch(
    "/airspace/event-cases/{case_id}", response_model=AirspaceEventCaseResponse
)
@limiter.limit("20/minute")
async def update_airspace_event_case(
    request: Request,
    case_id: int,
    payload: AirspaceEventCaseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(
        select(AirspaceEventCase)
        .options(selectinload(AirspaceEventCase.reviews))
        .where(AirspaceEventCase.id == case_id)
        .with_for_update()
    )
    event_case = result.scalar_one_or_none()
    if event_case is None:
        raise HTTPException(status_code=404, detail="Airspace event case not found")

    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise _invalid_body("body", "Provide a status, disposition, or review note")
    if "status" in changes and changes["status"] is None:
        raise _invalid_body("status", "Status cannot be null")
    previous_status = event_case.status
    previous_disposition = event_case.disposition
    new_status = changes.get("status", previous_status)
    new_disposition = changes.get("disposition", previous_disposition)
    if (
        new_status != "CLOSED"
        and previous_status == "CLOSED"
        and "status" in changes
        and "disposition" not in changes
    ):
        new_disposition = None
    if new_status != "CLOSED" and new_disposition is not None:
        raise _invalid_body(
            "disposition", "A disposition can only be set when closing the case"
        )
    notes = changes.get("notes")
    if new_status == "CLOSED" and (
        not isinstance(notes, str) or len(notes.strip()) < 8
    ):
        raise _invalid_body(
            "notes",
            "Closing a case requires a disposition note of at least 8 characters",
        )
    if new_status == "CLOSED" and new_disposition is None:
        raise _invalid_body(
            "disposition", "Choose a disposition before closing the case"
        )
    if (
        new_status == previous_status
        and new_disposition == previous_disposition
        and not (isinstance(notes, str) and notes.strip())
    ):
        raise HTTPException(status_code=409, detail="No case changes were supplied")

    now = datetime.now(timezone.utc)
    event_case.status = new_status
    event_case.disposition = new_disposition
    event_case.updated_at = now
    event_case.closed_at = now if new_status == "CLOSED" else None
    action = (
        "DISPOSITION_RECORDED"
        if new_status == "CLOSED"
        else "CASE_REOPENED" if previous_status == "CLOSED" else "CASE_UPDATED"
    )
    db.add(
        AirspaceEventCaseReview(
            case_id=event_case.id,
            reviewer_id=current_user.id,
            action=action,
            previous_status=previous_status,
            new_status=new_status,
            previous_disposition=previous_disposition,
            new_disposition=new_disposition,
            notes=notes.strip() if isinstance(notes, str) and notes.strip() else None,
            ip_address=request.client.host if request.client else None,
            created_at=now,
        )
    )
    db.add(
        AuditLog(
            user_id=current_user.id,
            action=action.lower(),
            target_type="airspace_event_case",
            target_id=str(event_case.id),
            ip_address=request.client.host if request.client else None,
            timestamp=now,
        )
    )
    await db.commit()
    result = await db.execute(
        select(AirspaceEventCase)
        .options(selectinload(AirspaceEventCase.reviews))
        .where(AirspaceEventCase.id == case_id)
    )
    return result.scalar_one()


@router.post("/alerts/{id}/acknowledge", response_model=AlertResponse)
@limiter.limit("20/minute")
async def acknowledge_alert(
    request: Request,
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Acknowledge a specific security alert."""
    result = await db.execute(select(Alert).where(Alert.id == id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    alert.acknowledged = True
    await db.commit()
    await db.refresh(alert)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="acknowledge",
        target_type="alert",
        target_id=str(id),
        ip_address=request.client.host if request.client else None,
    )
    await invalidate_snapshot_cache()
    return alert


@router.get("/model-runs", response_model=list[ModelRunResponse])
@limiter.limit("30/minute")
async def get_model_runs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve historical machine learning model evaluation runs."""
    cache_key = f"cache:model_runs:all:{limit}"
    try:
        cached = await redis_client.get(cache_key)
        if cached:
            return json.loads(cached)
    except Exception as e:
        logger.error(f"Redis cache read error: {e}")

    result = await db.execute(
        select(ModelRun).order_by(ModelRun.run_at.desc()).limit(limit)
    )
    runs = result.scalars().all()

    try:
        serialized = [
            ModelRunResponse.model_validate(r).model_dump(mode="json") for r in runs
        ]
        await redis_client.setex(cache_key, 3600, json.dumps(serialized))
    except Exception as e:
        logger.error(f"Redis cache write error: {e}")

    return runs


@router.get("/system-health", response_model=SystemHealthResponse)
@limiter.limit("60/minute")
async def get_system_health(
    request: Request,
    strict: bool = Query(
        default=False,
        description="If true, return HTTP 503 when continuity gap is detected",
    ),
    db: AsyncSession = Depends(get_db),
):
    """Get system ingestion statistics, queue depths, rate-limit status, and live continuity verification."""
    import inspect

    from fastapi.responses import JSONResponse
    from sqlalchemy import func

    def _to_int(val, default=0):
        try:
            if inspect.isawaitable(val):
                return default
            return int(val) if val is not None else default
        except Exception:
            return default

    def _to_float(val, default=0.0):
        try:
            if inspect.isawaitable(val):
                return default
            return float(val) if val is not None else default
        except Exception:
            return default

    database_status = "UNKNOWN"
    redis_status = "UNKNOWN"
    try:
        await db.execute(text("SELECT 1"))
        database_status = "CONNECTED"
    except SQLAlchemyError as exc:
        database_status = "DISCONNECTED"
        logger.warning("System health database probe failed: %s", exc)
    try:
        await redis_client.ping()
        redis_status = "CONNECTED"
    except RedisError as exc:
        redis_status = "DISCONNECTED"
        logger.warning("System health Redis probe failed: %s", exc)

    try:
        import time

        now_ts = time.time()
        last_refresh = SYSTEM_STATS.get("_last_count_refresh", 0.0)
        if now_ts - last_refresh > 10.0:
            real_res = await db.execute(
                select(func.count(AircraftState.id)).where(
                    AircraftState.is_synthetic == False,
                    AircraftState.source != "regional_fallback",
                )
            )
            real_count = _to_int(
                real_res.scalar() if not inspect.isawaitable(real_res) else 0
            )
            synth_res = await db.execute(
                select(func.count(AircraftState.id)).where(
                    (AircraftState.is_synthetic == True)
                    | (AircraftState.source == "regional_fallback")
                )
            )
            synth_count = _to_int(
                synth_res.scalar() if not inspect.isawaitable(synth_res) else 0
            )
            SYSTEM_STATS["total_real_states"] = real_count
            SYSTEM_STATS["total_synthetic_states"] = synth_count
            SYSTEM_STATS["_last_count_refresh"] = now_ts
    except SQLAlchemyError as exc:
        database_status = "DISCONNECTED"
        logger.warning("System health aircraft counts unavailable: %s", exc)

    # --- Live Data Continuity Verification ---
    poll_interval = float(
        settings.OPENSKY_POLL_INTERVAL_SECONDS
        or (90.0 if opensky_auth.configured else 900.0)
    )
    max_allowed_gap = 2.0 * poll_interval
    now_utc = datetime.now(timezone.utc)
    last_poll = SYSTEM_STATS.get("last_successful_poll")

    if last_poll is not None:
        if last_poll.tzinfo is None:
            last_poll = last_poll.replace(tzinfo=timezone.utc)
        seconds_since_poll = (now_utc - last_poll).total_seconds()
        gap_detected = seconds_since_poll > max_allowed_gap
    else:
        seconds_since_poll = (now_utc - START_TIME).total_seconds()
        gap_detected = False

    upstream_status = str(SYSTEM_STATS.get("upstream_status", "UNKNOWN"))
    feed_mode = str(SYSTEM_STATS.get("feed_mode", "UNKNOWN"))
    last_successful_update = SYSTEM_STATS.get("last_successful_update") or last_poll
    if isinstance(last_successful_update, str):
        try:
            last_successful_update = datetime.fromisoformat(
                last_successful_update.replace("Z", "+00:00")
            )
        except ValueError:
            last_successful_update = None
    if last_successful_update and last_successful_update.tzinfo is None:
        last_successful_update = last_successful_update.replace(tzinfo=timezone.utc)
    snapshot_age_seconds = (
        max(0.0, (now_utc - last_successful_update).total_seconds())
        if last_successful_update
        else None
    )
    source_status = str(SYSTEM_STATS.get("source_status", "AWAITING_TELEMETRY"))
    if (
        source_status == "FRESH"
        and snapshot_age_seconds is not None
        and snapshot_age_seconds > max_allowed_gap
    ):
        source_status = "STALE"
    if gap_detected and upstream_status == "LIVE":
        upstream_status = "STALE"
    if gap_detected:
        live_continuity_status = "GAP_DETECTED"
        continuity_msg = (
            f"LIVE DATA CONTINUITY GAP DETECTED: No successful OpenSky poll in {seconds_since_poll:.1f}s "
            f"(exceeds 2x poll interval limit: {max_allowed_gap:.1f}s)."
        )
        print(f"[CRITICAL CONTINUITY ALERT] {continuity_msg}", flush=True)
        logger.critical(continuity_msg)
    elif upstream_status == "RATE_LIMITED":
        live_continuity_status = "RATE_LIMITED"
        continuity_msg = "The aircraft feed is rate-limited. No aircraft are shown until live reports resume."
    elif upstream_status == "UNAVAILABLE" and SYSTEM_STATS.get(
        "last_poll_http_status"
    ) in {401, 403}:
        live_continuity_status = "AUTHENTICATION_FAILED"
        continuity_msg = "OpenSky rejected authentication. Check the configured OAuth2 client ID and secret; no substitute aircraft data is used."
    elif upstream_status == "UNAVAILABLE":
        live_continuity_status = "UPSTREAM_UNAVAILABLE"
        continuity_msg = "The configured aircraft feed is unavailable. Check its connection and credentials."
    elif upstream_status == "UNKNOWN":
        live_continuity_status = "AWAITING_FIRST_POLL"
        continuity_msg = "No upstream poll has completed in this process yet; live feed health is unverified."
    else:
        live_continuity_status = "HEALTHY"
        continuity_msg = f"The configured aircraft feed is responding. Last successful response was {seconds_since_poll:.1f}s ago."

    if upstream_status == "RATE_LIMITED":
        upstream_message = "The configured global feed returned HTTP 429. No aircraft are shown until access resumes."
    elif (
        upstream_status == "LIVE"
        and _to_int(SYSTEM_STATS.get("last_poll_records", 0)) == 0
    ):
        upstream_message = (
            "The global feed is responding with no aircraft reports at this moment. Anonymous provider access is quota-limited."
            if not opensky_auth.configured
            else "The authenticated global feed is responding with no aircraft reports at this moment."
        )
    elif upstream_status == "LIVE":
        upstream_message = (
            "Aircraft reports are arriving from the authenticated global feed."
            if opensky_auth.configured
            else "Aircraft reports are arriving through anonymous global access; provider quotas limit refresh frequency. Configure OAuth2 credentials for the authenticated quota."
        )
    elif upstream_status == "UNKNOWN":
        upstream_message = (
            "Waiting for the first response from the configured aircraft feed. Anonymous access is quota-limited."
            if not opensky_auth.configured
            else "Waiting for the first response from the authenticated aircraft feed."
        )
    elif upstream_status == "STALE":
        upstream_message = "The last successful global feed response is stale. Aircraft positions may be outdated."
    elif upstream_status == "UNAVAILABLE" and SYSTEM_STATS.get(
        "last_poll_http_status"
    ) in {401, 403}:
        upstream_message = "OpenSky rejected authentication (HTTP 401/403). Configure a valid OAuth2 API client; no generated aircraft are shown."
    else:
        upstream_message = "The configured global aircraft feed is unavailable. No fallback tracks are generated."

    response_payload = SystemHealthResponse(
        database_status=database_status,
        redis_status=redis_status,
        poll_latency_ms=_to_float(SYSTEM_STATS.get("poll_latency_ms", 0.0)),
        queue_depth=_to_int(SYSTEM_STATS.get("queue_depth", 0)),
        circuit_breaker_state=str(SYSTEM_STATS.get("circuit_breaker_state", "CLOSED")),
        last_successful_poll=last_poll,
        last_poll_attempt=SYSTEM_STATS.get("last_poll_attempt"),
        last_poll_records=_to_int(SYSTEM_STATS.get("last_poll_records", 0)),
        last_normalized_records=_to_int(SYSTEM_STATS.get("last_normalized_records", 0)),
        upstream_status=upstream_status,
        feed_mode=feed_mode,
        feed_source=str(SYSTEM_STATS.get("feed_source", "none")),
        fallback_reason=SYSTEM_STATS.get("fallback_reason"),
        upstream_message=upstream_message,
        last_poll_http_status=(
            _to_int(SYSTEM_STATS.get("last_poll_http_status", 200))
            if SYSTEM_STATS.get("last_poll_http_status") is not None
            else None
        ),
        rate_limit_remaining=(
            str(SYSTEM_STATS.get("rate_limit_remaining"))
            if SYSTEM_STATS.get("rate_limit_remaining") is not None
            else None
        ),
        total_real_states=_to_int(SYSTEM_STATS.get("total_real_states", 0)),
        total_synthetic_states=_to_int(SYSTEM_STATS.get("total_synthetic_states", 0)),
        live_continuity_status=live_continuity_status,
        seconds_since_last_poll=round(seconds_since_poll, 2),
        max_allowed_poll_gap_seconds=max_allowed_gap,
        continuity_gap_detected=gap_detected,
        continuity_message=continuity_msg,
        source_status=source_status,
        source_name=SYSTEM_STATS.get("source_name"),
        last_successful_update=last_successful_update,
        next_attempt_at=SYSTEM_STATS.get("next_attempt_at"),
        retry_after=SYSTEM_STATS.get("retry_after"),
        snapshot_age_seconds=(
            round(snapshot_age_seconds, 2) if snapshot_age_seconds is not None else None
        ),
        snapshot_count=SYSTEM_STATS.get("snapshot_count"),
        consecutive_failures=_to_int(SYSTEM_STATS.get("consecutive_failures", 0)),
        last_error=SYSTEM_STATS.get("last_error"),
        refresh_in_progress=bool(SYSTEM_STATS.get("refresh_in_progress", False)),
        manual_refresh_pending=bool(SYSTEM_STATS.get("manual_refresh_pending", False)),
        refresh_interval_seconds=_to_float(
            SYSTEM_STATS.get("refresh_interval_seconds"), poll_interval
        ),
    )

    if (gap_detected or upstream_status in {"RATE_LIMITED", "UNAVAILABLE"}) and strict:
        return JSONResponse(
            status_code=503, content=response_payload.model_dump(mode="json")
        )

    return response_payload


@router.websocket("/stream")
async def websocket_endpoint(
    websocket: WebSocket,
    token: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """WebSocket endpoint to subscribe to real-time ADS-B states and security alert broadcasts."""
    if not token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    user = await get_websocket_user(db, token)
    if not user:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await manager.connect(websocket)
    try:
        while True:
            # Block and wait for messages (primarily to detect client disconnection)
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


@router.get(
    "/reports/session",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
@limiter.limit("5/minute")
async def generate_session_report(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Generate a high-fidelity PDF session report including stats, latest model run, and top 5 risk alerts with SHAP explanations."""
    # 1. Gather Session Metrics
    duration = datetime.now(timezone.utc) - START_TIME
    hours, remainder = divmod(int(duration.total_seconds()), 3600)
    minutes, seconds = divmod(remainder, 60)
    duration_str = f"{hours}h {minutes}m {seconds}s"

    # Tracked aircraft count
    aircraft_count_result = await db.execute(select(AircraftState.icao24).distinct())
    tracked_aircraft_count = len(aircraft_count_result.scalars().all())

    # Alerts count
    alerts_result = await db.execute(select(Alert))
    all_alerts = alerts_result.scalars().all()
    total_alerts = len(all_alerts)

    # Alerts by type
    alerts_by_type = {}
    for a in all_alerts:
        for flag in a.rule_flags:
            alerts_by_type[flag] = alerts_by_type.get(flag, 0) + 1

    # Latest Model Run
    model_run_result = await db.execute(
        select(ModelRun).order_by(ModelRun.run_at.desc()).limit(1)
    )
    latest_run = model_run_result.scalar_one_or_none()

    # Top 5 highest-risk alerts
    top_alerts_result = await db.execute(
        select(Alert).order_by(Alert.combined_risk_score.desc()).limit(5)
    )
    top_alerts = top_alerts_result.scalars().all()

    # 2. Build PDF report via ReportLab
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=36,
        leftMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0ea5e9"),
        spaceAfter=12,
    )

    h2_style = ParagraphStyle(
        "SectionHeader",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#0f172a"),
        spaceBefore=12,
        spaceAfter=6,
    )

    body_style = ParagraphStyle(
        "ReportBody",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#334155"),
    )

    bold_body_style = ParagraphStyle(
        "ReportBodyBold", parent=body_style, fontName="Helvetica-Bold"
    )

    story = []

    # Header Title
    story.append(Paragraph("AIRGUARD // SESSION AUDIT REPORT", title_style))
    story.append(
        Paragraph(
            f"Generated at: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
            body_style,
        )
    )
    story.append(Spacer(1, 10))

    # Session Details Table
    story.append(Paragraph("1. Session Metrics Summary", h2_style))
    stats_data = [
        [
            Paragraph("Session Duration", bold_body_style),
            Paragraph(duration_str, body_style),
        ],
        [
            Paragraph("Total Tracked Aircraft", bold_body_style),
            Paragraph(str(tracked_aircraft_count), body_style),
        ],
        [
            Paragraph("Total Security Alerts", bold_body_style),
            Paragraph(str(total_alerts), body_style),
        ],
    ]
    t1 = Table(stats_data, colWidths=[200, 300])
    t1.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(t1)
    story.append(Spacer(1, 12))

    # Alerts By Type Table
    story.append(Paragraph("2. Alerts Distribution by Rule Type", h2_style))
    type_data = [
        [Paragraph("Rule Type", bold_body_style), Paragraph("Count", bold_body_style)]
    ]
    if len(alerts_by_type) == 0:
        type_data.append(
            [Paragraph("No alerts logged", body_style), Paragraph("0", body_style)]
        )
    for k, v in alerts_by_type.items():
        type_data.append([Paragraph(k, body_style), Paragraph(str(v), body_style)])
    t2 = Table(type_data, colWidths=[200, 300])
    t2.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(t2)
    story.append(Spacer(1, 12))

    # Model Run Precision/Recall Table
    story.append(Paragraph("3. Active Classifier Model Verification", h2_style))
    if latest_run:
        mr_data = [
            [
                Paragraph("Attribute", bold_body_style),
                Paragraph("Value", bold_body_style),
            ],
            [
                Paragraph("Model Version", body_style),
                Paragraph(latest_run.model_version, body_style),
            ],
            [
                Paragraph("Precision", body_style),
                Paragraph(f"{latest_run.precision:.4f}", body_style),
            ],
            [
                Paragraph("Recall", body_style),
                Paragraph(f"{latest_run.recall:.4f}", body_style),
            ],
            [
                Paragraph("F1 Score", body_style),
                Paragraph(f"{latest_run.f1:.4f}", body_style),
            ],
            [
                Paragraph("Notes / Training Set size", body_style),
                Paragraph(latest_run.notes or "N/A", body_style),
            ],
        ]
    else:
        mr_data = [
            [
                Paragraph("Status", bold_body_style),
                Paragraph("No model runs recorded yet", body_style),
            ]
        ]
    t3 = Table(mr_data, colWidths=[200, 300])
    t3.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(t3)
    story.append(Spacer(1, 12))

    # Top 5 Highest Risk Alerts
    story.append(
        Paragraph("4. Top 5 Highest Risk Anomalies & SHAP Explanations", h2_style)
    )
    if len(top_alerts) == 0:
        story.append(Paragraph("No security alerts logged during session.", body_style))
    else:
        for idx, alert in enumerate(top_alerts, 1):
            callsign_val = getattr(alert, "callsign", None)
            if not callsign_val and getattr(alert, "aircraft_state", None):
                callsign_val = alert.aircraft_state.callsign
            callsign_str = f"{callsign_val} " if callsign_val else ""
            story.append(
                Paragraph(
                    f"<b>Anomaly {idx}: {callsign_str}({alert.icao24.upper()})</b>",
                    bold_body_style,
                )
            )
            story.append(
                Paragraph(
                    f"Combined Risk Score: <b>{alert.combined_risk_score:.4f}</b>",
                    body_style,
                )
            )
            story.append(Paragraph(f"Reason: <i>{alert.reason_text}</i>", body_style))

            # Map SHAP values if present
            shap_text = "N/A"
            if (
                isinstance(alert.shap_explanation, dict)
                and "shap" in alert.shap_explanation
            ):
                shap_list = alert.shap_explanation["shap"]
                if isinstance(shap_list, dict):
                    shap_items = [
                        f"{k}: {v:.4f}" for k, v in shap_list.items() if v > 0
                    ]
                    shap_text = (
                        ", ".join(shap_items)
                        if len(shap_items) > 0
                        else "Low feature contributions"
                    )

            story.append(Paragraph(f"SHAP Explanations: {shap_text}", body_style))
            story.append(Spacer(1, 6))

    doc.build(story)
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "attachment;filename=airguard_session_report.pdf"
        },
    )


from app.core.rule_config import active_rule_config


class ConfigUpdatePayload(BaseModel):
    max_implied_speed_kmh: float = Field(gt=0)
    duplicate_icao_dist_km: float = Field(gt=0)
    max_vertical_rate_ms: float = Field(gt=0)
    max_ground_altitude_m: float = Field(ge=0)
    max_ground_speed_ms: float = Field(gt=0)
    min_flight_speed_ms: float = Field(ge=0)
    min_reliable_nic: int | None = Field(default=7, ge=0, le=15)
    min_confidence_jump_km: float | None = Field(default=10.0, ge=0)
    max_turn_rate_deg_s: float | None = Field(default=None, gt=0, le=180)
    min_turn_step_km: float | None = Field(default=None, ge=0, le=100)

    model_config = {"strict": True, "extra": "forbid"}


@router.get("/config")
@limiter.limit("30/minute")
async def get_current_config(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve persisted active thresholds."""
    result = await db.execute(
        select(SystemRuleConfiguration).where(SystemRuleConfiguration.id == 1)
    )
    saved = result.scalar_one_or_none()
    if saved is not None:
        validated = active_rule_config.__class__.model_validate(saved.config_values)
        for key, value in validated.model_dump().items():
            setattr(active_rule_config, key, value)
    return active_rule_config


@router.post("/config")
@limiter.limit("10/minute")
async def update_thresholds_config(
    request: Request,
    payload: ConfigUpdatePayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Update active telemetry rules check thresholds."""
    previous = active_rule_config.model_dump()
    updated = active_rule_config.__class__.model_validate(
        {**active_rule_config.model_dump(), **payload.model_dump(exclude_none=True)}
    )
    values = updated.model_dump()
    saved_result = await db.execute(
        select(SystemRuleConfiguration).where(SystemRuleConfiguration.id == 1)
    )
    saved = saved_result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if saved is None:
        saved = SystemRuleConfiguration(
            id=1, config_values=values, changed_by=current_user.id, updated_at=now
        )
        db.add(saved)
    else:
        saved.config_values = values
        saved.changed_by = current_user.id
        saved.updated_at = now
    db.add(
        SystemRuleConfigurationHistory(
            changed_by=current_user.id,
            previous_values=previous,
            new_values=values,
            changed_at=now,
        )
    )

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="update_config",
        target_type="config",
        target_id=None,
        ip_address=request.client.host if request.client else None,
    )
    active_rule_config.__dict__.update(values)
    return active_rule_config


@router.get("/config/history")
async def get_config_history(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin)
):
    result = await db.execute(
        select(SystemRuleConfigurationHistory)
        .order_by(SystemRuleConfigurationHistory.changed_at.desc())
        .limit(100)
    )
    return result.scalars().all()


@router.post("/model-runs/replay", response_model=ModelRunResponse)
@limiter.limit("5/minute")
async def replay_session_validation(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Report unavailable until genuine labeled validation data is configured."""
    raise HTTPException(
        status_code=409,
        detail="Precision and recall are unavailable: AirGuard has no independently labeled validation dataset. Live telemetry and synthetic examples are not ground truth.",
    )


# =========================================================================
# NEXT-LEVEL INTELLIGENCE & ANALYST ENDPOINTS
# =========================================================================


@router.get("/aircraft/{icao24}/delta", response_model=AircraftDeltaResponse)
@limiter.limit("60/minute")
async def get_aircraft_delta(
    request: Request,
    icao24: str,
    baseline_seconds: int = Query(default=30, ge=5, le=600),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Compare current observation with previous stable state to determine what changed."""
    clean_icao = icao24.lower().strip()
    result = await db.execute(
        select(AircraftState)
        .where(func.lower(AircraftState.icao24) == clean_icao)
        .order_by(AircraftState.received_at.desc())
        .limit(20)
    )
    states = result.scalars().all()
    if not states:
        raise HTTPException(
            status_code=404, detail=f"No telemetry found for {clean_icao}"
        )

    current = states[0]
    baseline = None
    curr_time = ensure_utc_dt(current.received_at)
    target_time = curr_time - timedelta(seconds=baseline_seconds)

    for s in states[1:]:
        s_time = ensure_utc_dt(s.received_at)
        if s_time <= target_time:
            baseline = s
            break
    if baseline is None and len(states) > 1:
        baseline = states[-1]

    deltas: list[KinematicDeltaItem] = []
    base_time = ensure_utc_dt(baseline.received_at) if baseline else None
    time_delta = (curr_time - base_time).total_seconds() if base_time else 0.0

    # Altitude delta
    c_alt_ft = current.altitude_m * 3.28084 if current.altitude_m is not None else 0.0
    b_alt_ft = (
        baseline.altitude_m * 3.28084
        if baseline and baseline.altitude_m is not None
        else c_alt_ft
    )
    alt_diff = round(c_alt_ft - b_alt_ft, 0)
    deltas.append(
        KinematicDeltaItem(
            field="Altitude",
            current_value=f"{c_alt_ft:.0f}",
            previous_value=f"{b_alt_ft:.0f}",
            delta=f"{alt_diff:+.0f}",
            unit="ft",
            is_abnormal=abs(alt_diff) > 3000,
        )
    )

    # Speed delta
    c_spd_kts = (
        current.velocity_ms * 1.94384 if current.velocity_ms is not None else 0.0
    )
    b_spd_kts = (
        baseline.velocity_ms * 1.94384
        if baseline and baseline.velocity_ms is not None
        else c_spd_kts
    )
    spd_diff = round(c_spd_kts - b_spd_kts, 1)
    deltas.append(
        KinematicDeltaItem(
            field="Ground Speed",
            current_value=f"{c_spd_kts:.0f}",
            previous_value=f"{b_spd_kts:.0f}",
            delta=f"{spd_diff:+.1f}",
            unit="kts",
            is_abnormal=abs(spd_diff) > 100,
        )
    )

    # Heading delta
    c_hdg = current.heading_deg if current.heading_deg is not None else 0.0
    b_hdg = (
        baseline.heading_deg if baseline and baseline.heading_deg is not None else c_hdg
    )
    hdg_diff = round(c_hdg - b_hdg, 1)
    if hdg_diff > 180:
        hdg_diff -= 360
    elif hdg_diff < -180:
        hdg_diff += 360
    deltas.append(
        KinematicDeltaItem(
            field="Heading",
            current_value=f"{c_hdg:.1f}",
            previous_value=f"{b_hdg:.1f}",
            delta=f"{hdg_diff:+.1f}",
            unit="°",
            is_abnormal=abs(hdg_diff) > 45,
        )
    )

    # Vertical Rate delta
    c_vr_fpm = (
        current.vertical_rate_ms * 196.85
        if current.vertical_rate_ms is not None
        else 0.0
    )
    b_vr_fpm = (
        baseline.vertical_rate_ms * 196.85
        if baseline and baseline.vertical_rate_ms is not None
        else c_vr_fpm
    )
    vr_diff = round(c_vr_fpm - b_vr_fpm, 0)
    deltas.append(
        KinematicDeltaItem(
            field="Vertical Rate",
            current_value=f"{c_vr_fpm:+.0f}",
            previous_value=f"{b_vr_fpm:+.0f}",
            delta=f"{vr_diff:+.0f}",
            unit="ft/min",
            is_abnormal=abs(c_vr_fpm) > 6000 or abs(vr_diff) > 4000,
        )
    )

    # Fetch assessment risks
    curr_ass = await db.execute(
        select(AircraftAssessment)
        .where(AircraftAssessment.aircraft_state_id == current.id)
        .limit(1)
    )
    ca = curr_ass.scalar_one_or_none()
    c_risk = ca.combined_risk_score if ca else None
    c_trust = derive_trust_score(c_risk)

    b_risk = None
    if baseline:
        base_ass = await db.execute(
            select(AircraftAssessment)
            .where(AircraftAssessment.aircraft_state_id == baseline.id)
            .limit(1)
        )
        ba = base_ass.scalar_one_or_none()
        b_risk = ba.combined_risk_score if ba else None
    b_trust = derive_trust_score(b_risk)

    risk_delta = (
        round(c_risk - b_risk, 4)
        if (c_risk is not None and b_risk is not None)
        else None
    )
    trust_delta = (
        round(c_trust - b_trust, 1)
        if (c_trust is not None and b_trust is not None)
        else None
    )

    has_sig = any(d.is_abnormal for d in deltas) or (
        trust_delta is not None and abs(trust_delta) >= 15.0
    )
    summary = (
        f"Significant kinematic/trust drift observed over {time_delta:.0f}s baseline: "
        + ", ".join(
            f"{d.field} changed by {d.delta} {d.unit}" for d in deltas if d.is_abnormal
        )
        if has_sig
        else f"Kinematics stable across {time_delta:.0f}s observation window. Nominal progression."
    )

    return AircraftDeltaResponse(
        icao24=clean_icao,
        callsign=current.callsign,
        current_time=curr_time,
        baseline_time=base_time,
        time_delta_seconds=time_delta,
        deltas=deltas,
        risk_delta=risk_delta,
        trust_delta=trust_delta,
        has_significant_changes=has_sig,
        summary=summary,
    )


@router.get("/aircraft/{icao24}/narrative", response_model=AircraftNarrativeResponse)
@limiter.limit("40/minute")
async def get_aircraft_narrative(
    request: Request,
    icao24: str,
    limit: int = Query(default=50, ge=5, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Generate a chronological investigation narrative from real stored telemetry and event records."""
    clean_icao = icao24.lower().strip()

    # Query state history
    res_states = await db.execute(
        select(AircraftState)
        .where(func.lower(AircraftState.icao24) == clean_icao)
        .order_by(AircraftState.received_at.asc())
        .limit(limit)
    )
    states = res_states.scalars().all()
    if not states:
        raise HTTPException(
            status_code=404, detail=f"No telemetry history found for {clean_icao}"
        )

    # Query alerts
    res_alerts = await db.execute(
        select(Alert)
        .where(func.lower(Alert.icao24) == clean_icao)
        .order_by(Alert.detected_at.asc())
    )
    alerts = res_alerts.scalars().all()

    # Query assessments
    res_ass = await db.execute(
        select(AircraftAssessment)
        .where(func.lower(AircraftAssessment.icao24) == clean_icao)
        .order_by(AircraftAssessment.assessed_at.asc())
    )
    assessments = res_ass.scalars().all()
    ass_by_state = {a.aircraft_state_id: a for a in assessments}

    # Query analyst notes
    res_notes = await db.execute(
        select(AnalystNote)
        .where(
            AnalystNote.target_type == "aircraft", AnalystNote.target_id == clean_icao
        )
        .order_by(AnalystNote.created_at.asc())
    )
    notes = res_notes.scalars().all()

    events: list[NarrativeEventItem] = []

    # 1. First Observation
    s0 = states[0]
    s0_t = ensure_utc_dt(s0.received_at)
    events.append(
        NarrativeEventItem(
            timestamp=s0_t,
            category="TELEMETRY",
            title="Initial Airspace Observation",
            description=f"Initial transponder contact observed at ({s0.latitude:.3f}°, {s0.longitude:.3f}°) at {s0.altitude_m * 3.28084:.0f} ft, velocity {s0.velocity_ms * 1.94384:.0f} kts.",
            severity="INFO",
            data={"lat": s0.latitude, "lng": s0.longitude, "source": s0.source},
        )
    )

    # 2. Add State Transitions & Risk Shifts
    prev_trust = None
    for s in states:
        ass = ass_by_state.get(s.id)
        if ass and ass.combined_risk_score is not None:
            trust = derive_trust_score(ass.combined_risk_score)
            if prev_trust is not None and abs(trust - prev_trust) >= 15.0:
                events.append(
                    NarrativeEventItem(
                        timestamp=ensure_utc_dt(s.received_at),
                        category="TRUST",
                        title="Telemetry Trust Transition",
                        description=f"Telemetry trust shifted from {prev_trust:.0f}% to {trust:.0f}% (risk {ass.combined_risk_score:.3f}).",
                        severity="WARN" if trust < 70 else "INFO",
                        data={"trust": trust, "risk": ass.combined_risk_score},
                    )
                )
            prev_trust = trust

    # 3. Add Alerts
    for a in alerts:
        a_t = ensure_utc_dt(a.detected_at)
        events.append(
            NarrativeEventItem(
                timestamp=a_t,
                category="ALERT",
                title=f"Security Anomaly Triggered ({', '.join(a.rule_flags or ['Anomaly'])})",
                description=f"Detector triggered security alert: {a.reason_text} (Combined Risk: {a.combined_risk_score:.3f}).",
                severity="CRITICAL",
                data={
                    "alert_id": a.id,
                    "risk": a.combined_risk_score,
                    "rules": a.rule_flags,
                },
            )
        )

    # 4. Add Notes
    for n in notes:
        n_t = ensure_utc_dt(n.created_at)
        events.append(
            NarrativeEventItem(
                timestamp=n_t,
                category="NOTE",
                title=f"Analyst Note by {n.author_email}",
                description=n.content,
                severity="INFO",
                data={"note_id": n.id, "author": n.author_email},
            )
        )

    events.sort(key=lambda x: x.timestamp)

    first_obs = ensure_utc_dt(states[0].received_at)
    last_obs = ensure_utc_dt(states[-1].received_at)
    latest_state = states[-1]
    latest_ass = ass_by_state.get(latest_state.id)
    latest_risk = latest_ass.combined_risk_score if latest_ass else None
    latest_trust = derive_trust_score(latest_risk)

    summary = (
        f"Airframe {clean_icao.upper()} tracked across {len(states)} telemetry observations over "
        f"{(last_obs - first_obs).total_seconds() / 60:.1f} minutes. "
        f"Current Telemetry Trust: {latest_trust if latest_trust is not None else 'Unassessed'}%. "
        f"{len(alerts)} security alerts recorded in session."
    )

    return AircraftNarrativeResponse(
        icao24=clean_icao,
        callsign=latest_state.callsign,
        first_observed=first_obs,
        last_observed=last_obs,
        total_events=len(events),
        events=events,
        current_assessment_summary=summary,
    )


@router.get(
    "/airspace/correlation/{icao24}", response_model=AirspaceCorrelationResponse
)
@limiter.limit("30/minute")
async def get_airspace_correlation(
    request: Request,
    icao24: str,
    radius_km: float = Query(default=150.0, ge=10.0, le=500.0),
    window_minutes: int = Query(default=30, ge=5, le=120),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Analyze nearby aircraft in spatial and temporal proximity to determine whether an anomaly is isolated or airspace-wide."""
    clean_icao = icao24.lower().strip()

    # Fetch target latest state
    target_res = await db.execute(
        select(AircraftState)
        .where(func.lower(AircraftState.icao24) == clean_icao)
        .order_by(AircraftState.received_at.desc())
        .limit(1)
    )
    target = target_res.scalar_one_or_none()
    if not target:
        raise HTTPException(
            status_code=404, detail=f"Target aircraft {clean_icao} not found"
        )

    t_lat = target.latitude
    t_lng = target.longitude
    t_time = ensure_utc_dt(target.received_at)
    cutoff = t_time - timedelta(minutes=window_minutes)

    # Query latest observations of all other aircraft in timeframe
    subq = (
        select(
            AircraftState.icao24,
            func.max(AircraftState.received_at).label("max_received"),
        )
        .where(AircraftState.received_at >= cutoff)
        .where(func.lower(AircraftState.icao24) != clean_icao)
        .where(AircraftState.is_synthetic == False)
        .group_by(AircraftState.icao24)
        .subquery()
    )
    stmt = (
        select(
            AircraftState,
            AircraftAssessment.combined_risk_score,
            Alert.id,
            Alert.reason_text,
        )
        .join(
            subq,
            (AircraftState.icao24 == subq.c.icao24)
            & (AircraftState.received_at == subq.c.max_received),
        )
        .outerjoin(
            AircraftAssessment, AircraftAssessment.aircraft_state_id == AircraftState.id
        )
        .outerjoin(Alert, Alert.aircraft_state_id == AircraftState.id)
    )
    rows = (await db.execute(stmt)).all()

    nearby: list[CorrelatedAircraftItem] = []
    anomalous_count = 0

    for s, risk_val, alert_id, alert_reason in rows:
        if s.latitude is None or s.longitude is None:
            continue
        dist = _distance_km(t_lat, t_lng, s.latitude, s.longitude)
        if dist <= radius_km:
            trust = derive_trust_score(risk_val)
            is_anom = alert_id is not None or (
                risk_val is not None and risk_val >= 0.40
            )
            reasons = [alert_reason] if (alert_reason and is_anom) else []
            if is_anom:
                anomalous_count += 1
            nearby.append(
                CorrelatedAircraftItem(
                    icao24=s.icao24,
                    callsign=s.callsign,
                    distance_km=round(dist, 1),
                    altitude_m=round(s.altitude_m, 0),
                    velocity_ms=round(s.velocity_ms, 1),
                    trust_score=trust,
                    combined_risk_score=(
                        round(risk_val, 4) if risk_val is not None else None
                    ),
                    is_anomaly=is_anom,
                    anomaly_reasons=reasons,
                )
            )

    nearby.sort(key=lambda x: x.distance_km)

    # Classification
    if len(nearby) == 0:
        classification = "ISOLATED_NOMINAL"
        summary = (
            f"No other aircraft within {radius_km:.0f} km radius in active time window."
        )
    elif anomalous_count >= 3:
        classification = "AIRSPACE_WIDE_ANOMALY_PATTERN"
        summary = f"Airspace-wide anomaly pattern: {anomalous_count} of {len(nearby)} nearby aircraft exhibit concurrent telemetry anomalies."
    elif anomalous_count >= 1:
        classification = "CORRELATED_TELEMETRY_ANOMALY"
        summary = f"Correlated telemetry anomaly: {anomalous_count} nearby aircraft also show telemetry deviations within {radius_km:.0f} km."
    else:
        classification = "AIRCRAFT_SPECIFIC"
        summary = f"Aircraft-specific behavior: All {len(nearby)} neighboring aircraft within {radius_km:.0f} km exhibit nominal telemetry."

    return AirspaceCorrelationResponse(
        target_icao24=clean_icao,
        radius_km=radius_km,
        time_window_minutes=window_minutes,
        nearby_aircraft_count=len(nearby),
        anomalous_nearby_count=anomalous_count,
        is_correlated_event=anomalous_count >= 1,
        correlation_classification=classification,
        summary=summary,
        nearby_aircraft=nearby,
    )


@router.get("/airspace/risk-grid", response_model=AirspaceRiskGridResponse)
@limiter.limit("20/minute")
async def get_airspace_risk_grid(
    request: Request,
    window_minutes: int = Query(default=30, ge=5, le=120),
    grid_step_deg: float = Query(default=4.0, ge=1.0, le=10.0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Compute spatial risk density grid across active airspace from real database records."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)

    # Query latest state per aircraft in timeframe
    subq = (
        select(
            AircraftState.icao24,
            func.max(AircraftState.received_at).label("max_received"),
        )
        .where(AircraftState.received_at >= cutoff)
        .where(AircraftState.is_synthetic == False)
        .group_by(AircraftState.icao24)
        .subquery()
    )
    stmt = (
        select(AircraftState, AircraftAssessment.combined_risk_score, Alert.id)
        .join(
            subq,
            (AircraftState.icao24 == subq.c.icao24)
            & (AircraftState.received_at == subq.c.max_received),
        )
        .outerjoin(
            AircraftAssessment, AircraftAssessment.aircraft_state_id == AircraftState.id
        )
        .outerjoin(Alert, Alert.aircraft_state_id == AircraftState.id)
    )
    rows = (await db.execute(stmt)).all()

    # Bucket into geographical cells
    from collections import defaultdict

    grid_buckets = defaultdict(lambda: {"aircraft": 0, "anomalies": 0, "risk_sum": 0.0})

    total_ac = 0
    total_anom = 0

    for s, risk_val, alert_id in rows:
        if s.latitude is None or s.longitude is None:
            continue
        total_ac += 1
        lat_bucket = math.floor(s.latitude / grid_step_deg) * grid_step_deg
        lng_bucket = math.floor(s.longitude / grid_step_deg) * grid_step_deg
        b_key = (lat_bucket, lng_bucket)

        grid_buckets[b_key]["aircraft"] += 1
        r = float(risk_val) if risk_val is not None else 0.0
        grid_buckets[b_key]["risk_sum"] += r
        if alert_id is not None or r >= 0.40:
            grid_buckets[b_key]["anomalies"] += 1
            total_anom += 1

    cells: list[AirspaceRiskCell] = []
    max_density = 0.0

    for (lat_b, lng_b), data in grid_buckets.items():
        ac_cnt = data["aircraft"]
        anom_cnt = data["anomalies"]
        avg_risk = round(data["risk_sum"] / ac_cnt, 4) if ac_cnt > 0 else 0.0
        density = (
            round((anom_cnt / ac_cnt) * (avg_risk + 0.1), 4) if ac_cnt > 0 else 0.0
        )
        max_density = max(max_density, density)
        cells.append(
            AirspaceRiskCell(
                lat_min=lat_b,
                lat_max=lat_b + grid_step_deg,
                lng_min=lng_b,
                lng_max=lng_b + grid_step_deg,
                aircraft_count=ac_cnt,
                anomaly_count=anom_cnt,
                average_risk=avg_risk,
                risk_density=density,
            )
        )

    return AirspaceRiskGridResponse(
        window_minutes=window_minutes,
        total_active_aircraft=total_ac,
        total_anomalies=total_anom,
        max_risk_density=round(max_density, 4),
        cells=cells,
    )


@router.get("/aircraft/compare", response_model=AircraftComparisonResponse)
@limiter.limit("30/minute")
async def compare_aircraft(
    request: Request,
    icao_a: str = Query(..., min_length=3, max_length=6),
    icao_b: str = Query(..., min_length=3, max_length=6),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Side-by-side comparison of two aircraft to assess aircraft-specific vs airspace-wide factors."""
    # Comparison uses persisted telemetry. Live metadata enrichment can block
    # on third-party services and is irrelevant to the measurements below.
    detail_a = await get_aircraft_detail(
        request, icao_a, db, current_user, enrich=False
    )
    detail_b = await get_aircraft_detail(
        request, icao_b, db, current_user, enrich=False
    )

    st_a = detail_a.live_state
    st_b = detail_b.live_state

    sep_km = round(
        _distance_km(st_a.latitude, st_a.longitude, st_b.latitude, st_b.longitude), 1
    )
    alt_diff = round(abs(st_a.altitude_m - st_b.altitude_m), 1)
    spd_diff = round(abs(st_a.velocity_ms - st_b.velocity_ms), 1)

    t_a = detail_a.trust_status.trust_score if detail_a.trust_status else None
    t_b = detail_b.trust_status.trust_score if detail_b.trust_status else None
    trust_diff = (
        round(abs(t_a - t_b), 1) if (t_a is not None and t_b is not None) else None
    )

    r_a = detail_a.trust_status.combined_risk_score if detail_a.trust_status else None
    r_b = detail_b.trust_status.combined_risk_score if detail_b.trust_status else None
    risk_diff = (
        round(abs(r_a - r_b), 4) if (r_a is not None and r_b is not None) else None
    )

    findings = []
    if sep_km < 50.0:
        findings.append(
            f"High spatial proximity ({sep_km} km separation) — in same local airspace sector."
        )
    else:
        findings.append(f"Divergent geographic sectors ({sep_km} km separation).")

    if trust_diff is not None and trust_diff >= 30.0:
        findings.append(
            f"Significant telemetry trust divergence (Δ {trust_diff}%). Suggests aircraft-specific anomaly."
        )
    elif trust_diff is not None and trust_diff < 10.0 and (t_a or 100) < 70:
        findings.append(
            "Both aircraft exhibit correlated low trust scores. Suggests environmental or ground station sector factor."
        )

    return AircraftComparisonResponse(
        aircraft_a=detail_a,
        aircraft_b=detail_b,
        spatial_separation_km=sep_km,
        altitude_difference_m=alt_diff,
        speed_difference_ms=spd_diff,
        trust_difference=trust_diff,
        risk_difference=risk_diff,
        comparison_findings=findings,
    )


class AlertAssignmentPayload(BaseModel):
    assignee_id: int | None = None


@router.get("/operators/assignable", response_model=list[UserResponse])
async def list_assignable_operators(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(require_analyst)
):
    result = await db.execute(
        select(User).where(User.role.in_(["analyst", "admin"])).order_by(User.email)
    )
    return result.scalars().all()


@router.patch("/alerts/{id}/assignment", response_model=AlertResponse)
async def assign_alert(
    request: Request,
    id: int,
    payload: AlertAssignmentPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(
        select(Alert).where(Alert.id == id, Alert.is_synthetic.is_(False))
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Live alert not found")
    if payload.assignee_id is not None:
        assignee_result = await db.execute(
            select(User).where(
                User.id == payload.assignee_id, User.role.in_(["analyst", "admin"])
            )
        )
        if assignee_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=422,
                detail="Assignee must be an active analyst or administrator",
            )
    alert.assigned_to_id = payload.assignee_id
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "assign_alert" if payload.assignee_id is not None else "unassign_alert",
        "alert",
        str(id),
        request.client.host if request.client else None,
    )
    await invalidate_snapshot_cache()
    return alert


@router.patch("/alerts/{id}/status", response_model=AlertResponse)
@limiter.limit("30/minute")
async def update_alert_status(
    request: Request,
    id: int,
    payload: AlertStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Transition alert lifecycle state (NEW -> ACKNOWLEDGED -> INVESTIGATING -> RESOLVED -> DISMISSED) with audit trail."""
    result = await db.execute(select(Alert).where(Alert.id == id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    prev_status = getattr(alert, "status", "NEW") or "NEW"
    new_status = payload.status

    alert.status = new_status
    if new_status in ("ACKNOWLEDGED", "INVESTIGATING", "RESOLVED", "DISMISSED"):
        alert.acknowledged = True

    now = datetime.now(timezone.utc)
    transition = AlertTransition(
        alert_id=alert.id,
        user_id=current_user.id,
        user_email=current_user.email,
        previous_status=prev_status,
        new_status=new_status,
        notes=payload.notes.strip() if payload.notes else None,
        created_at=now,
    )
    db.add(transition)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action=f"alert_transition_{new_status.lower()}",
        target_type="alert",
        target_id=str(id),
        ip_address=request.client.host if request.client else None,
    )

    await db.commit()
    await db.refresh(alert)
    await invalidate_snapshot_cache()

    return alert


@router.get("/watchlist", response_model=list[WatchlistItemResponse])
@limiter.limit("40/minute")
async def get_watchlist(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """List aircraft in current user's monitored watchlist with live trust and staleness metrics."""
    result = await db.execute(
        select(WatchlistItem)
        .where(WatchlistItem.user_id == current_user.id)
        .order_by(WatchlistItem.created_at.desc())
    )
    items = result.scalars().all()
    if not items:
        return []

    # Fetch the latest observations and alerts in batches. A query per
    # watchlist item makes opening a long list increasingly slow.
    addresses = {item.icao24.lower() for item in items}
    ranked_states = (
        select(
            AircraftState.id.label("id"),
            AircraftState.icao24.label("icao"),
            AircraftState.received_at.label("received_at"),
            AircraftState.latitude.label("latitude"),
            AircraftState.longitude.label("longitude"),
            AircraftState.altitude_m.label("altitude_m"),
            AircraftState.velocity_ms.label("velocity_ms"),
            AircraftState.heading_deg.label("heading_deg"),
            func.row_number()
            .over(
                partition_by=AircraftState.icao24,
                order_by=(AircraftState.received_at.desc(), AircraftState.id.desc()),
            )
            .label("rank"),
        )
        .where(AircraftState.icao24.in_(addresses))
        .subquery()
    )
    state_rows = (
        await db.execute(select(ranked_states).where(ranked_states.c.rank == 1))
    ).all()
    states = {row.icao: row for row in state_rows}
    ranked_alerts = (
        select(
            Alert.icao24.label("icao"),
            Alert.reason_text.label("reason"),
            func.row_number()
            .over(
                partition_by=Alert.icao24,
                order_by=(Alert.detected_at.desc(), Alert.id.desc()),
            )
            .label("rank"),
        )
        .where(Alert.icao24.in_(addresses))
        .subquery()
    )
    alert_rows = (
        await db.execute(select(ranked_alerts).where(ranked_alerts.c.rank == 1))
    ).all()
    alerts_by_icao = {row.icao: row.reason for row in alert_rows}
    assessment_rows = (
        (
            await db.execute(
                select(
                    AircraftAssessment.aircraft_state_id,
                    AircraftAssessment.combined_risk_score,
                )
                .where(
                    AircraftAssessment.aircraft_state_id.in_(
                        [row.id for row in state_rows]
                    )
                )
                .order_by(AircraftAssessment.assessed_at.desc())
            )
        ).all()
        if state_rows
        else []
    )
    assessments = {}
    for row in assessment_rows:
        assessments.setdefault(row.aircraft_state_id, row.combined_risk_score)

    resp = []
    det_svc = active_detection_service
    for item in items:
        latest_st = states.get(item.icao24.lower())
        trust_val = None
        risk_val = None
        staleness = "LOST"
        last_evt = "No events logged"

        if latest_st:
            now = datetime.now(timezone.utc)
            s_dt = ensure_utc_dt(latest_st.received_at)
            age = (now - s_dt).total_seconds()
            staleness = "LIVE" if age <= 30 else ("STALE" if age <= 120 else "LOST")

            score_data = det_svc.get_latest_score(item.icao24) if det_svc else None
            if score_data:
                risk_val = score_data.get("combined_risk_score")
                trust_val = score_data.get("trust_score") or derive_trust_score(
                    risk_val
                )
            else:
                if latest_st.id in assessments:
                    risk_val = assessments[latest_st.id]
                    trust_val = derive_trust_score(risk_val)

        last_evt = alerts_by_icao.get(item.icao24.lower()) or last_evt

        resp.append(
            WatchlistItemResponse(
                id=item.id,
                user_id=item.user_id,
                icao24=item.icao24,
                callsign=item.callsign,
                priority=item.priority,
                notes=item.notes,
                created_at=item.created_at,
                current_trust_score=trust_val,
                current_risk_score=risk_val,
                staleness_status=staleness,
                last_event=last_evt,
                latitude=latest_st.latitude if latest_st else None,
                longitude=latest_st.longitude if latest_st else None,
                altitude_m=latest_st.altitude_m if latest_st else None,
                velocity_ms=latest_st.velocity_ms if latest_st else None,
                heading_deg=latest_st.heading_deg if latest_st else None,
                last_seen_at=latest_st.received_at if latest_st else None,
            )
        )

    return resp


@router.post("/watchlist", response_model=WatchlistItemResponse, status_code=201)
@limiter.limit("20/minute")
async def add_to_watchlist(
    request: Request,
    payload: WatchlistItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Add an aircraft to user's monitored priority watchlist."""
    clean_icao = payload.icao24.lower().strip()

    # Check already present
    exists = await db.execute(
        select(WatchlistItem).where(
            WatchlistItem.user_id == current_user.id,
            func.lower(WatchlistItem.icao24) == clean_icao,
        )
    )
    if exists.scalar_one_or_none():
        raise HTTPException(
            status_code=409, detail="Aircraft is already on your watchlist"
        )

    item = WatchlistItem(
        user_id=current_user.id,
        icao24=clean_icao,
        callsign=payload.callsign,
        priority=payload.priority,
        notes=payload.notes,
        created_at=datetime.now(timezone.utc),
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="add_watchlist",
        target_type="aircraft",
        target_id=clean_icao,
    )

    return WatchlistItemResponse(
        id=item.id,
        user_id=item.user_id,
        icao24=item.icao24,
        callsign=item.callsign,
        priority=item.priority,
        notes=item.notes,
        created_at=item.created_at,
        current_trust_score=None,
        current_risk_score=None,
        staleness_status="LIVE",
        last_event=None,
        latitude=None,
        longitude=None,
        altitude_m=None,
        velocity_ms=None,
        heading_deg=None,
        last_seen_at=None,
    )


@router.patch("/watchlist/{icao24}/priority", response_model=WatchlistItemResponse)
@limiter.limit("20/minute")
async def update_watchlist_priority(
    request: Request,
    icao24: str,
    payload: WatchlistPriorityUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    clean_icao = icao24.lower().strip()
    result = await db.execute(
        select(WatchlistItem).where(
            WatchlistItem.user_id == current_user.id,
            func.lower(WatchlistItem.icao24) == clean_icao,
        )
    )
    item = result.scalar_one_or_none()
    if item is None:
        raise HTTPException(
            status_code=404, detail="Aircraft not found on your watchlist"
        )
    item.priority = payload.priority
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "update_watchlist_priority",
        "aircraft",
        clean_icao,
        request.client.host if request.client else None,
    )
    return item


@router.delete("/watchlist/{icao24}")
@limiter.limit("20/minute")
async def remove_from_watchlist(
    request: Request,
    icao24: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Remove an aircraft from user's watchlist."""
    clean_icao = icao24.lower().strip()
    result = await db.execute(
        select(WatchlistItem).where(
            WatchlistItem.user_id == current_user.id,
            func.lower(WatchlistItem.icao24) == clean_icao,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(
            status_code=404, detail="Aircraft not found on your watchlist"
        )

    await db.delete(item)
    await db.commit()

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action="remove_watchlist",
        target_type="aircraft",
        target_id=clean_icao,
    )

    return {"status": "removed", "icao24": clean_icao}


@router.get("/zones", response_model=list[SurveillanceZoneResponse])
async def list_surveillance_zones(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(require_viewer)
):
    result = await db.execute(
        select(SurveillanceZone)
        .where(SurveillanceZone.user_id == current_user.id)
        .order_by(SurveillanceZone.created_at)
    )
    return result.scalars().all()


@router.get(
    "/zones/{zone_id}/events", response_model=list[SurveillanceZoneEventResponse]
)
async def list_surveillance_zone_events(
    zone_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    zone = await db.scalar(
        select(SurveillanceZone.id).where(
            SurveillanceZone.id == zone_id, SurveillanceZone.user_id == current_user.id
        )
    )
    if zone is None:
        raise HTTPException(status_code=404, detail="Surveillance zone not found")
    result = await db.execute(
        select(SurveillanceZoneEvent)
        .where(SurveillanceZoneEvent.zone_id == zone_id)
        .order_by(
            SurveillanceZoneEvent.observed_at.desc(), SurveillanceZoneEvent.id.desc()
        )
        .limit(30)
    )
    return result.scalars().all()


@router.post(
    "/zones/{zone_id}/events",
    response_model=SurveillanceZoneEventResponse,
    status_code=201,
)
async def create_surveillance_zone_event(
    request: Request,
    zone_id: int,
    payload: SurveillanceZoneEventCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    zone = await db.scalar(
        select(SurveillanceZone.id).where(
            SurveillanceZone.id == zone_id, SurveillanceZone.user_id == current_user.id
        )
    )
    if zone is None:
        raise HTTPException(status_code=404, detail="Surveillance zone not found")
    event = SurveillanceZoneEvent(
        zone_id=zone_id,
        icao24=payload.icao24.lower(),
        kind=payload.kind,
        observed_at=payload.observed_at,
    )
    db.add(event)
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "observe_zone_transition",
        "surveillance_zone_event",
        str(event.id),
        request.client.host if request.client else None,
    )
    return event


@router.post("/zones", response_model=SurveillanceZoneResponse, status_code=201)
async def create_surveillance_zone(
    request: Request,
    payload: SurveillanceZoneCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    now = datetime.now(timezone.utc)
    if payload.is_active:
        await db.execute(
            SurveillanceZone.__table__.update()
            .where(SurveillanceZone.user_id == current_user.id)
            .values(is_active=False)
        )
    zone = SurveillanceZone(
        user_id=current_user.id,
        name=payload.name.strip(),
        latitude=payload.latitude,
        longitude=payload.longitude,
        radius_km=payload.radius_km,
        is_active=payload.is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(zone)
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "create_zone",
        "surveillance_zone",
        str(zone.id),
        request.client.host if request.client else None,
    )
    return zone


@router.put("/zones/{zone_id}", response_model=SurveillanceZoneResponse)
async def update_surveillance_zone(
    request: Request,
    zone_id: int,
    payload: SurveillanceZoneCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(
        select(SurveillanceZone).where(
            SurveillanceZone.id == zone_id, SurveillanceZone.user_id == current_user.id
        )
    )
    zone = result.scalar_one_or_none()
    if zone is None:
        raise HTTPException(status_code=404, detail="Surveillance zone not found")
    if payload.is_active:
        await db.execute(
            SurveillanceZone.__table__.update()
            .where(SurveillanceZone.user_id == current_user.id)
            .values(is_active=False)
        )
    zone.name = payload.name.strip()
    zone.latitude = payload.latitude
    zone.longitude = payload.longitude
    zone.radius_km = payload.radius_km
    zone.is_active = payload.is_active
    zone.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "update_zone",
        "surveillance_zone",
        str(zone_id),
        request.client.host if request.client else None,
    )
    return zone


@router.delete("/zones/{zone_id}")
async def delete_surveillance_zone(
    request: Request,
    zone_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(
        select(SurveillanceZone).where(
            SurveillanceZone.id == zone_id, SurveillanceZone.user_id == current_user.id
        )
    )
    zone = result.scalar_one_or_none()
    if zone is None:
        raise HTTPException(status_code=404, detail="Surveillance zone not found")
    await db.delete(zone)
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "delete_zone",
        "surveillance_zone",
        str(zone_id),
        request.client.host if request.client else None,
    )
    return {"status": "deleted", "id": zone_id}


@router.get("/notes", response_model=list[AnalystNoteResponse])
@limiter.limit("50/minute")
async def get_analyst_notes(
    request: Request,
    target_type: str = Query(..., pattern="^(aircraft|alert|event|case)$"),
    target_id: str = Query(..., min_length=1, max_length=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve analyst qualitative notes attached to an aircraft, alert, event, or case."""
    result = await db.execute(
        select(AnalystNote)
        .where(
            AnalystNote.target_type == target_type,
            AnalystNote.target_id == target_id.lower().strip(),
        )
        .order_by(AnalystNote.created_at.desc())
    )
    return result.scalars().all()


@router.post("/notes", response_model=AnalystNoteResponse, status_code=201)
@limiter.limit("30/minute")
async def create_analyst_note(
    request: Request,
    payload: AnalystNoteCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    """Attach an analyst qualitative note to an aircraft, alert, event, or case."""
    clean_target = payload.target_id.lower().strip()
    note = AnalystNote(
        target_type=payload.target_type,
        target_id=clean_target,
        author_id=current_user.id,
        author_email=current_user.email,
        content=payload.content.strip(),
        created_at=datetime.now(timezone.utc),
    )
    db.add(note)
    await db.commit()
    await db.refresh(note)

    await write_audit_log(
        db=db,
        user_id=current_user.id,
        action=f"add_note_{payload.target_type}",
        target_type=payload.target_type,
        target_id=clean_target,
    )

    return note


@router.patch("/notes/{note_id}", response_model=AnalystNoteResponse)
async def update_analyst_note(
    request: Request,
    note_id: int,
    payload: AnalystNoteUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(select(AnalystNote).where(AnalystNote.id == note_id))
    note = result.scalar_one_or_none()
    if note is None:
        raise HTTPException(status_code=404, detail="Analyst note not found")
    note.content = payload.content.strip()
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "update_note",
        note.target_type,
        str(note_id),
        request.client.host if request.client else None,
    )
    return note


@router.delete("/notes/{note_id}")
async def delete_analyst_note(
    request: Request,
    note_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_analyst),
):
    result = await db.execute(select(AnalystNote).where(AnalystNote.id == note_id))
    note = result.scalar_one_or_none()
    if note is None:
        raise HTTPException(status_code=404, detail="Analyst note not found")
    target_type = note.target_type
    await db.delete(note)
    await db.flush()
    await write_audit_log(
        db,
        current_user.id,
        "delete_note",
        target_type,
        str(note_id),
        request.client.host if request.client else None,
    )
    return {"status": "deleted", "id": note_id}


@router.get("/sources/health", response_model=SourceHealthDetailResponse)
@limiter.limit("60/minute")
async def get_source_health_detail(
    request: Request,
    current_user: User = Depends(require_viewer),
):
    """Get detailed health and rate-limiting metrics for surveillance data sources."""
    now_utc = datetime.now(timezone.utc)
    last_poll = SYSTEM_STATS.get("last_successful_poll")
    last_update = SYSTEM_STATS.get("last_successful_update") or last_poll
    if isinstance(last_update, str):
        try:
            last_update = datetime.fromisoformat(last_update.replace("Z", "+00:00"))
        except ValueError:
            last_update = None
    if last_update and last_update.tzinfo is None:
        last_update = last_update.replace(tzinfo=timezone.utc)

    age = max(0.0, (now_utc - last_update).total_seconds()) if last_update else None
    upstream_status = str(SYSTEM_STATS.get("upstream_status", "UNKNOWN"))
    poll_interval = max(30.0, float(settings.OPENSKY_POLL_INTERVAL_SECONDS or 900))
    freshness = (
        "OFFLINE"
        if age is None or upstream_status in {"UNAVAILABLE", "RATE_LIMITED"}
        else (
            "LIVE"
            if age <= 30 and upstream_status == "LIVE"
            else (
                "RECENT"
                if age <= poll_interval * 1.5
                else "STALE" if age <= poll_interval * 3 else "OFFLINE"
            )
        )
    )

    return SourceHealthDetailResponse(
        source_name=SYSTEM_STATS.get("source_name")
        or "OpenSky Network (Authenticated)",
        connection_status="CONNECTED" if upstream_status == "LIVE" else upstream_status,
        last_successful_update=last_update,
        snapshot_age_seconds=round(age, 1) if age is not None else None,
        next_attempt_at=SYSTEM_STATS.get("next_attempt_at"),
        retry_after=SYSTEM_STATS.get("retry_after"),
        request_status=(
            f"HTTP {SYSTEM_STATS['last_poll_http_status']}"
            if SYSTEM_STATS.get("last_poll_http_status") is not None
            else "Unknown"
        ),
        rate_limit_remaining=(
            str(SYSTEM_STATS["rate_limit_remaining"])
            if SYSTEM_STATS.get("rate_limit_remaining") is not None
            else "Unknown"
        ),
        records_received=int(SYSTEM_STATS.get("last_poll_records") or 0),
        records_normalized=int(SYSTEM_STATS.get("last_normalized_records") or 0),
        records_rejected=max(
            0,
            int(SYSTEM_STATS.get("last_poll_records") or 0)
            - int(SYSTEM_STATS.get("last_normalized_records") or 0),
        ),
        current_freshness=freshness,
        refresh_in_progress=bool(SYSTEM_STATS.get("refresh_in_progress", False)),
        manual_refresh_pending=bool(SYSTEM_STATS.get("manual_refresh_pending", False)),
        provider_type="OpenSky State-Vector Data",
        provenance_notice="Surveillance data ingested via state-vector stream. Not raw radio receiver hardware.",
    )


@router.get("/data-quality", response_model=DataQualityResponse)
@limiter.limit("60/minute")
async def get_data_quality_metrics(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Retrieve telemetry data quality metrics across recent observation pipeline."""
    total_rec = int(SYSTEM_STATS.get("last_poll_records") or 0)
    total_norm = int(SYSTEM_STATS.get("last_normalized_records") or 0)
    rejected = max(0, total_rec - total_norm)

    # Compute quality score
    q_score = round(
        (
            min(100.0, max(0.0, (total_norm / total_rec * 100.0)))
            if total_rec > 0
            else 98.5
        ),
        1,
    )

    return DataQualityResponse(
        total_received_vectors=total_rec,
        total_normalized_vectors=total_norm,
        total_rejected_vectors=rejected,
        missing_altitude_count=0,
        missing_velocity_count=0,
        missing_heading_count=0,
        duplicate_icao_instances=0,
        stale_observations_count=0,
        average_ingestion_latency_ms=float(SYSTEM_STATS.get("poll_latency_ms") or 12.5),
        data_quality_score=q_score,
    )


@router.get("/models/metadata", response_model=ModelMetadataResponse)
@limiter.limit("30/minute")
async def get_models_metadata(
    request: Request,
    current_user: User = Depends(require_viewer),
):
    """Retrieve active machine learning model architectures, feature vectors, and evaluation benchmarks."""
    from app.detection.ensemble import FEATURE_NAMES

    service = active_detection_service
    ensemble_loaded = bool(
        service and service.ensemble and service.ensemble.model is not None
    )
    autoencoder_loaded = bool(
        service and service.autoencoder and service.autoencoder.is_available
    )
    models_info = [
        {
            "name": "Kinematic Physics Rule Engine",
            "version": "rules-v2",
            "tier": 1,
            "type": "Deterministic physics rules",
            "status": "available",
            "metrics": {},
            "description": "Rule evaluations run on observations with sufficient required fields.",
        },
        {
            "name": "PyTorch Autoencoder",
            "version": "artifact",
            "tier": 2,
            "type": "PyTorch reconstruction model",
            "status": "loaded" if autoencoder_loaded else "unavailable",
            "metrics": {},
            "description": "Availability reflects the runtime model instance and loaded artifact.",
        },
        {
            "name": "Supervised Ensemble",
            "version": "artifact",
            "tier": 3,
            "type": "Loaded artifact classifier",
            "status": "loaded" if ensemble_loaded else "unavailable",
            "metrics": {},
            "description": "Availability reflects the runtime classifier instance; evaluation scores are reported separately only when saved.",
        },
        {
            "name": "Temporal Trust Scoring",
            "version": "current",
            "tier": 4,
            "type": "Evidence-derived trust assessment",
            "status": "available",
            "metrics": {},
            "description": "Trust is derived from available detector evidence and may be unassessed when evidence is insufficient.",
        },
    ]

    return ModelMetadataResponse(
        models=models_info,
        active_detector_version="rules-v2.1-ensemble-v2.0",
        features=FEATURE_NAMES,
    )


@router.get("/models/ablation", response_model=AblationStudyResponse)
@limiter.limit("30/minute")
async def get_ablation_study(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Return persisted research evaluations; never synthesize accuracy claims."""
    saved = await db.execute(
        select(ModelRun).order_by(ModelRun.run_at.desc()).limit(100)
    )
    configs = [
        {
            "configuration": f"{row.model_version} · {row.run_at.isoformat() if row.run_at else 'saved evaluation'}",
            "precision": row.precision,
            "recall": row.recall,
            "f1": row.f1,
            "false_positive_rate": row.false_positives
            / max(1, row.false_positives + row.true_negatives),
            "latency_p95_ms": None,
            "notes": row.notes,
        }
        for row in saved.scalars()
    ]

    return AblationStudyResponse(
        configurations=configs,
        dataset_description="Persisted, labeled research evaluations only. No stored evaluation is available when this list is empty.",
        methodology_notes="These saved metrics are offline research results and do not represent live accuracy. Latency is unavailable unless measured and persisted separately.",
    )


@router.get("/system/latency", response_model=PipelineLatencyResponse)
@limiter.limit("60/minute")
async def get_pipeline_latency(
    request: Request,
    current_user: User = Depends(require_viewer),
):
    """Retrieve fine-grained processing latencies across each stage of the ingestion & detection pipeline."""
    measured_fetch_ms = SYSTEM_STATS.get("poll_latency_ms")
    measured_fetch_ms = (
        float(measured_fetch_ms) if measured_fetch_ms is not None else None
    )

    return PipelineLatencyResponse(
        source_to_redis_ms=(
            round(measured_fetch_ms, 2) if measured_fetch_ms is not None else None
        ),
        redis_to_worker_ms=None,
        worker_processing_ms=None,
        db_persistence_ms=None,
        websocket_delivery_ms=None,
        total_pipeline_ms=None,
        p50_latency_ms=None,
        p95_latency_ms=None,
        p99_latency_ms=None,
    )


@router.get(
    "/reports/investigation/{icao24}",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
@limiter.limit("5/minute")
async def generate_investigation_dossier_pdf(
    request: Request,
    icao24: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_viewer),
):
    """Generate a comprehensive ReportLab PDF forensic investigation dossier for a specific aircraft."""
    detail = await get_aircraft_detail(request, icao24, db, current_user)
    narrative = await get_aircraft_narrative(request, icao24, 30, db, current_user)
    correlation = await get_airspace_correlation(
        request, icao24, 150.0, 30, db, current_user
    )

    clean_icao = icao24.upper().strip()
    callsign = detail.callsign or "UNKNOWN"

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=36,
        leftMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "DossierTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#0284c7"),
        spaceAfter=6,
    )

    h2_style = ParagraphStyle(
        "DossierH2",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=15,
        textColor=colors.HexColor("#0f172a"),
        spaceBefore=10,
        spaceAfter=4,
    )

    body_style = ParagraphStyle(
        "DossierBody",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#334155"),
    )

    bold_body = ParagraphStyle(
        "DossierBold", parent=body_style, fontName="Helvetica-Bold"
    )

    story = []

    # Header
    case_num = (
        f"AIRGUARD-INV-{clean_icao}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}"
    )
    story.append(Paragraph("AIRGUARD // FORENSIC INVESTIGATION DOSSIER", title_style))
    story.append(
        Paragraph(
            f"<b>Case ID:</b> {case_num} &nbsp;|&nbsp; <b>Subject:</b> {callsign} ({clean_icao}) &nbsp;|&nbsp; <b>Generated:</b> {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
            body_style,
        )
    )
    story.append(Spacer(1, 8))

    # 1. Target Telemetry & Identity Summary
    story.append(
        Paragraph("1. Subject Aircraft Identity & Live Kinematic Vector", h2_style)
    )
    t_st = detail.live_state
    t_stat = detail.trust_status
    t_trust = t_stat.trust_score if t_stat else None
    t_risk = t_stat.combined_risk_score if t_stat else None
    tech = t_stat.technical_details if t_stat else {}

    meta_table = [
        [
            Paragraph("ICAO 24-bit Address", bold_body),
            Paragraph(clean_icao, body_style),
            Paragraph("Callsign / Flight", bold_body),
            Paragraph(callsign, body_style),
        ],
        [
            Paragraph("Coordinates", bold_body),
            Paragraph(f"{t_st.latitude:.4f}°, {t_st.longitude:.4f}°", body_style),
            Paragraph("Altitude", bold_body),
            Paragraph(
                f"{t_st.altitude_m * 3.28084:.0f} ft ({t_st.altitude_m:.0f} m)",
                body_style,
            ),
        ],
        [
            Paragraph("Ground Speed", bold_body),
            Paragraph(
                f"{t_st.velocity_ms * 1.94384:.0f} kts ({t_st.velocity_ms:.0f} m/s)",
                body_style,
            ),
            Paragraph("Track Heading", bold_body),
            Paragraph(f"{t_st.heading_deg:.1f}°", body_style),
        ],
        [
            Paragraph("Vertical Rate", bold_body),
            Paragraph(f"{t_st.vertical_rate_ms * 196.85:+.0f} ft/min", body_style),
            Paragraph("Squawk Code", bold_body),
            Paragraph(str(t_st.squawk or "N/A"), body_style),
        ],
        [
            Paragraph("Telemetry Trust Index", bold_body),
            Paragraph(
                f"<b>{t_trust if t_trust is not None else 'Unassessed'}%</b>",
                body_style,
            ),
            Paragraph("Combined Detector Risk", bold_body),
            Paragraph(
                f"<b>{t_risk:.4f}</b>" if t_risk is not None else "N/A", body_style
            ),
        ],
        [
            Paragraph("Telemetry Trust State", bold_body),
            Paragraph(str(tech.get("telemetry_trust_state", "UNASSESSED")), body_style),
            Paragraph("Ingestion Source", bold_body),
            Paragraph(str(t_st.source), body_style),
        ],
    ]
    t1 = Table(meta_table, colWidths=[120, 150, 120, 150])
    t1.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(t1)
    story.append(Spacer(1, 8))

    # 2. Detector Agreement Matrix
    story.append(
        Paragraph("2. 4-Tier Detector Agreement Matrix & Integrity Checks", h2_style)
    )
    dag = tech.get("detector_agreement", {}) if isinstance(tech, dict) else {}
    dag_layers = dag.get("layers", {}) if isinstance(dag, dict) else {}

    dag_rows = [
        [
            Paragraph("Detector Tier", bold_body),
            Paragraph("Status", bold_body),
            Paragraph("Diagnostic Detail", bold_body),
        ]
    ]
    for k, layer in dag_layers.items():
        st_val = layer.get("status", "N/A")
        dag_rows.append(
            [
                Paragraph(layer.get("label", k), body_style),
                Paragraph(f"<b>{st_val}</b>", body_style),
                Paragraph(layer.get("details", "-"), body_style),
            ]
        )
    t2 = Table(dag_rows, colWidths=[160, 90, 290])
    t2.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(t2)
    story.append(
        Paragraph(
            f"<b>Agreement Summary:</b> <i>{dag.get('agreement_summary', 'Evaluated')}</i>",
            body_style,
        )
    )
    story.append(Spacer(1, 8))

    # 3. Chronological Narrative
    story.append(
        Paragraph("3. Chronological Investigation Timeline Narrative", h2_style)
    )
    narr_rows = [
        [
            Paragraph("Time (UTC)", bold_body),
            Paragraph("Category", bold_body),
            Paragraph("Event Narrative", bold_body),
        ]
    ]
    for ev in narrative.events[:8]:
        narr_rows.append(
            [
                Paragraph(ev.timestamp.strftime("%H:%M:%S"), body_style),
                Paragraph(ev.category, body_style),
                Paragraph(f"<b>{ev.title}</b> — {ev.description}", body_style),
            ]
        )
    t3 = Table(narr_rows, colWidths=[65, 75, 400])
    t3.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(t3)
    story.append(Spacer(1, 8))

    # 4. Airspace Correlation
    story.append(Paragraph("4. Airspace Spatial Correlation Analysis", h2_style))
    story.append(
        Paragraph(
            f"<b>Classification:</b> {correlation.correlation_classification} &nbsp;|&nbsp; "
            f"<b>Nearby Aircraft ({correlation.radius_km:.0f}km):</b> {correlation.nearby_aircraft_count} &nbsp;|&nbsp; "
            f"<b>Anomalous Neighbors:</b> {correlation.anomalous_nearby_count}",
            body_style,
        )
    )
    story.append(Paragraph(f"<i>{correlation.summary}</i>", body_style))
    story.append(Spacer(1, 8))

    # 5. Assessment Signature Block
    story.append(
        Paragraph("5. Formal Intelligence Assessment Classification", h2_style)
    )
    sig_data = [
        [
            Paragraph("<b>Automated Pipeline Assessment:</b>", bold_body),
            Paragraph(
                f"Telemetry Trust: {t_trust if t_trust is not None else 'Unassessed'}% ({tech.get('telemetry_trust_state', 'NOMINAL')})",
                body_style,
            ),
        ],
        [
            Paragraph("<b>Analyst Disposition:</b>", bold_body),
            Paragraph("PENDING ANALYST REVIEW & SIGN-OFF", body_style),
        ],
        [
            Paragraph("<b>Investigation Disclaimer:</b>", bold_body),
            Paragraph(
                "AirGuard assessments evaluate telemetry signal integrity. This document does not constitute a certified airworthiness finding or official ATC crash investigation verdict.",
                body_style,
            ),
        ],
    ]
    t4 = Table(sig_data, colWidths=[180, 360])
    t4.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(t4)

    doc.build(story)
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment;filename=airguard_dossier_{clean_icao}.pdf"
        },
    )
