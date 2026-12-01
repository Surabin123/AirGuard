# Independent evidence and labeled evaluation

AirGuard's configured OpenSky state vector provides receiver IDs but not calibrated per-receiver ranges, synchronized reception times, or an independent second provider feed. It also lacks GNSS interference measurements. The new checks therefore **abstain** on those claims unless an analyst supplies documented evidence. A caller's provenance statement is retained but cannot be authenticated by AirGuard.

## Investigation workflow

Open **Investigate → Integrity Research**. The capabilities card lists unavailable feeds. The regional card groups persisted rule flags from different ICAO addresses when they occur within a configurable time and distance window. It excludes synthetic rows by default; the optional synthetic view is labeled. Co-occurrence is not GNSS attribution or proof of coordination. The analyst form accepts JSON for either of these checks:

- `POST /api/v1/integrity/source-consistency`: same ICAO, time-aligned positions, distinct declared `independence_group` values, explicit provenance. Returns separation and the configured boundary. One provider or an unaligned report yields `UNAVAILABLE`.
- `POST /api/v1/integrity/receiver-consistency`: reported aircraft position and altitude plus calibrated receiver locations, measured slant ranges, uncertainty, calibration references, and time alignment. At least two declared independent calibrated receiver groups are required. Returns per-receiver expected range, residual, and tolerance. This is a range-consistency check, **not** a multilateration solution or identity proof.

Evidence timestamps must include a timezone offset. A source ID or receiver ID can appear only once per comparison, preventing duplicate records from being counted as independent groups. Independence groups and calibration references remain caller assertions; AirGuard does not authenticate them.

`GET /api/v1/integrity/regional-cooccurrence` reads bounded persisted assessments; `GET /api/v1/integrity/capabilities` explains missing feeds. These reads do not change observations or alerts. Source and receiver submissions are evaluated in memory and are not promoted into operational alert evidence. Analyst access is required to submit them.

### Optional second-provider position cross-check

Set `ENABLE_ADSBLOL_CORROBORATION=true` to enable the analyst/research UI's on-demand `GET /api/v1/integrity/provider-corroboration/{icao24}` request. It compares the latest persisted non-synthetic AirGuard position with a fresh ADSB.lol position, and reports `CONSISTENT`, `CONFLICT`, or `UNAVAILABLE` based on explicit freshness, time-alignment, and separation bounds. The endpoint is rate limited and performs no background polling or writes. The request sends the requested ICAO24 to ADSB.lol.

This is a cross-provider check, **not proof of independent receivers or ground truth**: network receiver coverage may overlap, and provider provenance is not authenticated by AirGuard. Results never change alerts or trust scores. The optional provider API is subject to its operator's current rate limits and service terms; keep the integration disabled if its terms are unsuitable for the deployment.

### Structured GNSS signal measurements

`POST /api/v1/integrity/gnss-signal-consistency` accepts measured C/N0 observations with each sensor's calibration reference, frequency band, baseline, allowed drop, timestamp, and an explicitly declared independence group. It reports `DEGRADED` only when at least two nearby, aligned, fresh sensor groups are available and one supplied observation exceeds its own baseline bound. `NO_DEGRADATION_OBSERVED` means only that these supplied measurements stayed within those bounds; missing, stale, distant, or insufficiently independent groups yield `UNAVAILABLE`.

The endpoint does not persist measurements and does not change alerts. It does not infer interference, spoofing, cause, or aircraft impact. Sensor identity, calibration, baselines, and provenance remain caller-supplied. The capability remains `UNAVAILABLE` until a genuine GNSS measurement feed is connected; JSON fixtures in tests and analyst-submitted values are not real sensor data.

## Labeled evaluation

`POST /api/v1/evidence-replay/labeled-evaluation` accepts a dataset reference and labels for saved run, track, and observation indices. It uses **saved detector predictions**, not client-provided predictions. When both classes have usable assessments it returns a confusion matrix, precision, recall, false-positive rate, trapezoidal PR-AUC, and abstention count. Otherwise class-dependent metrics are `null`. Duplicate or out-of-range labels are rejected. `independent_external_review` accepts only original persisted non-demo feed tracks and requires a signer key ID plus Ed25519 signature. Controlled modified tracks must be labeled `controlled_synthetic`.

Configure `EVALUATION_REVIEWER_PUBLIC_KEYS` as a JSON object mapping reviewer key IDs to base64-encoded raw Ed25519 public keys. Sign the UTF-8 bytes returned by `canonical_manifest_bytes(EvaluationRequest(...))` from `app.label_signatures`; submit the matching `signer_key_id` and base64 signature. The evaluator reports `SIGNATURE_VERIFIED` only when the key is configured and the signature covers the complete canonical manifest. This verifies the manifest signer, not scientific validity, label correctness, reviewer independence, or dataset representativeness.

No independently labeled real-world attack dataset or calibrated receiver feed is bundled, and live ML remains disabled by default. Consequently, **validated real-world spoofing or ML performance is still unavailable** until a trusted reviewer provides actual independently verified labels.
