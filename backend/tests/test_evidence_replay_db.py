"""Transaction safety regression for experiment persistence.

All data in this test is synthetic and lives in a rolled-back PostgreSQL schema.
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import AircraftState, Alert, EvidenceReplayRun


@pytest.mark.asyncio
async def test_failed_experiment_write_rolls_back_without_touching_live_tables(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    async with sessions() as db:
        db.add(
            EvidenceReplayRun(
                owner_id=999999999,
                icao24="a1b2c3",
                source_kind="synthetic_test_fixture",
                input_hash="0" * 64,
                experiment_hash="1" * 64,
                configuration={"scenario": "position_jump"},
                result={"simulated": True},
            )
        )
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()
        assert await db.scalar(select(func.count()).select_from(EvidenceReplayRun)) == 0
        assert await db.scalar(select(func.count()).select_from(AircraftState)) == 0
        assert await db.scalar(select(func.count()).select_from(Alert)) == 0
