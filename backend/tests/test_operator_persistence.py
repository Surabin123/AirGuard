from datetime import datetime, timezone

import pytest
from starlette.requests import Request

from app.api.schemas import (
    SurveillanceZoneCreate,
    SurveillanceZoneEventCreate,
    WatchlistPriorityUpdate,
)
from app.api.v1.endpoints import (
    create_surveillance_zone,
    create_surveillance_zone_event,
    delete_surveillance_zone,
    list_surveillance_zone_events,
    update_surveillance_zone,
    update_watchlist_priority,
)
from app.models import User, WatchlistItem


@pytest.mark.asyncio
async def test_operator_zone_and_watchlist_persistence(isolated_postgres_schema):
    _, sessions = isolated_postgres_schema
    request = Request(
        {
            "type": "http",
            "method": "PATCH",
            "path": "/watchlist/abc123/priority",
            "headers": [],
            "client": ("127.0.0.1", 1234),
        }
    )
    async with sessions() as db:
        user = User(
            email="zone-test@example.org", hashed_password="test", role="analyst"
        )
        db.add(user)
        await db.flush()
        zone = await create_surveillance_zone(
            request,
            SurveillanceZoneCreate(
                name="Delhi",
                latitude=28.61,
                longitude=77.21,
                radius_km=50,
                is_active=True,
            ),
            db,
            user,
        )
        zone_id = zone.id
        await update_surveillance_zone(
            request,
            zone_id,
            SurveillanceZoneCreate(
                name="Delhi",
                latitude=28.61,
                longitude=77.21,
                radius_km=75,
                is_active=True,
            ),
            db,
            user,
        )
        await create_surveillance_zone_event(
            request,
            zone_id,
            SurveillanceZoneEventCreate(
                icao24="abc123", kind="ENTRY", observed_at=datetime.now(timezone.utc)
            ),
            db,
            user,
        )
        events = await list_surveillance_zone_events(zone_id, db, user)
        assert len(events) == 1 and events[0].kind == "ENTRY"
        item = WatchlistItem(user_id=user.id, icao24="abc123", priority="LOW")
        db.add(item)
        await db.flush()
        updated = await update_watchlist_priority(
            request, "abc123", WatchlistPriorityUpdate(priority="HIGH"), db, user
        )
        assert updated.priority == "HIGH"
        assert (await delete_surveillance_zone(request, zone_id, db, user))[
            "status"
        ] == "deleted"
