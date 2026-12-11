# PlantGraph AI

**AI-Powered Industrial Knowledge Graph, Natural-Language Investigation & Safe Data Governance Platform — Built with Relate Embedded Graph Database & LangGraph**

> Built for the **Relate by Neo4j Hackathon** (`relate` topic).

---

## 1. Project Overview

**PlantGraph AI** transforms disconnected industrial engineering documents—Piping and Instrumentation Diagrams (P&IDs), Process Flow Diagrams (PFDs), equipment datasheets, line lists, HAZOP studies, Standard Operating Procedures (SOPs), inspection reports, and maintenance logs—into a persistent, workspace-isolated **Relate** knowledge graph.

Instead of relying on keyword search or fragile chat prompts, PlantGraph AI combines:
1. **Modular Document Intelligence with Human-in-the-Loop (HITL) Review**,
2. **Context-Aware Natural Language LangGraph Orchestration** backed by verified read-only Relate queries, and
3. **A Centralized Data & Records Manager** with live graph-based **Deletion Impact Analysis**, soft-archiving, recovery, and an immutable audit log.

---

## 2. What Makes PlantGraph AI Special

- **Genuine Embedded Graph Intelligence (Relate)**: Uses `relate-db` embedded directly in Python (`./data/plantgraph.rl`) with multi-label Cypher (`:Equipment:Pump`), multi-hop traversals (`*1..3`), `shortestPath(...)`, `conn.classify()` query safety, and zero external DB servers.
- **Zero-API-Key Deterministic Mode + Optional LLM Mode**: Works completely offline without an OpenAI/Gemini key via a deterministic LangGraph planner and query synthesizer, while seamlessly upgrading to LLM tool-calling when `OPENAI_API_KEY` or `GEMINI_API_KEY` is configured.
- **Strict 3-Layer Memory Separation**:
  1. **Industrial Knowledge Graph (Relate)**: Verified equipment, process lines, HAZOP hazards/safeguards, inspections, maintenance, and versioned specifications.
  2. **Agent Memory Graph (Relate)**: Consolidated `(:AgentMemory)` records (`decision`, `observation`, `task`, `discussion`) scoped by `(workspace_id, user_id)` and kept isolated from general industrial Cypher queries.
  3. **LangGraph Conversation Checkpoints (SQLite)**: Persistent `thread_id` state in `./data/langgraph_checkpoints.db` surviving backend restarts.
- **Non-Destructive Engineering Governance**: Cross-document entity aliases and conflicting specifications across document versions (e.g., `10 bar` v1 vs `12 bar` v2) are flagged for engineer review instead of silently overwriting facts.
- **Natural-Language Safe Actions + Deletion Impact Analysis**: Destructive requests in chat (`"Delete only P-101"`, `"Clear all previous chat history"`, `"Delete all previous equipment records"`) or in the **Data & Records Manager** never run immediately—they calculate real direct/indirect dependencies in Relate, issue a single-use scope-hashed confirmation token, preserve non-targeted documents/neighbors, verify post-deletion remaining counts, and record every step in SQLite audit logs.

---

## 3. How the System Works (Architecture)

```mermaid
flowchart TB
    UI["React + Tailwind + React Flow UI (Dashboard / AI Assistant / Graph Explorer / Ingestion / Maintenance / Data & Records)"]
    API["FastAPI Backend (JWT Auth + Workspace Isolation)"]

    subgraph ING["Modular Document Intelligence Pipeline"]
        CLF["Classifier (pid, pfd, datasheet, line_list, hazop, sop, maintenance, inspection)"]
        EXT["Specialized Extractors + PyMuPDF BBoxes & Non-Crossing Line Tracing"]
        RES["Cross-Document Entity Resolution & Spec Version Conflict Detection"]
        HITL["Human Review Queue (Approve / Reject / Edit / Resolve Conflicts)"]
    end

    subgraph AGENT["Context-Aware LangGraph Agent"]
        INT["Intent, Pronoun/Doc Context & Ambiguity Detector"]
        PLN["Multi-Step Planner + 12 Read-Only Relate Tools"]
        SAF["Safe Action Stager (Impact Preview + Token)"]
    end

    subgraph DATA["Persistent Storage Layers"]
        REL["Relate Embedded Graph DB (./data/plantgraph.rl | directory | :memory:)"]
        MEM["Relate AgentMemory Graph (User + Workspace Scoped)"]
        CHK["SQLite Store: LangGraph Checkpoints, Staged Tokens & Audit Logs"]
    end

    UI -->|Axios + Bearer JWT| API
    API --> ING --> HITL -->|Transactional MERGE + commit| REL
    API --> AGENT
    INT --> PLN -->|read_only=True + conn.classify| REL
    PLN <-->|Recall / Consolidate| MEM
    AGENT <-->|thread_id State| CHK
    API -->|Records Manager + Dependency Analyzer| REL
    API -->|Impact Tokens & Audit Trail| CHK
```

---

## 4. Document Ingestion & Extraction Workflow

Supported formats: **PDF**, **DOCX**, **Excel (`.xlsx` / `.xls`)**, **CSV**, **TXT**, **JSON**, and CAD drawings (**`.dxf`**, **`.svg`**) — supporting both interactive single-file HITL review and unbounded scalable chunked batch uploads.

Pipeline flow in [extractor.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/ingestion/extractor.py):

1. **Validate & Store**: Checks extension/size and sanitizes filenames before writing under `./data/uploads`.
2. **Classify Content** ([classifier.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/ingestion/classifier.py)): Analyzes text, headings, table headers, PyMuPDF vector drawings, and tag patterns across `pid`, `pfd`, `datasheet`, `line_list`, `hazop`, `sop`, `maintenance_report`, `inspection_report`, and `generic_engineering`. Low-confidence documents prompt engineer confirmation (`needs_confirmation`) and can be reclassified via `POST /api/documents/{id}/reclassify`.
3. **Dispatch Modular Extractor** (`backend/app/ingestion/extractors/`):
   - `pid.py`: PyMuPDF block bounding boxes (`bbox`), vector drawing line tracing (avoiding false merges at crossing lines), and flagging unverified links as `uncertain`.
   - `pfd.py`, `datasheet.py`, `line_list.py`, `hazop.py`, `sop.py`, `maintenance_inspection.py`.
4. **Cross-Document Entity Resolution & Conflict Detection** ([entity_resolution.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/ingestion/entity_resolution.py)):
   - Matches normalized tags (`P101` -> `P-101`) and flags ambiguous prose references (`"Feed Pump 101"`) for manual merge confirmation—never auto-merging uncertain prose matches.
   - Compares incoming equipment specifications against existing verified Relate nodes, surfacing `SpecificationConflictItem` entries (`keep_existing` vs `accept_incoming`) while retaining `EngineeringSpecification` version history (`superseded` vs `active`).
5. **HITL Review & Relate Commit** ([plant_service.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/services/plant_service.py)): Only approved entities, relationships, HAZOP hazards, inspections, SOPs, and resolved specs are committed transactionally into Relate.

---

## 5. Natural-Language AI Agent & Safe Action Framework

Implemented in [graph_agent.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/graph_agent.py) and [tools.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/tools.py):

1. **Context & Pronoun Resolution**: Carries over equipment tags, type-qualified hints (`"this pump"`, `"that pipeline"`), and document references (`"this document"`, `"the previous datasheet"`) across turns persisted in `PersistentSQLiteSaver` ([checkpointing.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/checkpointing.py)).
2. **Ambiguity Detection**: If a user asks an ungrounded follow-up (e.g., `"Find its maintenance history"` or `"Delete it"` in a fresh thread with no prior context), the agent returns `needs_clarification: true` and asks for the specific equipment or document instead of guessing.
3. **Multi-Step Investigation & Failure Impact Analysis**: Chains `equipment_lookup`, `relationship_traversal`, `impact_analysis_traversal`, `maintenance_lookup`, `inspection_lookup`, `hazop_lookup`, `safety_lookup`, `document_retrieval`, `hybrid_document_search`, `compare_document_versions`, and `graph_statistics_summary`. Impact responses explicitly distinguish **verified graph topology** from **potential engineering consequences** requiring human review.
4. **Safe Action Classification**:
   - **Read operations** execute immediately within the authenticated user's workspace.
   - **Destructive / archive requests** in chat (`"Delete only P-101"`, `"Delete all previous equipment records"`, `"Clear all previous chat history"`, `"Delete all records from this workspace"`) calculate dependency impact, issue a staged confirmation card (`PendingActionPreview`), and execute **only** after explicit confirmation via `POST /api/agent/actions/confirm`.

---

## 6. Centralized Data & Records Manager & Impact Analysis

Implemented across [dependency_analyzer.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/database/dependency_analyzer.py), [record_management.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/services/record_management.py), [audit_service.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/services/audit_service.py), and [RecordsManagerPage.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/pages/RecordsManagerPage.jsx):

- **13 Record Categories/Views**: `equipment`, `relationship`, `pipeline`, `document`, `extraction_draft`, `approved_extraction`, `maintenance`, `inspection`, `hazop`, `safety_note`, `specification`, `agent_memory`, and `conversation_thread`.
- **Search & Multi-Dimensional Filters**: Filter by category, text search, entity type, source document, review status, date, and archived state (`all`, `active`, `archived`).
- **Distinct Deletion Scopes**:
  - **Delete Specific Records**: Select individual or bulk rows and delete only those IDs.
  - **Delete All Records**: Explicitly scoped to the chosen category or full workspace.
- **Pre-Delete Dependency Impact Analyzer**:
  - Calculates direct neighbors, 2–3 hop indirect equipment, invalidated edges, pipelines, maintenance/inspection/HAZOP/safety/specification links, source documents, and `AgentMemory` references directly from Relate + SQLite.
  - Shows which related assets remain **preserved** (no silent cascade deletion of source documents when removing equipment, or vice versa).
  - Recalculates live impact immediately before execution; if the scope or dependencies changed after preview, execution aborts with `409 Conflict` and requires fresh confirmation.
- **Soft Delete (`archive`), Restore, Permanent Delete & Audit Log**:
  - Archiving sets `archived = true` (filtering records from live graph/agent/memory queries while preserving IDs and provenance for instant restore).
  - Permanent deletion verifies `verified_remaining == 0` post-commit and logs every staged preview, cancellation, archive, restore, and delete in the workspace **Audit Log**.

---

## 7. Why Relate & How Relate Works Here

- **Official Relate Resources**: [GitHub](https://github.com/relatedb/relate) · [Installation](https://relatedb.ai/docs/get-started/install/) · [Python Quickstart](https://relatedb.ai/docs/get-started/python/) · [Python API](https://relatedb.ai/docs/reference/api/python/) · [Agent Quickstart](https://relatedb.ai/docs/get-started/agent-quickstart/)
- **Configurable Storage Modes** ([relate_client.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/database/relate_client.py)):
  - `RELATE_STORAGE_MODE=file` *(default)*: Single-file persistent Relate DB (`./data/plantgraph.rl`) protected by an `RLock` and open/close per call.
  - `RELATE_STORAGE_MODE=directory`: Directory-backed persistent Relate store (omit `.rl`), supporting concurrent readers alongside a writer on Relate 1.6.0.
  - `RELATE_STORAGE_MODE=memory`: In-memory store strictly for isolated unit tests.
- **Read-Only Guard & Optional MCP**: Agent Cypher queries run on `read_only=True` connections, validate `conn.classify(query, params) == 'r'`, require `$workspace_id`, block system/memory labels (`User`, `Workspace`, `RevokedToken`, `AgentMemory`), and reject injection constructs. Read-only workspace-scoped tools are also exposed via [mcp_server.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/mcp_server.py).
- **Backup & Recovery**: With the backend stopped (or during idle windows), back up `./data/plantgraph.rl` (or directory store), `./data/langgraph_checkpoints.db`, and `./data/uploads`. Startup health checks run via `RelateClient.validate_storage_on_startup()`.

---

## 8. Knowledge Graph Schema

### Node Labels
- `User`, `Workspace`, `RevokedToken` (authentication & workspace tenancy)
- `Plant` (`id`, `name`, `description`)
- `Equipment` + subtype label (`Tank`, `Pump`, `Valve`, `Filter`, `Pipeline`, `Compressor`, `HeatExchanger`, `Instrument`, `ProcessUnit`):
  - `id`, `ws_key`, `workspace_id`, `name`, `equipment_type`, `status`, `location`, `specifications`, `source_document`, `document_version`, `aliases_json`, `page`, `bbox_json`, `extraction_method`, `confidence`, `review_status`, `archived`, `archived_at`
- `Pipeline`, `Document`, `MaintenanceRecord`, `InspectionRecord`, `HazopHazard`, `SafetySafeguard`, `SafetyNote`, `EngineeringSpecification`
- `AgentMemory` *(isolated long-term memory)* (`id`, `workspace_id`, `user_id`, `category`, `summary`, `equipment_ids_json`, `document_names_json`, `source_threads_json`, `status`, `consolidated_count`, `archived`)

### Relationships
- `(Plant)-[:HAS_EQUIPMENT]->(Equipment)` / `(Plant)-[:HAS_PIPELINE]->(Pipeline)`
- `(Tank)-[:FEEDS]->(Pump)-[:DISCHARGES_TO]->(Filter)`
- `(Equipment)-[:CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(Equipment)`
- `(Equipment)-[:DOCUMENTED_IN]->(Document)`
- `(Equipment)-[:HAS_MAINTENANCE_RECORD]->(MaintenanceRecord)-[:REPORTED_IN]->(Document)`
- `(Equipment)-[:HAS_INSPECTION_RECORD]->(InspectionRecord)`
- `(Equipment)-[:HAS_HAZARD]->(HazopHazard)-[:MITIGATED_BY]->(SafetySafeguard)`
- `(Equipment)-[:HAS_SPECIFICATION]->(EngineeringSpecification)` / `(Equipment)-[:HAS_SAFETY_NOTE]->(SafetyNote)`
- `(AgentMemory)-[:ABOUT_EQUIPMENT]->(Equipment)` / `(AgentMemory)-[:REFERENCES_DOCUMENT]->(Document)`

---

## 9. Tech Stack & Project Structure

- **Graph Database**: Relate (`relate-db`), Cypher
- **Backend**: Python 3.14, FastAPI, LangGraph, Google Gen AI SDK (`google-genai`), LangChain Core/OpenAI, PyMuPDF, OpenPyXL, PyJWT, Pydantic, SQLite, Pytest
- **Frontend**: React 18, Vite, Tailwind CSS v4, React Flow (`reactflow`), Three.js (`three`), Lucide React, Axios

### Recent Capabilities (Edits 5–7 + Gemini & Unlimited Batch Scaling)
- **Google Gemini Integration & Conversational Routing** ([llm_provider.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/llm_provider.py), [graph_agent.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/graph_agent.py)): Uses the official `google-genai` SDK (`gemini-2.5-flash` default, configurable via `LLM_PROVIDER`) bound to all 12 Relate LangGraph tools; routes casual greetings and help queries (`"Hey"`, `"What can you do?"`) directly without spurious Relate searches; and degrades safely with secret-redacted notices and UI retry on provider/network errors.
- **Scalable Unlimited Batch Review & Bulk Approval** ([batch_service.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/services/batch_service.py), [batch_reviewer.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/ingestion/batch_reviewer.py), [BatchReviewPage.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/pages/BatchReviewPage.jsx)): No arbitrary total-file-count limit; chunked disk-streaming uploads with bounded concurrency, SHA-256 duplicate & idempotency-key deduplication, HTTP `429 Retry-After` queue backpressure, SQLite bounded worker pool with exponential backoff + restart recovery, 6-dimension AI + policy gate, exception resolver, and scope-confirmed transactional Relate approval.
- **Evidence-Tiered Industrial Agent & XSS-Safe Markdown** ([MarkdownRenderer.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/components/MarkdownRenderer.jsx), [AssistantPage.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/pages/AssistantPage.jsx)): Pure-React sanitized Markdown (tables, code blocks, lists), verified graph path chains, `verified_graph` vs `extracted_document` vs conversational `agent_memory` distinction, execution-backed step tracking (`planned` / `succeeded` / `failed`), optimistic pending messages + retry UI, and reliable version comparisons.
- **Dual 2D / 3D Knowledge Graph** ([GraphCanvas.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/components/GraphCanvas.jsx), [GraphCanvas3D.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/components/GraphCanvas3D.jsx), [GraphExplorerPage.jsx](file:///Users/diganttiwari/Documents/PlantGraph%20AI/frontend/src/pages/GraphExplorerPage.jsx)): Instant `[ 2D View ] [ 3D View ]` toggle sharing normalized Relate data without re-fetching, synchronized selection/filters/path highlights, Three.js OrbitControls + 3D force layout + directional edges, camera focus/reset/re-layout, and server-side `/api/graph` `limit`, `search`, and `focus_id` neighborhood loading.

```text
PlantGraph AI/
├── backend/
│   ├── app/
│   │   ├── agent/          # graph_agent.py, llm_provider.py, tools.py, checkpointing.py, memory.py
│   │   ├── api/            # auth_routes.py, routes.py
│   │   ├── auth/           # security.py, service.py, dependencies.py
│   │   ├── database/       # relate_client.py, graph_store.py, dependency_analyzer.py
│   │   ├── ingestion/      # classifier.py, extractor.py, batch_reviewer.py, entity_resolution.py, extractors/
│   │   ├── schemas/        # models.py
│   │   ├── services/       # plant_service.py, batch_service.py, record_management.py, audit_service.py
│   │   ├── config.py
│   │   ├── main.py
│   │   └── mcp_server.py
│   ├── scripts/            # seed_dataset.py, inspect_graph.py
│   └── tests/              # test_plantgraph_backend.py (28 tests)
├── frontend/
│   └── src/
│       ├── components/     # Sidebar.jsx, GraphCanvas.jsx, GraphCanvas3D.jsx, MarkdownRenderer.jsx, StatusBadge.jsx
│       ├── pages/          # AuthPage, DashboardPage, AssistantPage, GraphExplorerPage,
│       │                   # IngestionPage, BatchReviewPage, MaintenancePage, RecordsManagerPage
│       └── services/       # api.js
├── data/                   # plantgraph.rl, langgraph_checkpoints.db, uploads/
├── sample_data/            # equipment.csv, relationships.csv, maintenance.csv, plant_data.json, documents/
└── .env.example
```

---

## 10. Installation & Environment Variables

### Backend & Frontend Setup
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cd ../frontend
npm install
```

### Environment Variables
Copy `.env.example` to `.env` in the repository root if you want custom paths, secrets, or an optional LLM provider:

| Variable | Default | Description |
|---|---|---|
| `RELATE_DB_PATH` | `./data/plantgraph.rl` | Persistent Relate database path |
| `RELATE_STORAGE_MODE` | `file` | Storage backend mode: `file`, `directory`, or `memory` |
| `CHECKPOINT_DB_PATH` | `./data/langgraph_checkpoints.db` | Persistent SQLite store for LangGraph checkpoints, staged actions & audit logs |
| `JWT_SECRET_KEY` | *(dev fallback)* | Signing key for JWT bearer tokens (override before production) |
| `UPLOAD_DIR` | `./data/uploads` | Uploaded document storage path |
| `SAMPLE_DATA_DIR` | `./sample_data` | Synthetic plant dataset path |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed frontend origins |
| `LLM_PROVIDER` | `gemini` | Primary LLM provider (`gemini` or `openai`) |
| `GEMINI_API_KEY` | *(empty)* | Google Gemini API key (via official `google-genai` SDK) |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model ID |
| `OPENAI_API_KEY` | *(empty)* | Optional OpenAI API key (when `LLM_PROVIDER=openai`) |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model used when `LLM_PROVIDER=openai` |
| `BATCH_UPLOAD_CHUNK_SIZE` | `25` | Chunk size (files per streaming upload request) |
| `BATCH_MAX_CONCURRENT_UPLOADS` | `3` | Bounded concurrent upload requests from UI |
| `BATCH_WORKER_COUNT` | `2` | Bounded background worker pool concurrency |
| `BATCH_MAX_INFLIGHT_QUEUE` | `1000` | Backpressure queue ceiling (`429 Retry-After`) |

---

## 11. How to Run

Run all commands from `/Users/diganttiwari/Documents/PlantGraph AI`:

### 1. (Optional) Seed & Inspect Relate Database
*(Run while the backend server is stopped so `plantgraph.rl` is unlocked.)*
```bash
backend/.venv/bin/python backend/scripts/seed_dataset.py
backend/.venv/bin/python backend/scripts/inspect_graph.py
```

### 2. Start Backend (Terminal 1)
*(Use `--reload-dir backend` so writes to `./data/plantgraph.rl` do not trigger uvicorn restarts.)*
```bash
backend/.venv/bin/uvicorn app.main:app --app-dir backend --reload-dir backend --host 127.0.0.1 --port 8000 --reload
```
- API root: `http://127.0.0.1:8000`
- Swagger UI: `http://127.0.0.1:8000/docs`

### 3. Start Frontend (Terminal 2)
```bash
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```
- Web UI: **http://127.0.0.1:5173/**

### 4. Run Tests & Production Build
```bash
backend/.venv/bin/pytest -v backend/tests/test_plantgraph_backend.py
npm --prefix frontend run build
```
Latest verified run: **28 passed** in `test_plantgraph_backend.py` (`19.15s`) and clean `vite build` (`1684` modules transformed in `1.69s`).

---

## 12. Example Natural-Language Queries

1. **"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."**
   - `P-101` (`FEEDS` line `L-101`): **Open**, **High** severity — *Elevated vibration observed at bearing housing* (`M-0001`).
   - `P-102` (`FEEDS` line `L-102`): **Closed**, **Low** severity — *Routine inspection completed; no abnormality found* (`M-0002`).
   - `P-201` (connected to `TK-201`, not `T-101`): **Open**, **Medium** severity — *Seal leakage detected during inspection* (`M-0003`).
2. **"If Pump P-101 fails, which connected equipment and safeguards could be affected?"**
   - Multi-hop upstream/downstream Relate impact traversal + maintenance + HAZOP safeguards (`PSV-101`) + source evidence + caution disclaimer.
3. **"Tell me about P-101." → "Find its maintenance history." → "What pipelines are connected to it?"**
   - Multi-turn context carry-over via SQLite LangGraph checkpoints (`thread_id`).
4. **"Compare the previous datasheet with the latest one."**
   - Compares `EngineeringSpecification` revisions across document versions (e.g., `10 bar` vs `12 bar`).
5. **"Delete only P-101." / "What will be affected if I delete this document?" / "Clear all previous chat history."**
   - Computes dependency impact in Relate and stages an explicit confirmation preview (`PendingActionPreview`) without auto-deleting.

---

## 13. Limitations & Future Improvements

- **P&ID Computer Vision**: PDF ingestion uses PyMuPDF text block bounding boxes, geometric non-crossing line tracing, and optional Tesseract OCR (`pytesseract`) when installed locally; scanned bitmap CAD drawings still mark ambiguous inferred connections as `uncertain` for human confirmation.
- **Multi-User Team RBAC**: Currently each registered user owns an isolated `workspace_id`; adding shared team workspaces with role-based permissions (`viewer`, `reviewer`, `admin`) is a natural next step.
- **Streaming Telemetry**: Real-time historian/SCADA time-series feeds can be linked to existing Relate equipment tags for automated anomaly alerts.
