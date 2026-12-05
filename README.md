# AirGuard

**Real-time ADS-B telemetry monitoring, anomaly assessment, and investigation.**

AirGuard ingests aircraft state vectors from the OpenSky Network, evaluates available observations for data-quality and flight-motion anomalies, and presents the resulting evidence in a live operations dashboard. The project combines deterministic kinematic checks with optional machine-learning research models, persistent event review, and a Redis-backed streaming pipeline.

> AirGuard is an academic research and engineering project. It is not a certified air traffic control, navigation, or aviation safety system. An anomaly flag is an investigation lead, not proof of spoofing or malicious intent.

## What it does

- Ingests aircraft state vectors from OpenSky, with optional OAuth2 credentials and provider health reporting.
- Checks available telemetry for position discontinuities, duplicate ICAO observations, unusual climb rates, ground/air inconsistencies, and trajectory turns.
- Runs a Redis Streams worker pipeline and broadcasts live aircraft updates to the web dashboard over WebSockets.
- Provides 2D radar and 3D globe views, aircraft details, alert triage, watchlists, notes, and historical investigation tools.
- Supports evidence replay and comparison, telemetry-integrity review, explainable alert details, and PDF investigation reports.
- Stores aircraft states, assessments, alerts, and investigation data in PostgreSQL; exposes operational metrics and tracing integrations.

## Machine learning and AI

AirGuard is a model-assisted monitoring system. The running application does not integrate autonomous conversational AI agents or an LLM; its AI functionality comes from the following detection components:

| Component | Implementation | Role |
|---|---|---|
| Kinematic rules | Python rule checks | Flags observations that conflict with configured motion and telemetry constraints. |
| Supervised ensemble | Scikit-learn soft-voting Random Forest and Gradient Boosting classifiers | Produces an anomaly score when the model artifact is available and live ML is enabled. |
| Reconstruction model | PyTorch autoencoder (4 → 8 → 3 → 8 → 4) | Scores reconstruction error over a rolling window of kinematic features when weights are available. |
| Feature explanations | SHAP TreeExplainer for the Random Forest estimator | Shows feature contributions for an ensemble result when explanations are available. |
| Trust and risk aggregation | Rule/model evidence fusion and temporal scoring | Summarizes available evidence; unavailable evidence is kept distinct from a passing check. |

Live ML is **off by default** (`ENABLE_LIVE_ML=false`). The repository's model training scripts generate synthetic examples. Their outputs support development and software-path evaluation; they do not establish real-world accuracy, calibration, or performance on live aircraft. AirGuard does not claim to prove aircraft identity, GNSS integrity, or receiver-based multilateration.

## Architecture

```mermaid
flowchart LR
    OS[OpenSky state vectors] --> ING[FastAPI ingestion and validation]
    ING --> RS[Redis Streams]
    RS --> WK[Detection worker]
    WK --> RULE[Kinematic rules]
    WK --> ML[Optional PyTorch and scikit-learn models]
    RULE --> DB[(PostgreSQL)]
    ML --> DB
    DB --> API[FastAPI REST API]
    RS --> WS[WebSocket updates]
    API --> UI[React and TypeScript dashboard]
    WS --> UI
```

The stack is built with Python 3.11, FastAPI, SQLAlchemy, Alembic, PostgreSQL, Redis, PyTorch, scikit-learn, SHAP, React, TypeScript, Vite, CesiumJS, and Docker Compose. Prometheus and Grafana provide metrics dashboards; Jaeger is included for tracing.

## Run with Docker Compose

### Requirements

- Docker Desktop or Docker Engine with the Compose plugin
- An OpenSky account only if you want to configure authenticated API access; without credentials, the public feed may have lower rate limits

### Start

```bash
git clone https://github.com/Surabin123/AirGuard.git
cd AirGuard
```

Copy the example environment file and edit it if needed:

```powershell
Copy-Item .env.example .env
```

On macOS or Linux, use `cp .env.example .env` instead. Then build and start the stack:

```bash
docker compose --env-file .env -f docker/docker-compose.yml up --build
```

On first startup, the API container applies database migrations. Open:

| Service | Local URL |
|---|---|
| AirGuard dashboard | <http://localhost:5173> |
| API documentation | <http://localhost:8001/docs> |
| API health | <http://localhost:8001/health> |
| Prometheus metrics | <http://localhost:8001/metrics> |

The default Compose project is named **airguard** and starts five core services: PostgreSQL, Redis, API, detection worker, and frontend. The older default project name `docker` came from the directory name and could mix containers from different AirGuard checkouts. This stack uses the `airguard_pgdata` volume. An older `docker_pgdata` volume is never reused automatically; back up and migrate any records from it deliberately before using them with this schema.

Prometheus, Grafana, and Jaeger are optional. To start them as well, add `--profile observability` before `up`. Grafana then opens at <http://localhost:3000> and Jaeger at <http://localhost:16686>. The separate production Compose file uses the name `airguard-prod`.

GitHub Actions checks source and builds assets; it does not deploy a public website. The dashboard URL above works only while this local Compose stack is running. A public URL requires a separate hosting destination and deployment configuration.

Stop the services with `Ctrl+C`. To stop and remove the containers while retaining the database volume, run:

```bash
docker compose --env-file .env -f docker/docker-compose.yml down
```

To remove the persisted local database as well, use `docker compose ... down -v` with the same file arguments.

## Configuration

The root `.env.example` is the starting point for Docker Compose. Important settings include:

| Variable | Purpose |
|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Local PostgreSQL credentials. Change the example password before exposing services beyond your machine. |
| `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET` | Optional OpenSky OAuth2 credentials. |
| `ENABLE_ADSBLOL_CORROBORATION` | Enables optional, on-demand position comparison with ADSB.lol. |
| `EVALUATION_REVIEWER_PUBLIC_KEYS` | Optional public keys for externally signed evaluation labels. |

Do not commit `.env` files, tokens, private keys, or production credentials. Keep real secrets in your local environment or a secrets manager.

## Local development

Docker Compose is the simplest way to run all services. For an editable frontend/backend workflow, install Python 3.11+, Node.js 22+, PostgreSQL 15+, and Redis 7+, configure the backend environment, then:

```powershell
# From the repository root (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item backend\.env.example backend\.env
```

The backend example is for local development only; replace its development `SECRET_KEY` before using the application outside a private local environment. Configure database and Redis URLs for your local services in `backend/.env`, then start the backend and worker in separate terminals:

```powershell
Set-Location backend
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
```

```powershell
Set-Location backend
python -m app.worker
```

Start the frontend from another terminal:

```powershell
Set-Location frontend
npm ci
npm run dev
```

On Windows, `run_dev.ps1` is also provided as a convenience launcher for the local stack. Review its prerequisites and configuration before use.

## Repository layout

```text
backend/       FastAPI service, ingestion, detection, workers, migrations, tests
frontend/      React/TypeScript dashboard and frontend tests
docker/        Development and production Compose files, Dockerfiles, Nginx, monitoring config
kubernetes/    Kubernetes deployment manifests
docs/          Architecture, data provenance, model card, limitations, and research notes
diagrams/      System and data-model diagrams
scripts/       Development, training, evaluation, and verification scripts
tests/         Project-level tests
```

## Development checks

The GitHub Actions workflow runs backend Ruff and Black checks, the backend pytest suite with a coverage threshold, frontend ESLint and TypeScript checks, and a frontend production build. To run the relevant checks locally, use the commands in `.github/workflows/ci.yml` and the project Makefile. Test results depend on environment configuration and service availability.

## Research notes and limitations

See [the model card](docs/MODEL_CARD.md), [system limitations](docs/AIRGUARD_LIMITATIONS.md), [data provenance](docs/AIRGUARD_DATA_PROVENANCE.md), and [architecture overview](docs/AIRGUARD_ARCHITECTURE.md) for details on input availability, missing evidence, synthetic training data, and interpretation boundaries. The API and user interface intentionally distinguish unavailable checks from passing checks.

## License

No license file is currently included. Contact the project owner before reusing or redistributing this code.
