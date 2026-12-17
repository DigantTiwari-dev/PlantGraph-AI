# PlantGraph AI

**Industrial Intelligence through Connected Knowledge Graphs — Built with Relate Embedded Graph Database, LangGraph, FastAPI, Google Gemini, React Flow & Three.js**

> Created for the **Relate by Neo4j Hackathon** (`relate` topic).
>
> **Live Demo:** https://plantgraph-ai.onrender.com — *Register any new account to open your isolated workspace, then click **Load Demo Dataset** on the Dashboard (or run **Judge Mode**).*

---

## Table of Contents

1. [Project Title & Introduction](#1-project-title--introduction)
2. [Project Vision](#2-project-vision)
3. [Problem Statement](#3-problem-statement)
4. [Solution Overview](#4-solution-overview)
5. [Key Features](#5-key-features)
6. [System Architecture](#6-system-architecture)
7. [Technology Stack](#7-technology-stack)
8. [How Relate is Used as the Industrial Knowledge Graph](#8-how-relate-is-used-as-the-industrial-knowledge-graph)
9. [Document Ingestion Workflow](#9-document-ingestion-workflow)
10. [Engineering Document Classification](#10-engineering-document-classification)
11. [P&ID Computer Vision Workflow](#11-pid-computer-vision-workflow)
12. [OCR Requirements & Optional Installation](#12-ocr-requirements--optional-installation)
13. [Human Review & Uncertainty Handling](#13-human-review--uncertainty-handling)
14. [AI Assistant & Gemini Integration](#14-ai-assistant--gemini-integration)
15. [LangGraph Tool Orchestration](#15-langgraph-tool-orchestration)
16. [Multi-User Team Workspaces](#16-multi-user-team-workspaces)
17. [RBAC Roles & Permissions](#17-rbac-roles--permissions)
18. [Streaming Telemetry Architecture](#18-streaming-telemetry-architecture)
19. [Anomaly Detection & Alerting](#19-anomaly-detection--alerting)
20. [Data & Records Manager](#20-data--records-manager)
21. [Batch Upload & Background Processing](#21-batch-upload--background-processing)
22. [Installation Prerequisites](#22-installation-prerequisites)
23. [Backend Setup](#23-backend-setup)
24. [Frontend Setup](#24-frontend-setup)
25. [Environment Variables](#25-environment-variables)
26. [Database & Relate Persistence](#26-database--relate-persistence)
27. [How to Run the Application](#27-how-to-run-the-application)
28. [Testing Instructions](#28-testing-instructions)
29. [Example Industrial Questions](#29-example-industrial-questions)
30. [Demo Workflow](#30-demo-workflow)
31. [Security & Privacy](#31-security--privacy)
32. [Known Limitations](#32-known-limitations)
33. [Future Roadmap](#33-future-roadmap)
34. [Feature Verification & Status Matrix](#34-feature-verification--status-matrix)
35. [Repository Structure & License](#35-repository-structure--license)

---

## 1. Project Title & Introduction

**PlantGraph AI** converts disconnected plant engineering artifacts—Piping and Instrumentation Diagrams (P&IDs), Process Flow Diagrams (PFDs), equipment datasheets, line lists, HAZOP studies, Standard Operating Procedures (SOPs), inspection reports, maintenance logs, and industrial sensor telemetry—into an auditable, workspace-isolated knowledge graph powered by **Relate by Neo4j** (`relate-db`).

Engineers interact with the platform through an interactive dual **2D / 3D Knowledge Graph Explorer**, an **AI Batch Review & Approval** pipeline, a **Telemetry & Anomaly Monitoring** console, a **Team & RBAC Workspace Manager**, a **Data & Records Manager** with live dependency impact analysis, and an evidence-backed **LangGraph + Gemini AI Assistant**.

---

## 2. Project Vision

**Core positioning:** *Industrial Intelligence through Connected Knowledge Graphs.*

Modern plants across chemical processing, oil & gas, pharmaceuticals, power generation, and manufacturing suffer when critical safety, maintenance, connectivity, and sensor signals live in siloed PDFs and spreadsheets. PlantGraph AI bridges engineering drawings, operational history, and live telemetry inside an embedded graph so engineers can trace upstream/downstream failure impacts in seconds while enforcing human-in-the-loop (HITL) verification before facts enter the production graph.

---

## 3. Problem Statement

Conventional RAG chatbots and relational SQL tables fall short for industrial engineering workflows:
- **Disconnected Topology**: Vector chunks lose multi-hop physical connectivity (`Tank T-101 -> Line L-101 -> Pump P-101 -> Filter F-101 -> Valve V-101`).
- **Silent Hallucination Risk**: Drawing crossings in CAD/P&ID sheets get mistaken for tees, and unverified LLM guesses cannot safely be treated as plant ground truth.
- **Scale & Auditability**: Real plants upload hundreds or thousands of documents requiring persistent background processing, cross-document conflict checks, RBAC sign-off, and non-destructive deletion impact analysis.

---

## 4. Solution Overview

PlantGraph AI pairs **Relate embedded graph persistence** (`./data/plantgraph.rl`) with **deterministic safety guardrails**:
1. **Modular Classification & Extraction** extracts tags, versioned specs, hazards, safeguards, and P&ID polyline/OCR evidence.
2. **Human-in-the-Loop (HITL) Staging & AI Batch Review** blocks ambiguous P&ID junctions, low-confidence OCR edges, and specification conflicts until explicitly approved by a `Reviewer` or `Admin`.
3. **Read-Only Cypher & LangGraph Orchestration** powers natural-language reasoning using verified Relate traversals (`*1..3`, `shortestPath`), SQLite conversation checkpoints, Relate `AgentMemory` recall, and SQLite time-series telemetry tools.
4. **Workspace Isolation & Team RBAC** prevents cross-workspace data leakage across individual and multi-user team workspaces.

---

## 5. Key Features

- **Genuine Embedded Relate Graph Database**: `relate-db` multi-label Cypher (`:Equipment:Pump`, `:Pipeline`, `:HazopHazard`, `:SafetySafeguard`, `:InspectionRecord`, `:TelemetryStream`), parameterized queries, idempotent `MERGE`, and `conn.classify()` read-only enforcement.
- **P&ID Computer Vision & Optional OCR**: PyMuPDF vector segment chaining (`_chain_pipeline_segments`), interior non-crossing intersection checks (`_segments_cross_in_interior`), vector arrowhead direction detection (`_detect_arrowhead_direction`), and optional local Tesseract OCR (`pytesseract`) with PDF-coordinate bounding-box preservation.
- **Unbounded Chunked Batch Ingestion & Persistent Workers**: Durable SQLite batch/job queue (`ingestion_batches.db`) supporting concurrent chunked uploads, server-restart recovery, exponential-backoff retries, idempotency keys, and AI Batch Review (`Accept All Eligible`, `Accept Selected`, `Review Exceptions`, `Retry Failed`, `Reject Selected`).
- **Gemini 2.5 Flash + Deterministic Offline Mode**: Configured via `LLM_PROVIDER=gemini` (`google-genai` SDK) with optional OpenAI-compatible switching and a zero-API-key deterministic Relate workflow fallback.
- **Dual 2D & 3D Interactive Graph Visualization**: Synchronized React Flow 2D schematic explorer and Three.js 3D force-directed graph canvas with path highlighting, maintenance badges, search, and progressive node caps.
- **Multi-User Team Workspaces & RBAC**: Individual personal workspaces plus shared team workspaces supporting `viewer`, `reviewer`, and `admin` roles, invite flows, ownership transfer, and backend `require_role` enforcement.
- **Streaming Telemetry & Rule/Statistical Anomaly Detection**: SQLite time-series engine linked to Relate `:Equipment` tags via `:TelemetryStream`, unit normalization, duplicate/out-of-order handling, CSV/HTTP poll ingestion, stale-feed detection, threshold + rolling z-score alerts, and AI Assistant telemetry Q&A.
- **Centralized Data & Records Manager**: Cross-category filtering, soft archiving, Relate dependency impact previews (`POST /api/records/impact`), scoped confirmation tokens, and audit logging.

---

## 6. System Architecture

```mermaid
flowchart TB
    UI["React + Vite + Tailwind UI<br/>(Dashboard · Assistant · 2D/3D Graph · Ingestion · Batch Review · Telemetry · Team & RBAC · Records Manager)"]
    API["FastAPI Backend (/api/*)<br/>JWT Auth · X-Workspace-Id Validation · RBAC require_role"]

    subgraph ING["Document & P&ID Intelligence"]
        CLF["Document Classifier<br/>(P&ID, PFD, Datasheet, Line List, HAZOP, SOP, Maintenance, Inspection)"]
        EXT["Extractors + PyMuPDF Polyline Tracer + Optional Tesseract OCR"]
        QUE["Persistent SQLite Batch Queue & AI Batch Review Agent"]
        HITL["HITL Review & Conflict Resolution"]
    end

    subgraph AGENT["LangGraph AI Agent (Gemini / OpenAI / Deterministic)"]
        RTE["Intent Router & Pronoun/Doc Context Resolver"]
        TLS["14 Read-Only Tools (Graph · Docs · Safety · Memory · Telemetry · Safe Action Stager)"]
    end

    subgraph TEL["Streaming Telemetry Engine"]
        CON["CSV / HTTP Poll Connectors + Validation + Unit Normalization"]
        ANO["Rule-Based, Rolling Z-Score & Stale-Feed Alert Evaluator"]
    end

    subgraph STORE["Persistent Storage"]
        REL["Relate Embedded Graph DB (./data/plantgraph.rl | directory | :memory:)"]
        MEM["Relate AgentMemory Graph (User + Workspace Scoped)"]
        SQL["SQLite WAL Stores (LangGraph Checkpoints · Batch Jobs · Telemetry TS/Alerts · Audit Logs)"]
    end

    UI -->|Axios + Bearer JWT| API
    API --> ING --> QUE --> HITL -->|Transactional MERGE| REL
    API --> AGENT
    RTE --> TLS -->|read_only=True + conn.classify| REL
    TLS <-->|Recall / Consolidate| MEM
    AGENT <-->|thread_id State| SQL
    API --> TEL --> ANO --> SQL
    CON -->|Lightweight :TelemetryStream ref| REL
```

---

## 7. Technology Stack

| Layer | Technologies |
|---|---|
| **Graph Database** | `relate-db >= 1.6.0` (Relate by Neo4j embedded Cypher database) |
| **Backend API** | Python (`3.14` verified), `FastAPI >= 0.115.0`, `Uvicorn`, `Pydantic >= 2.9.0`, `PyJWT` |
| **AI & Agents** | `LangGraph >= 0.2.0`, `LangChain Core`, `google-genai >= 1.0.0` (`gemini-2.5-flash`), optional `langchain-openai` |
| **Document & CV Parsing** | `PyMuPDF (fitz) >= 1.24.0`, `openpyxl >= 3.1.5`, optional local `tesseract` + `pytesseract` + `Pillow` |
| **Telemetry & Persistence** | `SQLite` (WAL mode) for time-series events, batch jobs, checkpoints, and audit logs; `httpx` for HTTP polling |
| **Frontend UI** | `React 18.3`, `Vite 6`, `Tailwind CSS 4`, `React Flow 11`, `Three.js`, `Axios`, `Lucide React` |

---

## 8. How Relate is Used as the Industrial Knowledge Graph

Relate runs directly inside the Python backend process via `backend/app/database/relate_client.py`—no Neo4j Server or JVM daemon is required.

- **Node Labels**: `:Workspace`, `:User`, `:Plant`, `:Equipment` (sub-typed as `:Tank`, `:Pump`, `:Valve`, `:Filter`, `:Instrument`), `:Pipeline`, `:Document`, `:MaintenanceRecord`, `:InspectionRecord`, `:HazopHazard`, `:SafetySafeguard`, `:EngineeringSpecification`, `:TelemetryStream`, `:AgentMemory`.
- **Relationships**: `:HAS_EQUIPMENT`, `:FEEDS`, `:DISCHARGES_TO`, `:CONNECTED_TO`, `:MENTIONED_IN`, `:HAS_MAINTENANCE_RECORD`, `:HAS_INSPECTION_RECORD`, `:HAS_HAZARD`, `:HAS_SAFEGUARD`, `:HAS_SPECIFICATION`, `:HAS_TELEMETRY_STREAM`, `:MEMBER_OF`, `:OWNS_WORKSPACE`, `:HAS_MEMORY`.
- **Workspace Isolation & Query Safety**:
  - Every industrial node and query is scoped by `workspace_id` validated against Relate `(:User)-[:MEMBER_OF]->(:Workspace)`.
  - Read tools open `relate_client.connection(read_only=True)` and enforce `conn.classify(cypher)` inside `validate_readonly_cypher()` (`backend/app/database/relate_client.py`) to block arbitrary mutations from chat queries.
  - Ingestion writes run idempotent `MERGE` statements in serialized write transactions (`execute_write_batch`) under a reentrant thread lock.

---

## 9. Document Ingestion Workflow

1. **Upload** (Single/Multi-file at `POST /api/ingestion/preview` or chunked batch at `POST /api/batches/upload`): Supports `.pdf`, `.docx`, `.xlsx`/`.xls`, `.csv`, `.txt`, `.json`, `.dxf`, `.svg`.
2. **Validate & Classify**: Sanitizes filenames against path traversal, validates MIME/extension, computes SHA-256 checksums for duplicate detection, and classifies the engineering document type.
3. **Extract with Provenance**: Extracts equipment tags, names, types, specifications (with revision strings), relationships, maintenance items, inspection items, and safety notes with page numbers, confidence scores, and bounding boxes.
4. **Entity Resolution & Conflict Detection**: Matches aliases across existing Relate entities and flags cross-document/same-version specification conflicts rather than overwriting existing engineering facts.
5. **HITL Review & Approval**: Stores confirmed records transactionally in Relate (`POST /api/ingestion/confirm` or `POST /api/batches/{batch_id}/approve`).

---

## 10. Engineering Document Classification

`backend/app/ingestion/classifier.py` evaluates extracted text, headings/titles, table headers, tag density, and layout signals (not just filenames) across 8 industrial categories:
- `pid` (Piping & Instrumentation Diagram)
- `pfd` (Process Flow Diagram)
- `datasheet` (Equipment Datasheet)
- `line_list` (Line List / Piping Schedule)
- `hazop` (HAZOP Study / Risk Matrix)
- `sop` (Standard Operating Procedure)
- `maintenance` (Maintenance Work Order / Report)
- `inspection` (Inspection / NDT Report)

When classification confidence is below threshold (`requires_type_confirmation`), the UI prompts the engineer to confirm or reclassify (`POST /api/documents/{document_id}/reclassify`) before running specialized extraction.

---

## 11. P&ID Computer Vision Workflow

Implemented in `backend/app/ingestion/extractor.py` and `backend/app/ingestion/extractors/pid.py`:

```mermaid
flowchart LR
    PDF["P&ID PDF Page"] --> TXT["PyMuPDF Text Blocks + BBoxes"]
    PDF --> VEC["PyMuPDF Vector Paths (lines & small triangles)"]
    TXT --> CHECK{"Chars/page >= OCR_MIN_CHARS_PER_PAGE?"}
    CHECK -->|Yes| TAG["Tag Detection (EQUIPMENT_TAG_RE, LINE_TAG_RE)"]
    CHECK -->|No: Scanned/Sparse| OCR["Optional Tesseract OCR (image_to_data BBoxes + conf)"]
    OCR --> TAG
    VEC --> CHAIN["Polyline Chaining & Junction Check"]
    CHAIN -->|Interior crossing| NOCONN["Skip false jumper-free crossing connection"]
    CHAIN -->|Shared endpoint near tags| UNCERTAIN["Mark uncertain (verified=False, include=False)"]
    VEC --> ARROW["Arrowhead Triangle Check -> Flow Hint"]
    TAG --> UNCERTAIN --> REV["Engineer Confirmation in Review Queue"]
```

- **Polyline Chaining (`_chain_pipeline_segments`)**: Connects collinear/L-bend vector segments within geometric tolerances and marks 3+ way branches as `ambiguous`.
- **Crossing Guard (`_segments_cross_in_interior`)**: Distinguishes crossing lines from true endpoint tee/terminal junctions so unrelated crossing pipes are not connected.
- **Arrowhead Directionality (`_detect_arrowhead_direction`)**: Detects small filled/stroked triangular vector shapes aligned near line endpoints; never invents flow direction without geometric evidence.
- **Strict Non-Auto-Verify**: Visual/OCR-inferred P&ID edges are flagged `verified=False`, `include=False` with source `page_number` and `bbox` until explicitly confirmed by a `Reviewer` or `Admin`.

---

## 12. OCR Requirements & Optional Installation

PlantGraph AI runs natively without Tesseract on vector/text PDFs, spreadsheets, DOCX, CSV, JSON, TXT, and DXF/SVG files. When scanned/bitmap PDFs contain fewer characters per page than `OCR_MIN_CHARS_PER_PAGE` (default `25`) and `ENABLE_OCR=true`, `extractor.py` attempts local Tesseract OCR.

### Optional OCR Installation

**macOS (Homebrew + Python venv):**
```bash
brew install tesseract
backend/.venv/bin/pip install pytesseract pillow
```

**Ubuntu / Debian:**
```bash
sudo apt-get update && sudo apt-get install -y tesseract-ocr
backend/.venv/bin/pip install pytesseract pillow
```

If `tesseract`, `pytesseract`, or `Pillow` are not installed, PlantGraph AI logs a clear non-fatal warning in extraction previews and continues safely without crashing.

---

## 13. Human Review & Uncertainty Handling

- Uncertain P&ID connections (`verified=False, include=False`), low-confidence OCR extractions (`ocr_confidence`), unconfirmed document classifications, and specification version conflicts are quarantined from Relate until reviewed.
- Engineers can inspect evidence snippets, page numbers, and bounding boxes in **Ingestion** (`IngestionPage.jsx`) or **Batch Review** (`BatchReviewPage.jsx`), edit fields, approve or reject entities/edges individually or in batches (`Reviewer` or `Admin` role required), and resolve version conflicts explicitly.

---

## 14. AI Assistant & Gemini Integration

Implemented in `backend/app/agent/graph_agent.py`:
- **Primary LLM**: Google Gemini via the official `google-genai` SDK (`LLM_PROVIDER=gemini`, `GEMINI_MODEL=gemini-2.5-flash` configurable in `.env`).
- **Optional OpenAI Support**: Set `LLM_PROVIDER=openai`, `OPENAI_API_KEY`, and `OPENAI_MODEL` (plus optional `OPENAI_BASE_URL`) to switch providers without code changes.
- **Zero-Key Deterministic Mode**: When no `GEMINI_API_KEY` / `OPENAI_API_KEY` is configured, a deterministic Relate planner runs full multi-step graph lookups, traversals, telemetry checks, and version diffs locally.
- **Conversational Routing & Resilience**: Greetings (`"Hey"`, `"What can you do?"`) route cleanly without unnecessary Relate queries; errors (invalid API key, quota/429, timeout, empty LLM output) return structured diagnostic messages instead of blank responses.
- **Markdown Rendering**: Assistant replies render formatted headings, bold text, code spans, tables, and evidence cards via `MarkdownRenderer.jsx`.

---

## 15. LangGraph Tool Orchestration

The compiled LangGraph `StateGraph` (`routes` -> `intent` -> `planner` -> `tool_execution` -> `validation` -> `synthesis` + SQLite `SqliteSaver` checkpointer + rolling conversation summarization) exposes **17 workspace-scoped read/staging tools**, adding `evidence_lookup`, `knowledge_gap_lookup`, and `conflict_lookup` alongside `equipment_lookup`, `relate_graph_query`, `relationship_traversal`, `maintenance_lookup`, `inspection_lookup`, `safety_lookup`, `document_retrieval`, `document_version_compare`, `impact_analysis`, `agent_memory_lookup`, `record_action_stage`, `graph_statistics_summary`, `telemetry_lookup`, and `telemetry_alerts_lookup`.

The **AI Assistant** renders each investigation response in 3 tabs:
1. **`1. Answer`** — Structured answer, verification confidence tier, uncertainty notes, missing-information callouts, and thread summary.
2. **`2. Investigation`** — Traversed graph paths, clickable referenced entities, traversed relationship verification details, Impact Intelligence breakdown (verified vs. inferred vs. unverified), and LangGraph execution steps.
3. **`3. Evidence & Query`** — Linked source documents/pages, `(:Evidence)` provenance cards, recalled conversational memories (clearly isolated from verified facts), and actual parameterized Cypher queries.

---

## 16. Multi-User Team Workspaces

Implemented across `backend/app/auth/service.py`, `backend/app/api/auth_routes.py`, and `frontend/src/pages/TeamPage.jsx`:
- **Backward-Compatible Personal Workspaces**: Registering a user automatically creates a personal workspace (`ws_<id>`) where the user is `owner` / `admin`.
- **Shared Team Workspaces**: Any authenticated user can create named team workspaces (`POST /api/workspaces`), switch active context via the **Workspace Switcher** in `Sidebar.jsx` (`POST /api/workspaces/{workspace_id}/switch` or validated `X-Workspace-Id` header), invite existing registered users by username (`POST /api/workspaces/{workspace_id}/invite`), update roles, leave teams (`DELETE /api/workspaces/{workspace_id}/leave`), transfer ownership (`POST /api/workspaces/{workspace_id}/transfer-ownership`), or delete a team workspace (`DELETE /api/workspaces/{workspace_id}` — owner-only, using safe `DETACH DELETE`).

---

## 17. RBAC Roles & Permissions

Authorization is strictly enforced on the FastAPI backend via `require_role(*allowed_roles)` in `backend/app/auth/dependencies.py` (live membership check against Relate on every request) and in LangGraph action staging:

| Capability | `viewer` | `reviewer` | `admin` |
|---|:---:|:---:|:---:|
| Explore Relate graph (2D/3D), dashboard, maintenance, safety | Yes | Yes | Yes |
| Ask read-only AI Assistant questions (graph + telemetry) | Yes | Yes | Yes |
| Manage personal conversation threads & personal notes | Yes | Yes | Yes |
| Upload documents & submit batch ingestion jobs | No | Yes | Yes |
| Approve/reject extraction previews, confirm uncertain P&ID edges, resolve batch exceptions | No | Yes | Yes |
| Ingest/poll telemetry & review ambiguous sensor mappings / acknowledge alerts | No | Yes | Yes |
| Create/update telemetry connectors & anomaly threshold rules | No | No | Yes |
| Execute destructive deletions / archive / purge (`Data & Records Manager`) | No | No | Yes |
| Invite/remove workspace members, update roles, transfer ownership, delete workspace | No | No | Yes (Owner for transfer/delete) |

Unauthorized requests return HTTP `403 Forbidden`.

---

## 18. Streaming Telemetry Architecture

Implemented in `backend/app/telemetry/service.py` and `frontend/src/pages/TelemetryPage.jsx`:
- **Storage Separation (No Relate Bloat)**: High-frequency time-series points are stored in SQLite (`telemetry_events`) rather than flooding Relate with millions of point nodes. Only lightweight `(:TelemetryStream)` metadata nodes linked to verified `(:Equipment)` tags are merged in Relate.
- **Connectors**:
  - `http_poll`: Implemented and tested via `httpx` (`POST /api/telemetry/connectors/{connector_id}/poll`) for JSON API/historian polling.
  - `csv`: Direct CSV batch import (`POST /api/telemetry/import-csv`).
  - `mqtt` & `opcua`: Modular connector definitions that transparently report `dependency_unavailable` unless optional `paho-mqtt` / `asyncua` client libraries and brokers are configured.
- **Signal Validation & Normalization**: Validates ISO-8601 timestamps, checks equipment existence in Relate, flags unknown/ambiguous sensor mappings for `Reviewer`/`Admin` resolution (`POST /api/telemetry/mappings/review`), deduplicates identical `(workspace_id, idempotency_key)` events, marks out-of-order arrivals (`is_out_of_order`), and normalizes units (`kPa -> bar`, `psi -> bar`, `degF -> degC`, `m3/s -> m3/h`).

---

## 19. Anomaly Detection & Alerting

`TelemetryService` separates detection methods explicitly:
1. **Rule-Based Thresholds (`rule_based`)**: Evaluates `min_threshold`, `max_threshold`, and step-change `max_delta` against normalized values (`TelemetryRuleCreate`).
2. **Statistical Deviation (`statistical_zscore`)**: Computes rolling mean and standard deviation across prior readings (`z >= 3.0`) when `detection_type="statistical_zscore"`.
3. **Stale-Feed Detection (`stale_feed`)**: Checks time elapsed since the last reading against `stale_after_seconds` on `/api/telemetry/summary` and `/api/telemetry/alerts`.
- *Note*: PlantGraph AI implements deterministic rule-based, statistical z-score, and stale-feed alerts—not ML predictive failure models. Alerts include timestamps, normalized values, source references, and acknowledgement workflows (`POST /api/telemetry/alerts/{alert_id}/acknowledge`).

---

## 20. Data & Records Manager

Available at `/api/records*` (`RecordsManagerPage.jsx`):
- Browse and filter across 12 categories: `equipment`, `relationship`, `document`, `extraction_draft`, `approved_extraction`, `maintenance`, `inspection`, `hazop`, `memory`, `conversation`, `checkpoint`, and `batch`.
- Supports **Individual Selection**, **Scoped Category Selection**, **Soft Archive / Restore**, and **Relate Dependency Impact Analysis** (`POST /api/records/impact`) showing exact downstream neighbors/documents affected before issuing a scoped, single-use confirmation token (`POST /api/records/execute-action`) with audit trail entries (`GET /api/audit`).

---

## 21. Batch Upload & Background Processing

Implemented in `backend/app/ingestion/batch_service.py` and `frontend/src/pages/BatchReviewPage.jsx`:
- **No Arbitrary Total File-Count Cap**: Frontend slices arbitrarily large selections into configurable chunks (`BATCH_UPLOAD_CHUNK_SIZE=25`, `BATCH_MAX_CONCURRENT_UPLOADS=3`) instead of hardcoded limits.
- **Durable SQLite Queue (`./data/ingestion_batches.db`)**: Tracks `Uploaded -> Queued -> Processing -> AI Review -> Ready for Approval -> Approved` (plus `Needs Attention`, `Failed`, `Rejected`, `Retry Pending`).
- **Backpressure & Recovery**: Rejects/throttles when `queue_depth >= BATCH_MAX_INFLIGHT_QUEUE` (HTTP `429`), deduplicates by file SHA-256 + idempotency keys, isolates per-document failures, supports exponential-backoff retries (`POST /api/batches/{batch_id}/retry-failed`), cleans stale uploads, and resumes interrupted queued jobs on backend startup.

---

## 22. Installation Prerequisites

- **Python**: `3.11+` (verified on Python `3.14.2`)
- **Node.js & npm**: Node `18+` / `20+` and `npm`
- **Optional OCR**: Local `tesseract` binary + Python packages `pytesseract` & `Pillow` (see [Section 12](#12-ocr-requirements--optional-installation))
- **Optional LLM Key**: `GEMINI_API_KEY` (or `OPENAI_API_KEY`); not required for deterministic mode or testing

---

## 23. Backend Setup

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

Verify Relate package availability:
```bash
backend/.venv/bin/python -c "import relate; print(relate.__version__)"
```

---

## 24. Frontend Setup

```bash
cd frontend
npm install
```

Build check:
```bash
npm --prefix frontend run build
```

---

## 25. Environment Variables

Copy `.env.example` to `.env` in the repository root and customize as needed (never commit `.env` or API keys):

| Variable | Default | Description |
|---|---|---|
| `RELATE_STORAGE_MODE` | `file` | Relate persistence mode: `file` (`.rl`), `directory` (WAL dir), or `memory` (`:memory:`) |
| `RELATE_DB_PATH` | `./data/plantgraph.rl` | Path to persistent Relate store |
| `CHECKPOINT_DB_PATH` | `./data/langgraph_checkpoints.db` | SQLite WAL file for checkpoints, telemetry & audit logs |
| `UPLOAD_DIR` | `./data/uploads` | Workspace-scoped uploaded documents directory |
| `SAMPLE_DATA_DIR` | `./sample_data` | Synthetic demo dataset directory |
| `API_HOST` / `API_PORT` | `0.0.0.0` / `8000` | FastAPI listen host and port |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed frontend origins |
| `JWT_SECRET_KEY` | `change-this-dev-secret-in-production` | **Replace in production** |
| `JWT_EXPIRE_MINUTES` | `1440` | JWT expiration window in minutes |
| `LLM_PROVIDER` | `gemini` | Active LLM provider (`gemini` or `openai`) |
| `GEMINI_API_KEY` | *(empty)* | Google Gemini API key (backend-only) |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Default Gemini model |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | *(empty)* / `gpt-4o-mini` | Optional OpenAI-compatible provider config |
| `BATCH_UPLOAD_CHUNK_SIZE` | `25` | Files per chunked HTTP batch upload |
| `BATCH_MAX_CONCURRENT_UPLOADS` | `3` | Concurrent upload chunks in frontend |
| `BATCH_WORKER_COUNT` | `2` | Background extraction worker threads |
| `BATCH_MAX_INFLIGHT_QUEUE` | `1000` | Queue backpressure threshold |
| `BATCH_PROCESSING_TIMEOUT_SECONDS` | `120` | Per-document processing timeout |
| `BATCH_MAX_RETRIES` | `3` | Maximum retry attempts per failed job |
| `ENABLE_OCR` | `true` | Enable optional Tesseract fallback on sparse/scanned PDFs |
| `TESSERACT_CMD` | *(empty)* | Optional explicit path to `tesseract` binary |
| `OCR_MIN_CHARS_PER_PAGE` | `25` | Character threshold below which a PDF page triggers OCR |
| `OCR_DPI` | `200` | Rasterization DPI for OCR fallback |
| `VITE_API_BASE_URL` | `http://localhost:8000` | Backend base URL used by Vite frontend |

---

## 26. Database & Relate Persistence

- **Seed the synthetic plant dataset into `./data/plantgraph.rl`**:
```bash
backend/.venv/bin/python -m backend.scripts.seed_dataset
```
- **Inspect persistent Relate counts, equipment, maintenance records & sample traversals**:
```bash
backend/.venv/bin/python -m backend.scripts.inspect_graph
```
- **Backup & Recovery**: Back up `./data/plantgraph.rl` (or the directory store), `./data/langgraph_checkpoints.db`, `./data/ingestion_batches.db`, and `./data/uploads` together while writes are quiesced so graph nodes, checkpoints, uploaded source files, and telemetry stay synchronized.

---

## 27. How to Run the Application

### Live Hosted Demo (Fastest Way — No Local Setup Required)

1. Open **https://plantgraph-ai.onrender.com** *(hosted on Render's free tier; if the container was idle, please allow ~30–50 seconds for the initial wake-up).*
2. On the login screen, switch to **Register / Create Account** and sign up using **any** full name, email, and password (for example `judge@example.com` / `password123`). Every new account receives an isolated personal workspace starting empty (`0` equipment) to guarantee cross-user data isolation.
3. Once signed in on the **Dashboard**, click **Load Demo Dataset** to seed the full synthetic industrial plant (`T-101`, `P-101`, `P-102`, `V-101`, `F-101`, `TK-201`, `P-201`, maintenance tickets, and engineering documents) directly into Relate.
4. Click **Run Demo Investigation** on the Dashboard to launch the AI Assistant, or open **Judge Mode** in the left sidebar and click **Initialize Judge Sandbox** to execute all 5 benchmark scenarios live.

---

### Run Locally (Development Mode)

Run in two terminals from the repository root (`PlantGraph AI/`):

**Terminal 1 — FastAPI Backend:**
```bash
backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```
- API root: `http://127.0.0.1:8000`
- Swagger OpenAPI docs: `http://127.0.0.1:8000/docs`

**Terminal 2 — React + Vite Frontend:**
```bash
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```
- Web UI: `http://127.0.0.1:5173/`

> If port `8000` is already bound (`Address already in use`), check running processes (`lsof -i :8000`) or pass `--port 8001` and set `VITE_API_BASE_URL=http://127.0.0.1:8001`.

### Production Single-Container Deployment (Render / Railway / Docker)

A multi-stage [Dockerfile](file:///Users/diganttiwari/Documents/PlantGraph%20AI/Dockerfile) and Render blueprint ([render.yaml](file:///Users/diganttiwari/Documents/PlantGraph%20AI/render.yaml)) bundle the Vite frontend directly inside FastAPI (`./frontend/dist` served on the same origin, with `--workers 1` for embedded Relate thread safety and a persistent disk mounted at `/app/data`):

```bash
# Build & run locally with Docker (requires Docker Engine)
docker build -t plantgraph-ai .
docker run -p 8000:8000 -v $(pwd)/data:/app/data \
  -e JWT_SECRET_KEY="$(openssl rand -hex 32)" \
  -e GEMINI_API_KEY="$GEMINI_API_KEY" \
  plantgraph-ai
```

On **Render**: push this repository to GitHub → **New → Blueprint** → connect repo (`render.yaml` configures a free-tier Docker web service with `healthCheckPath: /api/health` and auto-generated `JWT_SECRET_KEY`), then optionally paste `GEMINI_API_KEY` in **Environment Settings** (upgrade to a paid instance + persistent disk at `/app/data` if data must survive free-tier sleep restarts).

---

## 28. Testing Instructions

Run the complete automated verification suite:

```bash
# 1. Backend integration & unit test suite (36 tests using isolated Relate :memory: / temp dirs)
backend/.venv/bin/pytest -v backend/tests/test_plantgraph_backend.py

# 2. Targeted Enterprise Evidence, Health, Conflict & Judge Mode suite
backend/.venv/bin/pytest -v backend/tests/test_plantgraph_backend.py -k "test_upgrade_"

# 3. Frontend production Vite bundle check
npm --prefix frontend run build
```

Latest verified test results in this workspace:
- **Backend pytest**: `36 passed` (`backend/tests/test_plantgraph_backend.py`, including multi-source `(:Evidence)` provenance, explainable Cypher + Impact separation, Knowledge Health & Conflict resolution, Judge Mode 5 live scenarios, single-container SPA routing, and Relate `SIGKILL` persistence recovery).
- **Frontend Vite build**: clean production bundle verified via `vite build`.
- **Optional external dependency note**: Gemini live API calls, `tesseract`/`pytesseract` OCR fallback, and `http_poll` connector polling are tested with mocked/local fixtures when `GEMINI_API_KEY` or system `tesseract` binaries are absent; live `mqtt`/`opcua` brokers were not connected locally.

---

## 29. Example Industrial Questions

1. *"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."*
   - Returns `P-101` (`Open`, `High` — Elevated vibration), `P-102` (`Closed`, `Low` — Normal routine inspection), and contrasts `P-201` (connected to `TK-201`, not `T-101`).
2. *"What is connected to P-101?"* -> *"Find its maintenance history."* -> *"What could happen if P-101 fails?"*
   - Uses persisted SQLite `thread_id` memory to resolve pronouns and traverse connected pipelines, HAZOP hazards, and safeguards (`PSV-101`).
3. *"Compare the previous datasheet with the latest one."*
   - Diffs `EngineeringSpecification` parameters across document revisions and warns if same-revision ambiguity exists.
4. *"What is the current pressure of P-101, are any feeds stale, and which equipment has active telemetry alerts?"*
   - Queries SQLite telemetry summaries and active alerts linked to authorized Relate equipment tags, reporting exact values, normalized units, and timestamps.
5. *"Delete only P-101."* / *"Clear all previous chat history."*
   - Stages an explicit deletion impact report (`Admin` only) requiring confirmation before mutating Relate or checkpoints.

---

## 30. Demo Workflow

1. **Register / Log In** on `AuthPage` with any credentials (creates your isolated personal workspace).
2. **Load Demo Data**: Click **Load Demo Dataset** on the **Dashboard** (or open **Team & RBAC** (`TeamPage`) to create a shared team workspace and invite collaborators as `viewer` / `reviewer`).
3. **Upload Documents**: Upload a P&ID PDF, datasheet, or CSV batch in **Document Ingestion** or **Batch Review**, inspect extracted equipment, uncertain P&ID lines, and specification conflicts, then click **Approve & Commit to Relate**.
4. **Explore 2D / 3D Graph**: Inspect connected equipment, lines, maintenance flags, and path highlights in **Graph Explorer** (`2D View` and `3D View`).
5. **Knowledge Health & Telemetry**: Review database-derived gap metrics and revision contradictions in **Knowledge Health**, or ingest JSON/CSV sensor events in **Telemetry** (`TelemetryPage`).
6. **Ask AI Assistant / Judge Mode**: Query equipment topology, failure impact, maintenance history, HAZOP safeguards, document revisions, and telemetry alerts across the **3-tab** response view (`Answer`, `Investigation`, `Evidence & Query`), or run the 5 live scenarios inside **Judge Mode**.

---

## 31. Security & Privacy

- **Backend-Only Secrets**: `GEMINI_API_KEY`, `OPENAI_API_KEY`, and `JWT_SECRET_KEY` are never shipped to the frontend bundle.
- **Authenticated Workspace & RBAC Enforcement**: Every `/api/*` endpoint (except `/api/health`, `/api/auth/register`, `/api/auth/login`) requires a valid Bearer JWT and verifies live workspace membership + required role (`viewer`, `reviewer`, `admin`) against Relate.
- **No Arbitrary Cypher Writes from AI**: `validate_readonly_cypher()` + `conn.classify()` + `read_only=True` prevent AI-generated write statements.
- **Path & File Safety**: Filenames are stripped via `Path(filename).name`, extensions validated, and uploads stored under workspace-scoped UUID directories.
- **Safe Destructive Governance**: Requires `admin` role, live Relate dependency impact calculation, single-use scoped confirmation tokens, and audit logging.

---

## 32. Known Limitations

- **Local OCR Dependency**: `tesseract` binary, `pytesseract`, and `Pillow` are not bundled in `backend/.venv`; without installing them separately, scanned/bitmap PDFs emit a clear warning and cannot extract raster text.
- **Live Broker Protocols (`mqtt` / `opcua`)**: Without installing `paho-mqtt` / `asyncua` and running external industrial brokers, MQTT/OPC-UA connectors report `dependency_unavailable` while `http_poll` and `csv` imports operate immediately.
- **Rule & Statistical Alerts Only**: Telemetry anomaly detection uses configured min/max/delta thresholds, rolling z-score (`z >= 3.0`), and staleness checks—not trained deep-learning predictive maintenance models.
- **Large Graph Rendering**: 2D/3D Graph Explorer caps initial/progressive node payloads for interactive browser frame rates and provides search/filter/focus controls to drill into dense plants.
- **P&ID Vision Scope**: Vector PDF line chaining and arrowhead detection operate on PyMuPDF vector paths + OCR coordinates; raster-only symbol classification (e.g., neural CAD symbol YOLO models) is not bundled.

---

## 33. Future Roadmap

- Bundle an optional vision/symbol detector (e.g., ONNX/YOLO ISA-5.1 symbol recognizer) for scanned raster P&ID sheets.
- Add optional `paho-mqtt` / `asyncua` worker daemons for persistent sub-second broker subscriptions.
- Add PDF viewer canvas overlays rendering interactive bounding-box highlights synchronized with Graph Explorer node selection.
- Support SSO/OIDC enterprise identity providers and Postgres-backed multi-pod horizontal scaling if needed outside single-node embedded deployments.

---

## 34. Feature Verification & Status Matrix

| Feature Area | Implementation Status | Verification Notes |
|---|---|---|
| Relate Embedded Graph DB (`file` / `directory` / `:memory:`) | Implemented and verified | Tested via pytest across all 35 integration tests + hard `SIGKILL` commit recovery |
| Multi-Source `(:Evidence)` Provenance Engine | Implemented and verified | Node & edge multi-source preservation, SHA-256 checksums, reviewer status & backfill verified |
| Explainable 3-Tab Investigation UI (`Answer`, `Investigation`, `Evidence & Query`) | Implemented and verified | Structured parameterized Cypher (`executed_queries`), impact separation & entity chips verified |
| Knowledge Health & Contradiction Workbench | Implemented and verified | Formula-defined metrics, clickable gap drill-downs & auditable human conflict resolution |
| Isolated Judge Mode (5 Benchmark Scenarios) | Implemented and verified | Executes all 5 scenarios live on isolated `WS-JUDGE-*` Relate workspace |
| Auth, JWT, Personal & Team Workspaces, RBAC (`viewer`/`reviewer`/`admin`) | Implemented and verified | Enforced by backend `require_role` & verified cross-workspace isolation |
| Modular Document Classification & Extractors | Implemented and verified | PDF, DOCX, XLSX, CSV, TXT, JSON, DXF, SVG verified |
| P&ID Vector Polyline Chaining & Crossing Guard | Implemented and verified | Non-crossing & unconfirmed-edge HITL enforcement verified |
| Optional Tesseract OCR Fallback | Dependency-gated | Code path verified via monkeypatched `pytesseract`/`PIL`; install `tesseract` binary for host raster OCR |
| Chunked Batch Upload & SQLite Background Queue | Implemented and verified | Tested for concurrency, backpressure, idempotency, retries & restart recovery |
| Gemini 2.5 Flash SDK + Deterministic Fallback + LangGraph Checkpoints | Implemented and verified | SDK config, tool binding & error handling verified in tests; live API requires user `GEMINI_API_KEY` |
| Streaming Telemetry (`csv`, `http_poll`, rules, z-score, stale alerts, AI tools) | Implemented and verified | Verified via pytest; `mqtt`/`opcua` connectors require external libs & brokers |
| Dual 2D React Flow & 3D Three.js Graph Explorer | Implemented and verified | Compiles cleanly in Vite production build; progressive loading & workspace isolation tested |
| Data & Records Manager + Deletion Impact + Audit Log | Implemented and verified | Tested for scoped impact calculation, confirmation tokens & non-destructive guarantees |

---

## 35. Repository Structure & License

```text
PlantGraph AI/
├── backend/
│   ├── app/
│   │   ├── agent/            # LangGraph orchestrator, deterministic & Gemini planners, 17 Relate/Telemetry tools
│   │   ├── api/              # FastAPI REST routes, Auth & Workspace/RBAC routers
│   │   ├── auth/             # JWT security, password hashing, Relate workspace & role enforcement
│   │   ├── database/         # Relate embedded client, read-only Cypher validator, graph CRUD, (:Evidence) & memory store
│   │   ├── ingestion/        # Document classifier, PyMuPDF/OCR/polyline P&ID extractor, batch queue & AI review
│   │   ├── mcp_server.py     # Optional read-only Model Context Protocol server
│   │   ├── schemas/          # Pydantic request/response models
│   │   ├── services/         # Knowledge Health, Contradictions, Judge Mode, Deletion impact analysis, audit trail & batch service
│   │   └── telemetry/        # SQLite time-series ingestion, unit normalization, rule/z-score/stale alerts
│   ├── scripts/              # seed_dataset.py, inspect_graph.py
│   ├── tests/                # test_plantgraph_backend.py (35 end-to-end tests)
│   └── requirements.txt
├── frontend/
│   └── src/
│       ├── components/       # Sidebar (Workspace Switcher + Role Badge), GraphCanvas (2D), GraphCanvas3D, MarkdownRenderer
│       ├── pages/            # Dashboard, Assistant (3-Tab), GraphExplorer, KnowledgeHealth, Ingestion, BatchReview, Telemetry, Maintenance, RecordsManager, Team, JudgeMode, Auth
│       └── services/         # Axios client with Bearer JWT & active X-Workspace-Id header
├── sample_data/              # Synthetic industrial plant CSVs, JSON, documents & synthetic P&ID PDF
├── journey/                  # Engineering evolution documentation
├── .env.example              # Environment template (placeholders only)
├── PROMPTS_HISTORY.md        # Prompt history across iterations
└── README.md                 # This documentation
```

### License

Developed for the **Relate by Neo4j Hackathon**. No standalone `LICENSE` file is currently included in the repository root; add an open-source license file (such as MIT or Apache-2.0) before public distribution if required.
