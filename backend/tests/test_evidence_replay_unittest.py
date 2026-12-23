"""Dependency-light scenario checks runnable with python -m unittest."""

import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError

from app.api.v1.evidence_replay import RecordingPack, _signature, reproduce
from app.evidence_replay import (
    ExperimentConfig,
    _digest,
    evaluate_saved_runs,
    run_experiment,
)


def recorded_track():
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return [
        {
            "id": i + 1,
            "icao24": "a1b2c3",
            "source": "test_fixture",
            "is_synthetic": True,
            "received_at": (start + timedelta(seconds=10 * i)).isoformat(),
            "latitude": 20 + i * 0.001,
            "longitude": 77 + i * 0.001,
            "altitude_m": 9000.0,
            "velocity_ms": 230.0,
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
        }
        for i in range(12)
    ]


class EvidenceReplayTests(unittest.TestCase):
    def test_recording_signature_survives_browser_json_roundtrip(self):
        observations = [{"icao24": "a1b2c3", "latitude": 20.0, "velocity_ms": 230.0}]
        browser_copy = json.loads(json.dumps(observations))
        browser_copy[0]["latitude"] = 20
        browser_copy[0]["velocity_ms"] = 230
        self.assertEqual(
            _signature("a1b2c3", "demo", observations),
            _signature("a1b2c3", "demo", browser_copy),
        )

    def test_original_is_preserved_and_counterfactual_is_isolated(self):
        track = recorded_track()
        before = copy.deepcopy(track)
        result = run_experiment(track, ExperimentConfig(scenario="position_jump"))
        self.assertEqual(track, before)
        self.assertEqual(result["original"], before)
        self.assertNotEqual(result["modified"][2]["latitude"], before[2]["latitude"])
        self.assertTrue(result["modified"][2]["counterfactual"])
        self.assertNotIn("counterfactual", result["modified"][0])

    def test_reproducibility(self):
        track = recorded_track()
        config = ExperimentConfig(
            scenario="gradual_drift", intensity=1.4, duration=6, seed=19
        )
        self.assertEqual(run_experiment(track, config), run_experiment(track, config))

    def test_existing_rule_detects_sudden_jump(self):
        result = run_experiment(
            recorded_track(), ExperimentConfig(scenario="position_jump")
        )
        self.assertEqual(result["summary"]["original_alerts"], 0)
        self.assertTrue(result["modified_assessments"][2]["alert"])
        self.assertEqual(
            result["modified_assessments"][2]["checks"]["position_jump"]["status"],
            "FLAG",
        )

    def test_missing_field_is_unavailable(self):
        result = run_experiment(
            recorded_track(),
            ExperimentConfig(scenario="missing_field", missing_field="vertical_rate"),
        )
        self.assertEqual(
            result["modified_assessments"][2]["checks"]["climb_rate"]["status"],
            "UNAVAILABLE",
        )
        self.assertIn(
            "vertical_rate", result["modified"][2]["data_quality"]["missing_fields"]
        )

    def test_stale_data_abstains(self):
        result = run_experiment(
            recorded_track(), ExperimentConfig(scenario="stale_observation")
        )
        self.assertEqual(
            result["modified_assessments"][2]["status"], "INSUFFICIENT_EVIDENCE"
        )
        self.assertIsNone(result["modified_assessments"][2]["risk_index"])

    def test_invalid_window(self):
        with self.assertRaises(ValueError):
            run_experiment(
                recorded_track(),
                ExperimentConfig(scenario="replay_segment", start_index=1),
            )
        with self.assertRaises(ValueError):
            run_experiment(
                recorded_track()[:2], ExperimentConfig(scenario="position_jump")
            )

    def test_invalid_configuration_rejected(self):
        with self.assertRaises(ValidationError):
            ExperimentConfig(scenario="not_an_attack")
        with self.assertRaises(ValidationError):
            ExperimentConfig(scenario="position_jump", threshold=1.5)

    def test_population_metrics_withheld_for_one_track(self):
        config = ExperimentConfig(scenario="position_jump")
        result = run_experiment(recorded_track(), config)
        metrics = evaluate_saved_runs(
            [
                {
                    "icao24": "a1b2c3",
                    "configuration": config.model_dump(),
                    "result": result,
                }
            ]
        )
        self.assertIsNone(metrics["precision"])
        self.assertIsNone(metrics["pr_auc"])
        self.assertEqual(metrics["aircraft_count"], 1)


class EvidenceReplayPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_reproduction_matches_jsonb_round_trip(self):
        config = ExperimentConfig(scenario="position_jump")
        result = run_experiment(recorded_track(), config)
        stored = json.loads(json.dumps(result))
        row = SimpleNamespace(
            result=stored,
            configuration=config.model_dump(),
            experiment_hash=result["experiment_hash"],
        )
        db = SimpleNamespace(get=AsyncMock(return_value=row))
        response = await reproduce(1, db=db, user=None)
        self.assertTrue(response["reproduced"])

    async def test_reproduction_preserves_legacy_configuration_hash(self):
        config = ExperimentConfig(scenario="position_jump")
        result = json.loads(json.dumps(run_experiment(recorded_track(), config)))
        legacy = config.model_dump()
        legacy["rule_config"].pop("max_turn_rate_deg_s")
        legacy["rule_config"].pop("min_turn_step_km")
        result["config_hash"] = _digest(legacy)
        result["experiment_hash"] = _digest(
            {
                "input": result["original"],
                "config": legacy,
                "version": result["scenario_version"],
                "detector": result["detector_version"],
            }
        )
        row = SimpleNamespace(
            result=result,
            configuration=legacy,
            experiment_hash=result["experiment_hash"],
        )
        response = await reproduce(
            1, db=SimpleNamespace(get=AsyncMock(return_value=row)), user=None
        )
        self.assertTrue(response["reproduced"])


class RecordingSignatureValidationTests(unittest.TestCase):
    def test_non_ascii_and_non_hex_signatures_are_validation_errors(self):
        for signature in ("\u0080", "g" * 64, "a" * 65):
            with self.subTest(signature=signature), self.assertRaises(ValidationError):
                RecordingPack.model_validate(
                    {
                        "icao24": "a1b2c3",
                        "provenance": "synthetic test fixture",
                        "observations": [{}, {}, {}],
                        "signature": signature,
                    }
                )


if __name__ == "__main__":
    unittest.main()
