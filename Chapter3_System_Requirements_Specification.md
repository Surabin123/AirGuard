# CHAPTER 3

# SYSTEM REQUIREMENTS SPECIFICATION

## 3.1 System Description

AirGuard is a browser-based software application for receiving aircraft state observations from a configured ADS-B data provider, retaining those observations, assessing available telemetry, and presenting aircraft and alert evidence for user review. The system includes a React and TypeScript frontend, a FastAPI backend, PostgreSQL persistence, Redis-based stream processing, and a separate detection worker. The primary live source is the OpenSky Network state-vector service. The application displays provider observations and assessment results; it does not operate a certified surveillance or air-traffic-control system.

The system shall preserve the distinction between reported data, application-derived values, detector outputs, and user decisions. A provider observation is the source record. A calculated change between observations is derived information. A rule flag, model score, or trust classification is an assessment. An acknowledgement, case review, or analyst note is an operator action. Keeping these categories distinct allows a reviewer to understand how an aircraft or alert appears in the interface.

The requirements below describe AirGuard’s software boundaries and documented functions. Live machine-learning execution, external corroboration, and evaluation results depend on configuration and available artifacts. In the current settings, live ML and ADSB.lol corroboration are disabled by default. The system must not describe a disabled or unavailable detector as having evaluated a live observation.

## 3.2 System Architecture

AirGuard uses separate services for feed collection, queued processing, persistence, API access, and the frontend. The ingestion service requests state data from the configured provider, normalizes usable observations, and publishes work to Redis Streams. A worker consumes stream records, applies enabled deterministic assessments and any configured detector path, then persists state and assessment records in PostgreSQL. The API serves aircraft, alert, investigation, health, and configuration data. Redis Pub/Sub and the authenticated WebSocket endpoint deliver updates to connected clients. The React application presents those results in map, aircraft, alert, playback, and investigation views.

### Figure 3.1 AirGuard deployment and service architecture

```mermaid
flowchart TB
    OS[OpenSky state-vector API]
    ING[Ingestion and normalization]
    Q[(Redis Streams)]
    W[Detection worker]
    R[Deterministic rules]
    M[Optional ML models]
    DB[(PostgreSQL records)]
    BUS[(Redis Pub/Sub)]
    API[FastAPI REST API]
    WS[Authenticated WebSocket]
    UI[React dashboard]
    V[Aircraft map and details]
    I[Alerts and investigation]

    OS --> ING --> Q --> W
    W --> R --> DB
    W -. enabled only .-> M --> DB
    W --> BUS --> WS --> UI
    DB --> API --> UI
    UI --> V
    UI --> I
```

The optional ML connection is conditional: `ENABLE_LIVE_ML` defaults to false. The diagram does not imply that every model is loaded in a default run. Redis Streams separate queued detection work from ingestion, while Pub/Sub distributes processed updates. PostgreSQL is the durable store for observations and application records; Redis is used for stream and message transport rather than as the system’s long-term evidence store.

### Figure 3.2 Core record relationships

```mermaid
flowchart TB
    STATE[Aircraft state]
    ASSESS[Aircraft assessment]
    ALERT[Alert]
    TRANS[Alert transition history]
    USER[User]
    WATCH[Watchlist item]
    NOTE[Analyst note]
    AUDIT[Audit log]
    CASE[Airspace event case]
    REVIEW[Case review history]
    REPLAY[Evidence replay run]

    STATE -->|one assessment| ASSESS
    STATE -->|may produce| ALERT
    ALERT -->|status changes| TRANS
    USER --> WATCH
    USER --> NOTE
    USER --> AUDIT
    CASE --> REVIEW
    USER -. optional owner .-> REPLAY
```

Aircraft observations are indexed by aircraft address and receipt time to support recent-history queries. An alert refers to the state record that triggered it. An assessment record can preserve the detector version, status, signal details, and assessment coverage separately from the raw aircraft state. User actions such as alert transitions and case reviews are represented as application records. Evidence replay results are stored separately and are not written as live aircraft telemetry.

## 3.3 User Classes and Access

AirGuard is intended for students, researchers, and reviewers who need to inspect reported aircraft movement and detector evidence. The backend defines viewer, analyst, and administrator access levels. A viewer can use read-oriented application functions available after authentication. Analyst functions include review and disposition actions such as alert status changes, notes, and case review. Administrative functions include user and audit-log management. Endpoint authorization is enforced by backend dependencies; hiding a control in the frontend is not the security boundary.

| User class | Main responsibilities | Typical system access |
|---|---|---|
| Viewer | Explore aircraft state and available history; inspect details and alerts | Read aircraft, history, health, and permitted alert information |
| Analyst | Review alert evidence and record investigation decisions | Acknowledge or update alerts, manage watchlist entries, create notes, review event cases, export reports |
| Administrator | Manage users and review access-related actions | Create or remove users, inspect audit logs, configure privileged application functions |
| Service operator | Configure and maintain the software deployment | Set provider credentials, database and Redis connections, logging and feature flags; monitor service health |

## 3.4 Functional Requirements

The following identifiers can be used when referring to the system requirements in design and verification documents. “Configuration-dependent” means the code path exists but requires a setting, credential, model artifact, or deployment service to be available. It does not mean that the feature is active in every run.

### 3.4.1 Data acquisition and source status

| ID | Requirement | Project-specific acceptance condition |
|---|---|---|
| FR-01 | The system shall request aircraft state-vector data from the configured OpenSky service. | Provider credentials and global or configured-region settings are read from backend configuration. |
| FR-02 | The system shall normalize provider records into the application’s aircraft-state representation. | Records retain aircraft address, available callsign and squawk, position, altitude, speed, heading, vertical rate, on-ground state, source, and received time as supported by the provider response. |
| FR-03 | The system shall identify observations by source and time. | Stored state records include a source and `received_at`; provenance and data-quality information are available to application views. |
| FR-04 | The system shall avoid representing an empty, stale, rate-limited, or unavailable provider response as verified empty airspace. | Source-health and empty-state views communicate feed condition; the system does not create fallback aircraft tracks to fill gaps. |
| FR-05 | The system shall support deduplication of repeated ingestion work. | Ingestion identifiers and database uniqueness controls prevent duplicate persistence for the same ingestion item. |
| FR-06 | The system shall expose source and data-quality status to the user interface. | Health and data-quality endpoints provide information that frontend source views can present. |

### 3.4.2 Aircraft exploration and history

| ID | Requirement | Project-specific acceptance condition |
|---|---|---|
| FR-07 | The system shall display available aircraft on the interactive airspace map. | The map is populated from current application aircraft records and displays available position and identity fields. |
| FR-08 | The system shall allow a user to select or search for an aircraft. | Selection exposes the aircraft’s available details and links to related history or assessment views. |
| FR-09 | The system shall provide aircraft detail information for a valid aircraft address. | Detail data may include current state, trust/assessment information, route context where available, and related alerts. |
| FR-10 | The system shall provide recent aircraft observations and historical lookup. | History queries are bounded by available stored records and the retention configuration. |
| FR-11 | The system shall provide playback controls for available historical observations. | Playback uses records available to the application; it shall not imply that missing intervals contain observed positions. |
| FR-12 | The system shall support comparison of aircraft state across observations. | The aircraft comparison and delta functions use stored records and return only values supported by their inputs. |
| FR-13 | The system shall present route lookup only when route information is available. | Unknown or unavailable route data is represented as unavailable and is not invented from a state vector. |

### 3.4.3 Assessment and alerts

| ID | Requirement | Project-specific acceptance condition |
|---|---|---|
| FR-14 | The system shall apply configured deterministic telemetry checks to eligible observations. | Implemented checks include movement and kinematic consistency conditions; checks shall account for required inputs. |
| FR-15 | The system shall distinguish an untriggered check from a check that could not be evaluated. | Missing telemetry or history is represented as unavailable/insufficient evidence, not as a confirmed pass. |
| FR-16 | The system shall persist assessment status and signal details separately from the aircraft state. | An assessment can retain detector version, status, signals, assessment coverage, risk score when available, and assessment time. |
| FR-17 | The system shall create and display alerts associated with an aircraft observation when alert criteria are met. | Alert details include the source observation, rule flags and available model scores, explanation text, status, and detection time. |
| FR-18 | The system shall allow authorized users to acknowledge or change alert status. | Alert status transitions are available through analyst-authorized endpoints and can be reviewed as transition records. |
| FR-19 | The system shall expose an explanation for an alert using the evidence available to the assessment. | Rule reasons and available detector explanations are shown without claiming that the result proves malicious intent. |
| FR-20 | The system shall support aircraft trust and detector-agreement views as evidence summaries. | Trust and agreement are telemetry assessment constructs; they are not aircraft identity authentication or a safety certification. |
| FR-21 | The system shall support spatial correlation and event-candidate views using stored observations and alerts. | Candidate groups link to their component aircraft/alert records; a candidate does not by itself establish causation. |
| FR-22 | The system shall allow an authorized analyst to create and review an airspace event case. | Cases and review decisions are persisted with case state and review history. |

### 3.4.4 Machine learning and research functions

| ID | Requirement | Project-specific acceptance condition |
|---|---|---|
| FR-23 | The system shall identify whether optional live ML assessment is enabled and available. | Live ML defaults to disabled; the application shall not display a live ML result unless inference actually ran. |
| FR-24 | The system shall support the available autoencoder and supervised ensemble workflows. | The project includes a PyTorch autoencoder and a supervised Random Forest/Gradient Boosting soft-voting ensemble; model behavior depends on compatible artifacts and settings. |
| FR-25 | The system shall keep offline baselines separate from live detector outputs. | Isolation Forest is available in a standalone training workflow and is not represented as an active live detector. |
| FR-26 | The system shall expose model metadata, runs, and supported evaluation information. | Model-run records include evaluation metrics where a labeled evaluation was performed; the dataset and run context must be documented. |
| FR-27 | The system shall support controlled replay without contaminating live telemetry. | Replay inputs and results are stored as replay records, with synthetic/replay provenance kept distinct from live provider observations. |
| FR-28 | The system shall provide model-ablation or comparison information when an evaluation run exists. | Ablation results are associated with the evaluation configuration; no metric is inferred when labels or a completed run are absent. |

### 3.4.5 Investigation, user actions, and reporting

| ID | Requirement | Project-specific acceptance condition |
|---|---|---|
| FR-29 | The system shall allow analysts to maintain a personal aircraft watchlist. | Authorized users can add, view, and remove aircraft watchlist entries with priority and optional notes. |
| FR-30 | The system shall allow analysts to create notes on supported investigation targets. | Notes retain author and creation time and are linked to a target type and identifier. |
| FR-31 | The system shall generate an investigation report for a selected aircraft when report inputs are available. | The backend returns a PDF report containing available identity, telemetry, detector, timeline, correlation, and disposition information. |
| FR-32 | The system shall record security-sensitive or administrative actions in an audit log. | Audit records include the acting user, action, target, time, and available request context. |
| FR-33 | The system shall provide user registration/login and authenticated access. | Passwords are stored as hashes; API authentication uses signed access tokens and role checks. |
| FR-34 | The system shall provide health and operational information to support diagnosis. | System health, source health, pipeline latency, model metadata, and data-quality endpoints expose the implemented status information. |

## 3.5 External Interface Requirements

### 3.5.1 User interface

The user interface shall run in a current desktop or mobile web browser with WebGL support for the 3D globe view. It shall provide aircraft map views, selectable aircraft details, alert review, investigation panels, historical playback, model/source status, and role-appropriate analyst actions. The browser communicates with the backend through versioned REST endpoints and an authenticated WebSocket connection. The interface shall show loading, empty, stale, and error conditions explicitly so that provider availability is not confused with a valid observation or assessment.

### 3.5.2 Software interfaces

| Interface | Purpose | Data exchanged |
|---|---|---|
| OpenSky state-vector API | External aircraft data source | Provider state vectors and provider response status |
| Optional ADSB.lol service | On-demand position corroboration when enabled | Requested aircraft identifier and comparison result; disabled by default |
| FastAPI REST API | Frontend and integration access | JSON requests/responses for aircraft, history, alerts, cases, users, health, models, and reports |
| Authenticated WebSocket | Live browser updates | Processed airspace updates for an authenticated client |
| Redis Streams | Ingestion-to-worker queue | Normalized telemetry work items and stream acknowledgements |
| Redis Pub/Sub | Worker-to-connected-client update transport | Processed telemetry/update events |
| PostgreSQL | Persistent system records | Aircraft states, assessments, alerts, users, notes, cases, runs, and audit information |

## 3.6 Data Requirements

| Data entity | Key information | Integrity and use |
|---|---|---|
| Aircraft state | ICAO24, callsign, squawk, latitude/longitude, altitude, velocity, heading, vertical rate, on-ground flag, received time, source, quality and synthetic provenance | Supports current display and history; ingestion identifier is unique when present; indexed by aircraft and time |
| Aircraft assessment | State reference, aircraft address, risk score when available, rule coverage, status, signals, detector version, assessed time | Keeps assessment distinct from the original report and supports detector-version tracing |
| Alert | Aircraft/state reference, rule flags, available ensemble/autoencoder scores, combined score, reason, explanation, detection time, synthetic provenance, acknowledgement/status | Supports triage and status tracking; references the triggering state record |
| Alert transition | Alert reference, previous/new state, actor/context, creation time | Preserves alert status history |
| User and audit log | Email, password hash, role, action, target, time, request context | Supports authentication, authorization, and accountability |
| Watchlist and analyst note | User, aircraft or target reference, priority/content, author, creation time | Supports continuing review and analyst annotations |
| Event case and review | Candidate/case details, status, reviewer decision, reason and timestamps | Records analyst disposition separately from automated candidate generation |
| Model/evidence replay run | Model/run metadata or replay input/configuration/result hashes, provenance, time | Supports reproducibility and prevents replay results from being confused with live observations |

The database shall retain units and timestamps consistently with the application’s schemas. API responses shall use validated Pydantic schemas. State values that are absent from the provider shall not be fabricated for display or detector input. Derived fields and replay data shall remain identifiable as derived or synthetic. Retention policies determine how long high-volume aircraft-state records remain available; history endpoints can return only retained records.

## 3.7 Non-Functional Requirements

| ID | Quality attribute | Requirement |
|---|---|---|
| NFR-01 | Performance | Aircraft, alert, and detail endpoints shall use bounded query parameters and indexed access paths so response work is limited to the requested region, aircraft, or time window. The application shall avoid making browser rendering depend on a complete unbounded history query. |
| NFR-02 | Responsiveness | Live updates shall be delivered through the Redis Pub/Sub and WebSocket path when the services are healthy. When the path is interrupted, the client shall show connection/feed status and be able to refresh through REST endpoints. |
| NFR-03 | Availability | API, database, Redis, provider, and worker failures shall be distinguishable through health/status information. Failure of an optional model shall not be represented as a model pass. |
| NFR-04 | Data integrity | Database constraints, foreign keys, unique ingestion identifiers, schema validation, and UTC-aware timestamps shall protect record consistency and traceability. |
| NFR-05 | Security | Passwords shall be hashed; authenticated endpoints shall validate signed tokens and role permissions. Production configuration shall use non-default secrets and non-local database/Redis endpoints. |
| NFR-06 | Privacy | Provider credentials and signing keys shall be supplied through deployment configuration and excluded from source control. Logs shall avoid recording secrets or full credentials. |
| NFR-07 | Auditability | Alert, case, user, and model/replay records shall preserve the identifiers and timestamps needed to reconstruct relevant application actions and results. |
| NFR-08 | Maintainability | Backend routes, ingestion, detection, data models, and frontend views shall remain modular so changes to a provider or detector do not require replacing the entire application. |
| NFR-09 | Portability | Docker Compose shall provide a reproducible local multi-service deployment. Backend and frontend shall also support their documented local development commands. |
| NFR-10 | Usability | The interface shall use explicit labels for stale, unavailable, insufficient, and assessed data; it shall not rely on color alone to communicate alert or source state. |
| NFR-11 | Scalability | Ingestion and detection shall be decoupled through Redis Streams so worker capacity can be adjusted independently of the API process, subject to database and provider limits. |
| NFR-12 | Safety of interpretation | The product shall present detector output as decision-support evidence and shall not label a telemetry anomaly as confirmed spoofing or flight-safety status without independent substantiation. |

## 3.8 Platform and Deployment Requirements

The following versions represent the project’s documented software baseline. A production deployment may use newer compatible versions after verification. Docker Compose is the simplest way to start the database, Redis, API, detection worker, and frontend together.

| Layer | Software requirement | Purpose |
|---|---|---|
| Backend runtime | Python 3.11 or later in the supported 3.11 series | Runs FastAPI, ingestion, worker, schemas, and detector code |
| API framework | FastAPI 0.111 or compatible; Uvicorn ASGI server | REST endpoints, authentication dependencies, and WebSocket service |
| Backend data/model libraries | SQLAlchemy 2, asyncpg, Pydantic 2, NumPy, SciPy, scikit-learn, PyTorch; SHAP for available explanations | Database access, validation, feature processing, model inference, and explanations |
| Database | PostgreSQL 15 or later | Durable relational storage and JSONB/array fields used by application records |
| Queue/cache | Redis 7 or later | Stream queue and Pub/Sub update transport |
| Frontend runtime | Node.js 18 or later and npm 9 or compatible | Build and serve the React/TypeScript client |
| Frontend libraries | React 18, TypeScript 5, Vite 5, CesiumJS/Resium, Leaflet, Zustand | Dashboard, map/globe views, state management, and build tooling |
| Container platform | Docker Engine and Docker Compose (optional but supported) | Starts the multi-service local deployment consistently |
| Browser | Current Chromium, Firefox, or Edge with JavaScript and WebGL enabled | Runs map and globe interface |

The minimum runtime resources depend on the number of aircraft returned by the provider, polling interval, retention window, and whether model inference is enabled. PostgreSQL and Redis need persistent/configured service endpoints for shared deployment. A GPU is not a stated requirement for the CPU-capable inference path. OpenSky client credentials are optional for development access but affect provider quotas. Production configuration shall override development database passwords, signing secrets, and local service addresses.

## 3.9 Security and Operational Constraints

The backend shall enforce access control for privileged operations, including administration, analyst disposition, watchlist and note changes, and protected investigation functions. Authentication tokens have a configured expiry; the current setting defaults to 30 minutes. API rate limiting defaults to 100 requests per minute per configured limiter policy. CORS origins are configurable and should be narrowed to the deployed frontend origin in production. The production configuration validator rejects local database/Redis URLs and the default signing key.

The system depends on upstream provider availability, response quotas, geographic receiver coverage, and the fields returned by the provider. A missing observation is not equivalent to a verified absence of aircraft. A model result depends on feature availability, model artifacts, and settings. ADSB.lol corroboration is optional and disabled by default. The application does not process raw RF samples or independently authenticate an aircraft through a calibrated receiver network. These constraints govern the wording and interpretation of all user-facing results.

## 3.10 Principal Use Cases

| Use case | Primary actor | Main interaction | Result |
|---|---|---|---|
| UC-01 Explore current airspace | Viewer or analyst | Open the map, review source condition, search/select an aircraft | Current provider observations and available details are displayed |
| UC-02 Review aircraft history | Viewer or analyst | Open an aircraft, inspect retained history, select a time interval or playback | Stored observations are shown in their available time order |
| UC-03 Investigate an alert | Analyst | Open alert, inspect triggering state and detector evidence, update status, add note | Review action and associated records are persisted |
| UC-04 Review an airspace candidate | Analyst | Open candidate, inspect linked alerts/positions/times, create or update case | Candidate is separated from analyst-confirmed case disposition |
| UC-05 Run controlled replay | Analyst/researcher | Select supported replay input and configuration, run analysis | Result is stored with replay provenance and kept outside live telemetry |
| UC-06 Export investigation report | Analyst | Request report for an aircraft with available records | PDF dossier is returned with the evidence available at request time |
| UC-07 Administer accounts | Administrator | Create/remove users or inspect audit activity | Access administration is applied and recorded |

## 3.11 Acceptance Criteria

The system satisfies this specification when a configured deployment can retrieve and normalize provider observations; persist and query aircraft states with source and time; show current aircraft, history, and alert detail through the frontend; evaluate eligible deterministic checks; represent missing evidence and unavailable services distinctly; enforce authentication and role checks on protected operations; and retain authorized analyst actions. Optional ML, external corroboration, replay, and report functions are accepted only when their configuration and dependencies are available. Model-performance claims require a separately documented labeled evaluation and are not established solely by a running dashboard or successful replay.
