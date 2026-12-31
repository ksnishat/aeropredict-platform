# AeroPredict: GenAI-Powered Predictive Maintenance Platform

![GitHub Repo stars](https://img.shields.io/github/stars/ksnishat/aeropredict-platform?style=social)
![GitHub last commit](https://img.shields.io/github/last-commit/ksnishat/aeropredict-platform)
![Python](https://img.shields.io/badge/Python-3.10-00599C?style=flat&logo=python&logoColor=white)
![PyTorch](https://img.shields.io/badge/PyTorch-1.13-EE4C2C?style=flat&logo=pytorch&logoColor=white)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat&logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Frontend-Streamlit-FF4B4B?style=flat&logo=streamlit&logoColor=white)
![MLflow](https://img.shields.io/badge/MLflow-Tracking-0194E2?style=flat&logo=mlflow&logoColor=white)
![Airflow](https://img.shields.io/badge/Apache_Airflow-017CEE?style=flat&logo=apacheairflow&logoColor=white)
![Ollama](https://img.shields.io/badge/Ollama-Llama3.2-FF6B35?style=flat)
![Prometheus](https://img.shields.io/badge/Prometheus-Monitoring-EB5151?style=flat&logo=prometheus)
![Grafana](https://img.shields.io/badge/Grafana-Dashboard-F46800?style=flat&logo=grafana)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat&logo=docker&logoColor=white)
![Kubernetes](https://img.shields.io/badge/K8s-Deployment-326CE5?style=flat&logo=kubernetes)
![Helm](https://img.shields.io/badge/Helm-Charts-0F1689?style=flat&logo=helm)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![OS: Linux](https://img.shields.io/badge/OS-Linux-2F2F2F?style=flat)

**AeroPredict** is a production-shaped MLOps platform designed to predict the Remaining Useful Life (RUL) of aircraft turbofan engines. It integrates a PyTorch LSTM network for time-series forecasting with a GenAI diagnostics module (a local LLM via Ollama, model configurable) that generates maintenance recommendations.

The system is built on the NASA C-MAPSS dataset and orchestrates the entire lifecycle—from data ingestion to technician reporting—using Apache Airflow, MLflow, and Docker.

---

**At a glance** — C-MAPSS FD001 benchmark RMSE **14.87** cycles (100 engines) · all-window MAE **9.77** · 264 unit tests · 16 CI jobs · LSTM + ChromaDB RAG + local LLM

### What it does

- **Deep Learning Forecasting:** A custom LSTM (Long Short-Term Memory) network trained on multivariate C-MAPSS sensor trajectories to predict RUL using an asymmetric safety-first loss (MSE with a higher penalty for late/under-estimated predictions), with fallback baseline when model is unavailable.
- **GenAI Diagnostics (RAG):** A ChromaDB vector index over a turbofan maintenance reference, retrieved per prediction and passed to a local LLM (via Ollama) to generate maintenance recommendations. The API includes a deterministic template fallback when the LLM is unavailable.
- **Automated Pipelines:** Apache Airflow DAGs manage the end-to-end workflow: Ingestion → Preprocessing → Training → Evaluation → Deployment.
- **Technician Dashboard:** A Streamlit interface connected to a FastAPI backend allows engineers to upload sensor logs and view instant predictions and AI-generated repair advice.
- **Full Observability:** Prometheus and Grafana monitor system health, container metrics, and inference latency in real-time.
- **Production Ready:** Kubernetes and Helm charts for scalable deployment on any cloud infrastructure.
- **CI/CD Pipeline:** GitHub Actions for automated testing, building, and deployment.

### Architecture

The system follows a microservices architecture orchestrated by Docker Compose and deployable to Kubernetes.

```mermaid
flowchart LR
    CMAPSS["NASA C-MAPSS<br/>sensor trajectories"] --> DAG["Airflow DAG<br/>weekly retrain"]
    DAG --> LSTM["LSTM<br/>PyTorch Lightning"]
    LSTM --> MLflow["MLflow<br/>runs + metrics"]
    MLflow --> MinIO["MinIO<br/>artifacts"]
    MLflow --> API["FastAPI<br/>/predict"]
    KB["Maintenance reference<br/>knowledge_base/*.txt"] --> RAG["RAG engine<br/>ChromaDB + LLM"]
    API --> RAG
    RAG --> EVAL["rag_eval.py<br/>recall@k, MRR"]
    EVAL --> CI["CI gate<br/>recall@4 >= 0.8"]
    API --> Prom["Prometheus"]
    Prom --> Graf["Grafana"]
    CI --> IMG["Docker image<br/>build + serve"]

    classDef data fill:#e3f2fd,stroke:#1565c0,stroke-width:1px,color:#0d47a1
    classDef train fill:#fff3e0,stroke:#e65100,stroke-width:1px,color:#bf360c
    classDef track fill:#f3e5f5,stroke:#6a1b9a,stroke-width:1px,color:#4a148c
    classDef serve fill:#e8f5e9,stroke:#2e7d32,stroke-width:1px,color:#1b5e20
    classDef observe fill:#eceff1,stroke:#37474f,stroke-width:1px,color:#263238
    classDef gate fill:#fffde7,stroke:#f9a825,stroke-width:1px,color:#f57f17

    class CMAPSS,KB data
    class DAG,LSTM train
    class MLflow,MinIO track
    class API,RAG serve
    class Prom,Graf observe
    class EVAL,CI,IMG gate
```
The LLM call is the slow part — roughly 50 seconds on CPU. It runs in a worker
thread so it cannot stall the event loop, which is what keeps `/` responsive
while a report is generating.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant R as ChromaDB
    participant L as Ollama

    C->>A: POST /predict (sensor CSV)
    A->>A: scale + window to (1, 50, 21)
    A->>A: LSTM forward pass
    alt async_report=false (sync report)
        A->>R: retrieve(query, k=4)
        R-->>A: 4 passages + scores
        A->>L: prompt(context, rul, band)
        Note over A,L: asyncio.to_thread — event loop stays free
        L-->>A: report text
    else LLM unavailable
        A->>A: template fallback
    end
    A-->>C: rul, risk_level, report, source
```

### Verified results

These numbers were reproduced from the code in this repository on a local
NVIDIA RTX 3050 Ti (4 GB). Follow [Quickstart](#quickstart) to reproduce them.

| Metric | Value | How it was measured |
|--------|-------|---------------------|
| Dataset | NASA C-MAPSS FD001 | 100 engines, 20,631 raw cycles |
| Training windows | 15,631 | 50-timestep windows built **per engine** |
| Features | 21 | C-MAPSS sensor channels (settings excluded) |
| Model | 2-layer LSTM (hidden 50) | 35,051 parameters |
| Loss | Asymmetric MSE (`late_penalty=5.0`) | Penalises late (under-estimated) RUL more |
| RUL target | `min(RUL, 125)` | Piecewise-linear cap (see below) |
| Best validation loss | ~280 | 60 epochs, early stopping |
| **Benchmark RMSE** | **14.87 cycles** | One prediction per engine at its last cycle, all 100 engines; true RUL capped at 125 (15.62 uncapped) |
| Benchmark MAE | 11.02 cycles | Same protocol |
| NASA score | 462 | Same protocol; late predictions penalised more |
| Test MAE (all windows) | 9.77 cycles | Every sliding window, 8,162 windows |
| Test RMSE (all windows) | 14.27 cycles | Same windows |
| Test MAPE (all windows) | 13.04% | Same windows |

**Compare the benchmark rows with published work.** Published FD001 results
score one prediction per engine at its last observed cycle, which is what the
benchmark rows do. The all-window numbers average over every 50-cycle window,
skip the 7 test engines shorter than 50 cycles, and never score an engine's
final window, so they are not comparable with papers. Single-LSTM papers report
FD001 RMSE of roughly 13–16; this model's 14.87 sits in that range.

The committed weights (`models/lstm_best.pt`, tracked since 12 Nov 2026) come
from a later training run than the earlier one that
first reported MAE 9.51 / RMSE 13.58.
All numbers above were measured on the committed file. Evaluate them yourself:

```bash
python -c "
import sys; sys.path.insert(0, 'src')
from evaluate_model import evaluate_model
evaluate_model(
    test_data_path='CMAPSSData/test_FD001.txt',
    rul_file='CMAPSSData/RUL_FD001.txt',
)
"
```
The model originally predicted a near-constant RUL. Three independent defects
compounded; all three are now fixed and covered by regression tests.

**1. Uncapped training target caused mean-collapse.** 39% of FD001 samples have
RUL > 125, and those early cycles are indistinguishable from one another. Under
MSE the optimal prediction for that mass is the mean, so the network learned to
ignore its input. Verified on the old checkpoint: it returned `118.155` for
every input, and outputs varied by only **3.8 cycles** across 5×-scaled inputs.
The target is now capped at 125 (the standard C-MAPSS treatment, configurable
via `rul_cap`). Output spread after the fix is **101.9 cycles**.

**2. The test target was fabricated.** A test engine's trajectory is truncated
before failure, so `max_cycle - cycle` is *not* its RUL — it always yields 0 at
the final observed cycle, while the true value averages 75.5 cycles. Evaluation
now requires the matching `RUL_FDxxx.txt` and anchors the target there.

**3. Serving z-scored the upload while training MinMax-scaled it.** The API fed
the model out-of-distribution inputs. Training now persists the fitted scaler
(`models/scaler.joblib`) and serving reuses it via a shared
`preprocess_for_inference()` helper.

Fixing all three took test MAE from **53.70 → 9.51 cycles (5.6×)** for the model at
the time. The committed weights, from a later run, score 9.77 on the same windows.
The LSTM is a single model with no ensembling or uncertainty quantification.
The strongest published FD001 results reach a benchmark RMSE of roughly 11–12
cycles using CNN, attention or ensemble architectures, so there is still headroom. The next
tracked step is replacing the LSTM with a temporal-convolution or small
Transformer encoder. This is documented rather than hidden so the metrics above
are not overstated.

### Explainability — which sensors drive RUL

The LSTM is not a black box. `src/explain_model.py` runs **Captum Integrated
Gradients** over a sample of training windows to attribute the RUL prediction
back to the 21 sensor channels, with Saliency and GradientShap as cross-checks.
Attribution is computed in scaled space and summed over the 50-cycle time axis.

```bash
python src/explain_model.py --n-windows 512 --device cpu
# -> docs/attribution/sensor_attribution.md + .csv
```

Top sensors (IG share, stable across 128–512 windows and across all three
methods): **s11 (10.3%)**, **s4 (9.8%)**, **s15 (8.9%)**, **s12 (8.7%)**,
**s2 (7.7%)**, **s7 (7.5%)**. The six sensors at **0.00%** (s1, s5, s10, s16,
s18, s19) are exactly the channels that are constant in FD001 — a built-in
sanity check that the attributor does not invent importance for dead inputs,
locked in by `tests/test_explain_model.py`.

Using the canonical C-MAPSS sensor meanings (Saxena, Goebel, Simon & Eklund
2008, Table 2), the top channels are **s11 = Ps30** (HPC-outlet static pressure),
**s4 = T50** (LPT-outlet total temperature), **s15 = BPR** (bypass ratio),
**s12 = phi** (fuel flow / Ps30), **s2 = T24** (LPC-outlet total temperature),
and **s7 = P30** (HPC-outlet total pressure). These are the pressure, temperature
and bypass-ratio channels expected to move as an HPT/HPC degrades — consistent
with FD001's single (sea-level) operating condition and HPC fault mode. Sensor
names are recorded alongside the scores in `docs/attribution/`.

### RAG, measured

The maintenance report is retrieved from a ChromaDB index over a turbofan
reference and written by a local LLM. Retrieval quality is scored against a
labelled question set rather than assumed:

| Metric | Value |
|---|---|
| `recall@4` | **1.000** (10 cases) |
| MRR | 0.925 |
| `hit@1` | 0.900 |

CI gates on `recall@4 >= 0.8`. The full methodology, the two findings it
produced, and the harness itself are in
[docs/OPERATIONS.md § Measuring retrieval quality](./docs/OPERATIONS.md).


### Quickstart

```bash
uv sync --extra dev                 # uv.lock is the install source
uv run python -m src.train_model    # train the LSTM
uv run uvicorn src.api:app --port 8000
curl -X POST http://localhost:8000/predict \
     -H "X-API-Key: demo-secret-key" \
     -F "file=@engine_FD001.txt"     # last 50 cycles of one engine
```

Setup detail, dataset download, configuration and troubleshooting:
**[docs/OPERATIONS.md](./docs/OPERATIONS.md)**.

### Stack

| Service | Port | | Service | Port |
|---|---|---|---|---|
| FastAPI | 8000 | | Prometheus | 9090 |
| Streamlit UI | 8501 | | Grafana | 3001 |
| MLflow | 5001 | | Airflow | 8081 |
| MinIO | 9000 | | TLS proxy | 8443 |


Run this project alone with `./run_stack.sh` (API, MLflow, MinIO, Prometheus, Grafana). Dashboard: `streamlit run src/app.py` (port 8501). Airflow and the Postgres feature store run through `docker compose`. The four-project orchestrator used during development is kept in the author's workspace and is not part of this repository.

### API

All endpoints except `/` and `/metrics` require `X-API-Key`. Full payloads and
error codes: [docs/OPERATIONS.md](./docs/OPERATIONS.md).

| Method | Path | Limit | Purpose |
|--------|------|-------|---------|
| `GET` | `/` | none | Health: `model_loaded`, `rag_available`, `auth_enabled` |
| `POST` | `/predict` | 60/min | Sensor CSV in, RUL + risk band out |
| `GET` | `/predict/live/{engine_id}` | 60/min | RUL from the streaming feature store; 503 when the engine has no live window |
| `GET` | `/reports/{id}` | 120/min | Poll a report started with `?async_report=true` |
| `GET` | `/drift` | 30/min | Population Stability Index vs training baseline |
| `POST` | `/admin/reload-model` | 5/min | Reload the checkpoint without a restart |
| `GET` | `/metrics` | none | Prometheus exposition |

### Streaming

The batch endpoint requires 50 cycles of CSV. An operating engine emits readings
continuously, so there is a second path:

```
producer  -> Kafka (KRaft, :9092) -> consumer -> Redis (:6379) -> GET /predict/live/{id}
```

```bash
# Replay 60 cycles of engine 1 at 200 msg/s, then build the window
python -m src.streaming_cli produce --engine 1 --limit 60 --rate 200 &
python -m src.streaming_cli consume --max-messages 60
python -m src.streaming_cli stats

curl -H "X-API-Key: demo-secret-key" localhost:8000/predict/live/1
```

**The property that matters:** the streaming path computes identical features to
the batch path for the same input. `tests/test_streaming.py::TestBatchParity`
asserts this against `preprocess_for_inference` rather than against a
hand-written expectation, because a divergence here is silent — the model still
returns a number, it is just wrong. Verified end to end: engine 1, cycles 11–60
returns **RUL 123** from both `POST /predict` and `GET /predict/live/1`.

Redis stores the **raw** window, not a scaled tensor, so a scaler update cannot
leave cached windows inconsistent. Every key carries a TTL: a stale window is
worse than no window, because it would serve a prediction for an engine that
stopped reporting.

### Security

| Control | Implementation |
|---|---|
| Auth | `X-API-Key` via `secrets.compare_digest` (constant-time) |
| TLS | nginx reverse proxy, TLSv1.2/1.3, `server_tokens off` |
| Upload limits | `Content-Length` rejected before the body is read |
| Rate limits | Per-endpoint, configurable, 429 on breach |

**Shared platform modules:** `auth.py`, `ratelimit.py`, `uploads.py`, `versioning.py`, and `retry.py` follow the same standardized contract across all four portfolio repositories so each repo runs standalone without an internal package registry.

**Not in place:** RBAC, a secret manager, multi-node HA, a soak test. The
systems are *production-shaped*, not production-grade.

### Tests and CI

| | |
|---|---|
| Unit tests | **264** (8 integration tests run against the live stack) |
| CI jobs | **16**: 3.10 + 3.11 matrix (`test`), `security`, `shell`, `yaml`, `docs`, `terraform`, `rag-eval`, `rag-generation-eval`, `streaming`, `readme-counts`, `serve-image`, `helm-deploy`, `ci`, `image`, `audit`, `lockfile` |

## Recent fixes

- **RAG fault-report grounding (`src/rag_inference.py`, `knowledge_base/turbofan_maintenance.txt`):** Excluded Section 8 (ML-model limitations such as `8.1 MEAN COLLAPSE`) from operational `generate_report()` retrieval so small local LLMs cannot mistake training notes for engine faults; kept Section 8 in the index so `rag_eval.py` remains 10/10 (`recall@4 = 1.000`, `MRR = 0.925`, `hit@1 = 0.900`). Tightened `PROMPT_TEMPLATE` to eliminate verbatim KB header echoes and fixed a line-break typo in Section 6 (`Step 3` / `Step 4`).
- **Regression test (`tests/test_rag_report.py`):** Added `test_generate_report_excludes_section_8_model_limitations` (unit suite now **264** passed + **8** live integration tests).
- **Lint (`src/api.py`):** Moved `logger = logging.getLogger(__name__)` below module imports and marked intentional `sys.path`-dependent imports with `# noqa: E402`, clearing all 11 `ruff` `E402` errors.
- **Docs alignment:** Updated `generate_report` → `async_report` in the sequence diagram, aligned CI table to all **16** jobs, updated `MRR`/`hit@1`, clarified `rag_generation_eval.py`'s CI scope, and documented shared platform modules.

## Roadmap

1. **Run and gate live generation faithfulness.** The deterministic token-support
   harness (`src/rag_generation_eval.py`) and its CI unit tests
   (`rag-generation-eval`) exist; next step is running it against a stronger
   pulled model (e.g., `llama3.2` 3B+) and logging scores to MLflow on release.
2. **Serve from the lock file.** `Dockerfile.serve` still installs
   `requirements-serve.txt`, a second source of truth beside `uv.lock`. Generate
   it from the lock so the image and the tested environment cannot diverge.
3. **Run the retraining DAG end to end.** The Airflow DAG is written and its
   tasks are unit-tested, but no scheduled run has been executed in this
   workspace. Trigger one and link the MLflow run it produces.
4. **Beat the LSTM.** Replace it with a temporal-convolution or small
   Transformer encoder, the next step the model's own limitations section names,
   and keep the same test split and harness so the comparison is like-for-like.

---

**Author** — Khaled Saifullah · [GitHub](https://github.com/ksnishat)
