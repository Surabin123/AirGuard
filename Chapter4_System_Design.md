# CHAPTER 4

# SYSTEM DESIGN

## 4.1 Design Overview

AirGuard is designed as a layered, event-processing application. A provider adapter obtains aircraft state observations; the ingestion service normalizes and queues them; a detection worker assesses eligible telemetry; PostgreSQL stores observations and review records; and FastAPI and the browser client make the stored information available to users. Redis has two separate design roles: Streams buffer ingestion work for the worker, while Pub/Sub transports processed updates toward connected clients.

The design separates source facts from interpretations. The aircraft state record holds values reported by a data source and provenance fields. Derived movement values are computed from related observations. Assessments and alerts hold rule or model results. Analyst actions, such as an alert status change or case review, are stored as separate records. This separation supports traceability and prevents an analytical result from overwriting the original report.

The live machine-learning path is configurable and disabled by default. Deterministic checks and model results are therefore treated as distinct detector paths. An unavailable model, missing input, or source failure is represented as unavailable evidence and is not interpreted as a normal assessment. ADSB.lol corroboration is also optional and disabled by default; it is a position comparison and not an independent hardware authentication service.

## 4.2 System Architecture

Figure 4.1 shows AirGuard’s actual application architecture, including provider ingestion, queued telemetry processing, detector components, persistence, API delivery, and the browser dashboard. The outer boundary separates application services from the external OpenSky source.

### Figure 4.1 AirGuard system architecture

![Figure 4.1 AirGuard system architecture](diagrams/Figure4_1_System_Architecture.png)

OpenSky observations enter through the ingestion service and are queued in Redis Streams. The worker applies deterministic rules and, only when enabled and available, optional model inference. Assessment data is stored in PostgreSQL and served through FastAPI. The dashed connector in the figure identifies the optional live-ML path; it does not represent Isolation Forest, which is an offline baseline.

### Table 4.1 Component responsibilities

| Component | Design responsibility | Main input | Main output |
|---|---|---|---|
| OpenSky adapter | Request state vectors and report provider response condition | Configured credentials, polling region, request time | Provider state vectors or source status |
| Ingestion service | Validate response shape, normalize fields, attach provenance, control retries and queue records | Provider response | Normalized telemetry event |
| Redis Streams | Buffer telemetry events between acquisition and processing | Normalized event | Ordered stream item for a consumer group |
| Detection worker | Consume queued records, obtain applicable context, run configured checks, persist results | Stream event and available aircraft history | State, assessment, alert, and update event |
| PostgreSQL | Store source observations and related investigation records | Database transactions | Durable queryable application records |
| Redis Pub/Sub | Carry processed update messages to the API process | Worker update | Pub/Sub event |
| FastAPI services | Validate client requests, authorize users, query/update records, expose health and reports | REST/WebSocket request | Validated JSON response, stream message, or PDF |
| React client | Display aircraft, source condition, alerts, history, and investigation tools | API responses and WebSocket events | User selection and review actions |

## 4.3 Telemetry Processing Design

An observation moves through the system as a source record with identity, state fields, timestamp, and quality context. The ingestion service validates and normalizes the provider response before it is queued. The worker uses recent aircraft history for checks that require successive observations. Database uniqueness on the ingestion identifier helps prevent duplicate persistence if a queued item is delivered more than once. An empty or unavailable provider response remains a source status and is not replaced with generated aircraft.

### Table 4.2 Principal telemetry fields and design use

| Field | Unit / representation | Design use |
|---|---|---|
| `icao24` | Six-character aircraft address | Groups observations, links aircraft views and identifies alert subjects |
| `callsign` | Text, optional | User-facing label and search context; not assumed to be unique |
| `latitude`, `longitude` | Decimal degrees | Map placement and position comparison |
| `altitude_m` | Metres, when supplied/normalized | Vertical-state display and applicable consistency checks |
| `velocity_ms` | Metres per second | Speed display and movement-feature calculation |
| `heading_deg` | Degrees | Direction display and turn/change features |
| `vertical_rate_ms` | Metres per second | Climb/descent display and applicable vertical-rate check |
| `on_ground` | Boolean | State context for applicable rule evaluation |
| `received_at` | UTC-aware timestamp | Ordering observations, checking freshness, and querying history |
| `source` | Provider identifier | Data provenance and source-health presentation |
| `reported_nic` / quality metadata | Optional integer and JSON fields | Preserve available quality evidence and observed-field context |
| `is_synthetic` | Boolean provenance marker | Keep controlled or generated records distinct from live-source observations |

The unit conventions shown here reflect the normalized application model. Conversion is performed at the ingestion or presentation boundary where required. A missing value is not treated as a measured zero. The quality metadata records which inputs were actually observed so downstream checks can determine whether they have sufficient evidence.

## 4.4 Assessment and Alert Design

Assessment is performed after ingestion and uses the applicable record fields, prior history, and configuration. Figure 4.2 is a component view of the detection service: independent rule and model components provide evidence to an aggregation component, which records the resulting assessment and any alert. A model contributes an output only when its live path is enabled and the required model is available.

### Figure 4.2 Telemetry assessment architecture

![Figure 4.2 Telemetry assessment architecture](diagrams/Figure4_2_Assessment_Architecture.png)

The project’s rule module contains checks including position jump, impossible climb rate, altitude/velocity mismatch, low-signal confidence, and trajectory-turn conditions. The exact checks that run depend on available values and the active rule configuration. A check result can include a flag, measured value, threshold, and explanation. The result is a review signal; it does not prove spoofing or hostile intent.

The autoencoder and supervised ensemble are separate model paths. The autoencoder estimates reconstruction-based deviation for its supported kinematic inputs. The ensemble uses engineered telemetry and rule-derived features to estimate a class score; SHAP explanations are available where the fitted ensemble and explainer are loaded. The live-ML setting defaults to disabled, so the design requires explicit indication of disabled, unavailable, or evaluated states. Isolation Forest remains an offline baseline and is not in the live worker path.

### Table 4.3 Assessment output design

| Output | Stored or displayed content | Interpretation |
|---|---|---|
| Rule assessment | Rule status, applicable measurement, threshold, and signal/reason fields | A condition was evaluated against available telemetry |
| Model score | Score and model availability/version when inference ran | Model-specific evidence; absent score means no inference result |
| Assessment record | Status, risk value when available, rule coverage, signal details, detector version, assessment time | Consolidated record linked to the original aircraft state |
| Alert record | Triggered rule flags, model scores where available, reason text, state reference, detection time, workflow status | Work item for review; not proof of cause or intent |
| Analyst disposition | Acknowledgement, status transition, case decision, or note | Human review information stored separately from machine assessment |

## 4.5 Data Storage Design

PostgreSQL is the durable data layer. The schema separates high-volume aircraft states from assessments, alert workflow, user activity, and controlled replay records. Aircraft states are indexed by ICAO24 and received time to support aircraft history queries. The ingestion identifier is uniquely constrained when present. Alerts reference the source aircraft state that generated them, while assessment rows retain detector version and signal information. Replay records include input/configuration hashes and results, and are kept distinct from live aircraft states.

### Table 4.4 Main persistence entities

| Entity | Relationship and key design role |
|---|---|
| `aircraft_states` | Source observation; indexed by `icao24` and `received_at`, with provenance, quality, and synthetic flags |
| `aircraft_assessments` | One assessment per persisted state; stores status, coverage, signals, and detector version |
| `alerts` | References triggering aircraft state; stores available detector scores, reasons, and current workflow status |
| `alert_transitions` | Records changes to alert status over time |
| `users`, `audit_logs` | User identities/roles and administrative or security-relevant activity |
| `watchlist_items`, `analyst_notes` | User tracking preferences and authored investigation comments |
| `airspace_event_cases`, `airspace_event_case_reviews` | Case disposition and review history for candidate events |
| `model_runs`, `evidence_replay_runs` | Evaluation summaries and isolated replay experiment inputs/results |

### Figure 4.3 AirGuard evidence data model

![Figure 4.3 AirGuard evidence data model](diagrams/Figure4_3_Evidence_Data_Model.png)

The data model preserves a traceable relationship between an aircraft state, its assessment, and any alert generated from that state. Alert transitions preserve workflow history. User-owned notes and watchlist records remain linked to their authoring user. Replay results are kept distinct from live aircraft-state records.

## 4.6 User Interface Design

The React client organizes the application around airspace exploration and investigation. The map presents available aircraft positions and selection state. Selecting an aircraft opens its details and available historical or route context. Alert and threat views present assessment evidence and review controls. Historical playback uses records already held by the application. Additional investigation components provide state comparison, narrative timelines, alert explanations, detector agreement, trust evidence, analyst notes, watchlist management, source health, and PDF report requests.

The shared store coordinates selection and active view state across airspace and investigation modules. The API client handles REST calls and WebSocket updates. Map interpolation is a visual aid between received states; it does not create new telemetry records. Playback uses stored time-ordered observations and retains visible gaps where observations are absent.

## 4.7 Design of Key Modules

### 4.7.1 Ingestion module

The ingestion module owns provider communication, polling state, retries, normalization, and enqueueing. OAuth2 is used when OpenSky client credentials are configured; anonymous access is possible with provider-imposed quota limits. The service records the last poll attempt, last successful update, response status, counts, and retry/cooldown information for health views. An empty `states` result remains an empty result. It is not replaced with simulated aircraft.

### 4.7.2 Detection module

The detection service maintains recent in-memory observations for checks that require temporal comparisons. It evaluates rules and available model paths, creates an assessment record for the observation, and creates an alert when configured criteria are met. Versioned detector output and evidence coverage help distinguish a fully evaluated observation from one that lacks required inputs. Worker-side idempotency and database constraints protect against duplicate processing.

### 4.7.3 API and security module

FastAPI routes provide typed request and response contracts for aircraft, history, routes, alerts, event cases, reports, source health, data quality, models, and administrative functions. Authentication uses signed access tokens, with password hashing and role-based dependencies for protected operations. Rate limiting and configured CORS origins apply at the API boundary. A WebSocket client is authenticated separately before it receives airspace updates.

### 4.7.4 Frontend and live-update module

The frontend uses REST for queries and user actions and WebSocket messages for live updates. A shared client-side store coordinates current aircraft, selection, alert, and view state. The map uses the latest valid state and interpolation for display continuity; interpolated positions are visual estimates between observations and must not be mistaken for separately received telemetry. Historical playback uses stored time-ordered records and exposes gaps where records are absent.

## 4.8 Deployment Design

The Docker Compose deployment includes PostgreSQL, Redis, the API service, a separate detection-worker service, and the frontend container. The API runs database migrations during startup in the Compose definition. Database and Redis health checks are used to order dependent service startup. Prometheus and Grafana are included in the development stack for metrics visualization, while Jaeger is available for OpenTelemetry traces when configured. Local source development can run the backend and frontend separately.

Configuration is provided through environment variables for database URL, Redis URL, OpenSky credentials, provider polling/region settings, live-ML enablement, optional ADSB.lol corroboration, logging, and security settings. Development defaults are not production secrets. Production deployment must supply strong secrets, appropriate remote service URLs, restricted browser origins, and protected access to monitoring tools. The system’s coverage and polling cadence remain subject to provider policy and service quotas.

## 4.9 Design Decisions and Rationale

| Design decision | Rationale in this project |
|---|---|
| Separate ingestion from queued detection | Prevents provider polling from being tightly coupled to the full assessment workload and supports worker-side consumption |
| Use PostgreSQL for durable records | Preserves observations, assessments, alerts, cases, and user actions across service restarts |
| Use Redis Streams and Pub/Sub for distinct purposes | Streams buffer work; Pub/Sub carries processed updates to connected clients |
| Keep source state separate from assessments | Allows a reviewer to inspect reported telemetry independently from the detector conclusion |
| Make model inference conditional | Ensures disabled or missing models are not presented as active evaluation |
| Separate replay records from live states | Keeps controlled experiments from contaminating source observations and live alert history |
| Provide REST and WebSocket interfaces | REST supports bounded queries and actions; WebSocket supports connected-client updates |
| Persist review actions separately | Preserves who acknowledged, annotated, or dispositioned an alert/case and when |

