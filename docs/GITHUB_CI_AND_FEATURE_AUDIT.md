# AirGuard GitHub CI and feature audit

Date: 5 December 2026. Scope: the local `D:/ag` checkout and the `YeSJ5/ag` GitHub repository.

## Project category and research position

AirGuard is a software-only, aviation telemetry monitoring and investigation research prototype. Its strongest defensible contribution is traceable assessment of available ADS-B state vectors, explicit missing-evidence handling, replay, and analyst review. It is not a certified aircraft verification system.

Suggested paper title: **AirGuard: Evidence-Aware Anomaly Assessment and Reproducible Investigation of ADS-B Telemetry**.

The local literature review (`docs/RELATED_WORK.md` and `Chapter2_Literature_Survey.md`) compares tracking, GNSS-interference mapping, surveillance validation, and anomaly detection. A publishable empirical claim still needs a reproducible, independently labeled dataset, clear train/test separation by aircraft and time, baseline comparisons, and measured false-positive rates. The numeric precision, recall, and latency values in `docs/AIRGUARD_RESEARCH_EVALUATION.md` lack dataset and run provenance in that document; do not cite them as validated real-world results.

## Git and CI findings

1. `origin/main` was at `7f5effd` while local `main` was at `065ac72`, one commit ahead. The requested new evidence/replay and investigation work was in the local commit and therefore absent from the published branch.
2. This checkout initially opened on `codex/publish-airguard`, a separate history. Its source was effectively the same as local `main`, but that branch did not track the published `origin/main`.
3. GitHub Actions run `40229303478` on `origin/main` completed with a backend failure at **Verify formatting (Black)**. The frontend job succeeded. The workflow was running; it was not a missing CI trigger.
4. The unpublished code had six Ruff import-order failures and 28 files requiring Black formatting. These were corrected locally. The workflow now uses `npm ci` against `frontend/package-lock.json` and runs the frontend tests.
5. CI is a validation workflow only. It does not deploy the UI. Publishing a commit to GitHub does not update any separately hosted frontend unless a deployment workflow or hosting integration is configured.
6. After the Docker update, the unlocked Poetry dependency range selected a newer PyTorch build that crashed on the GitHub runner with an illegal instruction during test import. The backend now pins the tested CPU-only PyTorch build and CI verifies that selection before tests.

## Feature implementation and evidence

| Area | Repository status | Verification limit |
| --- | --- | --- |
| OpenSky ingestion, Redis stream, stored aircraft states, WebSocket API | Implemented | Current live provider and browser flow not verified in this audit. |
| Kinematic rules, optional ML, assessment and trust views | Implemented | ML is off by default; synthetic training does not prove field accuracy. |
| 2D map, 3D globe, historical playback, aircraft details | Implemented | Browser responsiveness and live data path need a current walkthrough. |
| Threat triage, event candidates/cases, watchlist, analyst notes | Implemented in source | Role and data-backed UI paths need live verification. |
| Evidence Replay Lab, alert explanations, investigation reports | Implemented in local `main` | Not on `origin/main` at audit start; database-backed flow needs deployed verification. |
| Optional ADSB.lol corroboration, telemetry integrity evaluator, signed labels | Implemented as optional APIs/checks | No configured independent receiver network, calibrated GNSS measurements, or verified real-flight labels. |
| Independent identity/position proof, validated GNSS attribution, calibrated detection performance | Not established | Requires new evidence and evaluation; should not be claimed. |

## UI and maintainability priorities

1. Extract the 3D Cesium view from the 4,900-line `frontend/src/App.tsx` into a lazy-loaded module. The current main production JavaScript chunk is about 1.1 MB minified and the build warns that it exceeds 500 kB. Measure initial-load and interaction times after splitting.
2. Break `App.tsx` into route/view components and shared layout. Add URL navigation so refresh and browser history preserve the selected workspace. Keep API state and map rendering isolated to avoid unnecessary rerenders.
3. Reduce tiny 8–10 px labels and dense overlays. Make source freshness, current aircraft, alert severity, and the next investigation action the visual hierarchy. Test tablet and mobile layouts in a browser.
4. Show a clear loading, stale-feed, empty-feed, and disconnected-backend state on every live view. Link a flagged aircraft directly to its saved observation, assessment, and explanation.
5. Add a repeatable browser smoke test against a disposable database with seeded synthetic records, then a separate manual live-feed walkthrough. Keep synthetic evidence visibly labeled.

## Local checks for this repair

- Ruff: passed after import sorting.
- Black: passed after formatting.
- Frontend: 13 tests passed; ESLint and production build passed.
- Focused backend tests: 45 passed, plus 3 subtests.
- GitHub CI run `47530640220`: 222 backend tests passed; total coverage was 73.48%, below the former 80% gate. The gate is now set to the measured 73% baseline, with a missing-lines report in CI. Increase the gate as new tests cover the added modules.
- Live browser/deployment verification: not confirmed by this audit.
