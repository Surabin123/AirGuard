# Evidence-based alert explanation

## Architecture

AirGuard already stores an `Alert`, its triggering `AircraftState`, an `AircraftAssessment`, and rule evidence in `Alert.shap_explanation.evidence`. The explanation service reads those rows and nearby same-aircraft observations, builds a chronological timeline, and returns a deterministic account of the persisted decision. It does not update the alert or aircraft observations and does not rerun historical rules using current settings.

New alerts store the rule configuration, detector version, and alert threshold used when they were generated. Older alerts without saved configuration report historical thresholds as unavailable. No historical migration or row backfill invents those values.

`GET /api/v1/alerts/{alert_id}/explanation` requires a viewer, analyst, or admin token. The response includes rule IDs, recorded measurements, saved thresholds, comparison operators, observed and unavailable evidence states, direct table references, a nearby observation timeline, and related Evidence Replay run IDs where the run contains the same triggering observation ID, timestamp, source, position, and ICAO24. This avoids linking unrelated imported recordings that reuse database IDs. Invalid IDs receive HTTP 422; unknown IDs receive HTTP 404.

`POST /api/v1/alerts/{alert_id}/explanation/cases/{case_id}` requires analyst or admin access. It appends a captured explanation to an existing open airspace event case **only when that case's immutable candidate snapshot already contains the alert ID**. It also appends a case review and audit entry. The original alert and aircraft observations remain unchanged. Synthetic alerts cannot be attached to operational cases.

The existing Threats Center alert drawer renders the explanation for the selected persisted alert. The full audit table has an **Explain** action. The drawer includes the rule comparisons, evidence gaps, timeline and compact trajectory, case attachment where eligible, and a link to a related Evidence Replay experiment. The trajectory uses only stored coordinates; it is not another aircraft map.

## Interpretation

`OBSERVED` means a source value or persisted rule result was available. `INFERRED` marks calculated quantities such as implied speed or distance, derived from stored coordinates and timestamps. `UNAVAILABLE` means the source or detector did not supply what that check needs. `INSUFFICIENT_EVIDENCE` means the alert flag cannot be independently restated from saved values and threshold. `CONFLICTING_EVIDENCE` marks disagreement between a stored alert flag and the assessment or saved comparison. A rule that passed constrains the review but does not establish normal behavior. The risk index and severity are heuristic triage outputs, not calibrated probabilities. No output labels spoofing or malicious intent as a fact.

Position jump explanations use saved implied speed and the captured maximum speed. Climb explanations use observed absolute vertical rate. Altitude/velocity explanations show the applicable ground or airborne comparisons. Low-signal explanations require a documented NIC value and displacement. Duplicate-ICAO assessment is unavailable for the current single-stream ingestion pipeline; the explanation can display a historical flag but does not fabricate independent receiver reports.

The surrounding timeline is limited to 100 persisted observations within five minutes on either side of the trigger. It is contextual evidence, not necessarily the exact in-memory predecessor the detector used. The detector's saved per-rule evidence remains the authoritative record of its original calculation. Future changes to rule functions or thresholds cannot retroactively prove an old alert. Unsupported alert flags are listed explicitly.

## Verification and demo

Run backend tests with `DATABASE_URL` pointed to a disposable PostgreSQL database migrated to head:

```text
cd backend
..\.venv\Scripts\python.exe -m pytest tests -q --tb=short
```

Run frontend checks:

```text
cd frontend
npm run test:alert-explanation
npm run lint
npx tsc --noEmit
npm run build
```

To demonstrate, select a persisted alert in **Tools → Alerts** and inspect its explanation in the right drawer. Expand stored rule evidence, review missing fields and the observation timeline, then open a related Evidence Replay run if one is linked. If the alert belongs to an open event case, an analyst can attach the explanation as a captured case snapshot. The demonstration requires a database that actually contains an alert; the UI does not create one for display.

## Limits

The current OpenSky state-vector source normally omits NIC and independent receiver timing. Missing source fields remain unavailable. Older alerts may lack historical thresholds. An alert that was triggered solely by a combined score may have no deterministic rule flag to explain. The case attachment captures the explanation at the time of attachment; it does not replace the original case evidence snapshot. Browser visual verification requires a usable browser automation surface and is separate from component rendering tests.
