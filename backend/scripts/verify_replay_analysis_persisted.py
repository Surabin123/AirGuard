"""Read-only verification of replay analysis against a saved signed recording run."""

import asyncio
import json

from sqlalchemy import func, select

from app.api.v1.evidence_replay import get_run_analysis, get_run_report, reproduce
from app.core.database import async_session_maker
from app.models import AircraftState, Alert, EvidenceReplayRun


async def main():
    async with async_session_maker() as db:
        before = (await db.scalar(select(func.count()).select_from(AircraftState)), await db.scalar(select(func.count()).select_from(Alert)))
        row = (await db.execute(select(EvidenceReplayRun).where(EvidenceReplayRun.source_kind == "signed_recording_export").order_by(EvidenceReplayRun.id.desc()).limit(1))).scalar_one_or_none()
        if row is None:
            print(json.dumps({"verified": False, "reason": "No saved signed recording run"}))
            return
        analysis = await get_run_analysis(row.id, 120, 12, 5, None, db, None)
        report = await get_run_report(row.id, db, None)
        reproduction = await reproduce(row.id, db, None)
        after = (await db.scalar(select(func.count()).select_from(AircraftState)), await db.scalar(select(func.count()).select_from(Alert)))
        assert before == after
        assert analysis["experiment_hash"] == row.experiment_hash == report["reproducibility"]["experiment_hash"]
        assert analysis["observation_count"] == report["observation_range"]["count"]
        assert reproduction["reproduced"] is True
        print(json.dumps({"verified": True, "run_id": row.id, "source_kind": row.source_kind, "observation_count": analysis["observation_count"], "detector_count": len(analysis["detectors"]), "changed_observation_count": len(analysis["changed_observations"]), "reproduced": reproduction["reproduced"], "before_states_alerts": before, "after_states_alerts": after, "provider_authenticity_independently_verified": False}))


if __name__ == "__main__":
    asyncio.run(main())
