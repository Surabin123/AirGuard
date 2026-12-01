# Evidence Replay Lab

## Purpose and current scope

The lab runs controlled counterfactual changes against persisted non-synthetic live-feed observations, signed AirGuard exports, or a clearly labeled built-in synthetic baseline. It compares the existing AirGuard kinematic rule functions on original and modified copies. It does not write modified observations to `aircraft_states`, `aircraft_assessments`, or `alerts`. Results are stored only in `evidence_replay_runs` and are always marked simulated.

This is a research and investigation aid, not a real-world spoofing verdict. A rule alert means the modified or original telemetry crossed a configured heuristic boundary. Missing NIC and receiver timing are reported unavailable. The ensemble and autoencoder are excluded from this deterministic comparison because their current training does not validate live use.

## Architecture

1. `GET /api/v1/evidence-replay/recordings` lists aircraft with at least three persisted non-synthetic live observations.
2. `GET /api/v1/evidence-replay/recordings/{icao24}` exports up to 200 observations with source and field availability metadata. The export is signed with the server secret so it can be imported for a later replay without OpenSky connectivity. The signature attests that this AirGuard instance exported the bytes; it does not prove the upstream provider or aircraft was authentic.
3. `POST /api/v1/evidence-replay/runs` validates an uploaded signed export or selects observations from the database. The engine copies the observations, changes only the counterfactual copy, runs the existing position jump, climb rate, and altitude/velocity rules on both, and persists the configuration and complete result.
4. `GET /api/v1/evidence-replay/runs` and `GET /api/v1/evidence-replay/runs/{id}` retrieve prior experiments. `POST /api/v1/evidence-replay/runs/{id}/reproduce` reruns a stored input and compares the entire result and experiment hash.
5. `GET /api/v1/evidence-replay/evaluation` computes controlled modification detection rate, unmodified track flag rate, coverage/abstention, and observed detection delay from saved runs. Precision, recall, false-positive rate and PR-AUC are withheld because the unmodified real tracks have no independent benign labels and the modifications are simulated. No population metric from this endpoint represents real-world attack performance.
6. `GET /api/v1/evidence-replay/demo-recording` supplies a signed deterministic synthetic baseline. `GET /api/v1/evidence-replay/runs/{id}/analysis` compares the existing rules, two baselines, and the turn-rate behavior detector. `GET /api/v1/evidence-replay/runs/{id}/report` produces a structured investigation report.

The interface is in **Tools → Historical playback → Evidence Replay Lab**. Analysts can run/save experiments; viewers can inspect recordings, runs and evaluation. Apply all PostgreSQL migrations through `a8d21f9c4b70`. The follow-up revisions add the missing aircraft synthetic-provenance column and reconcile runtime tables omitted by the older migration chain. They create missing objects without overwriting existing rows.

## Scenarios

Position manipulation, ghost/replay behavior, and message delay are documented in [OpenScope-sec](https://github.com/RiccardoCestaro/OpenScope-sec). Trajectory replay fingerprinting is also explored by the [DApIA ADS-B anomaly project](https://github.com/DApIA-Project/Anomaly-Detection). The lab's scenarios are controlled counterfactual transformations inspired by those attack classes; they do not recreate raw RF message injection or prove a real aircraft was attacked.

- `gradual_drift`: adds a growing latitude and longitude offset within the configured window.
- `position_jump`: adds a sudden latitude offset within the configured window.
- `replay_segment`: substitutes coordinates from earlier observations while retaining the current observation references and timestamps.
- `timestamp_shift`: subtracts time from selected observations, allowing interval checks to become unavailable or flag a discontinuity.
- `missing_field`: removes one field from observed-field metadata and the counterfactual value.
- `stale_observation`: marks selected observations as stale; the rule comparison abstains on those rows.

Intensity, start index, duration, threshold, selected rule boundaries, and seed are stored in the configuration. The current scenarios are deterministic and do not draw random values; the seed is retained for reproducible future stochastic scenarios. The scenario version is `evidence-replay-v1`. The replay engine deliberately preserves the original order; altered timestamps can therefore make an interval unassessable.

## Demonstration without a live API

For a self-contained synthetic exhibition:

1. Select **Load fully synthetic offline demo**. No live OpenSky connection or previous recording is required.
2. Run the prepared `position_jump` scenario. Review the synthetic baseline, simulated modifications, timeline markers, detector comparison, and missing evidence.
3. Reproduce the saved result, generate the investigation report, and export its JSON. The AirGuard backend and PostgreSQL are still required to save runs.

For a demonstration using available recorded feed observations:

1. Open Evidence Replay Lab and select an aircraft with at least three observations.
2. Download its signed recording export. Keep this file with the exhibition materials.
3. Later, when OpenSky is unavailable, upload the signed recording export in the lab. The same AirGuard server secret must be configured, and PostgreSQL must still be available for saving results.
4. Select `position_jump`, start index 2, duration 5, and default rule settings. Run the experiment.
5. Inspect the original and simulated trajectories, per-observation rule evidence, unavailable layers, and the detection delay.
6. Open the saved run and choose **Reproduce saved result**. The response must say it matched exactly.

There is no bundled recording whose real-world provenance has been verified. The built-in demo is explicitly synthetic, including its baseline aircraft. The existing frontend playback fixture mixes synthetic and purportedly real entries and is intentionally not used by this lab. Capture an AirGuard server export before an exhibition if recorded feed observations are needed.

## Integration verification (2026-11-02)

On a disposable PostgreSQL 17 cluster, a fresh `alembic upgrade head` completed. A running AirGuard instance ingested real OpenSky state vectors into that database. The verification script exported five persisted observations for one ICAO24, saved and reproduced a simulated experiment, rejected a corrupted signature and invalid window, and confirmed the original 97 observations and zero alerts remained unchanged. It then imported the signed export into a second empty database, reproduced the same result hash and full JSON result, and confirmed that no aircraft observations or alerts were created there. Source authenticity beyond AirGuard's received OpenSky HTTP response was not independently established.

The backend suite, including the eight original scenario tests and new JSONB and rollback regressions, and frontend lint, typecheck and production build were run. The local Vite server returned the Evidence Replay module, and an authenticated HTTP request from its allowed origin retrieved recorded trajectories. Visual browser interaction was not completed because the computer-use service could not safely identify the current Chrome URL. Redis was unavailable; AirGuard's in-process ingestion fallback was used. The one skipped backend test is the Redis integration test.

The standard-library scenario tests cover original-data preservation, reproducibility, sudden jump rule integration, missing-field abstention, stale-data abstention, invalid parameters, and metric withholding.

Remaining research work includes independent real-world labels, aircraft/time holdouts, calibration, meaningful PR-AUC, model comparisons, and source-independent or receiver-level evidence. Aggregate controlled-scenario metrics must not be described as field detection performance.
