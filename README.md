# PlantGraph AI

**AI-Powered Industrial Plant Knowledge Graph & Investigation Platform — Built with Relate Embedded Graph Database**

> Built for the **Relate by Neo4j Hackathon** (`relate` topic).

---

## 1. Project Overview

**PlantGraph AI** turns disconnected industrial engineering documents—Piping and Instrumentation Diagrams (P&IDs), equipment datasheets, maintenance reports, and structured plant datasets—into a persistent, queryable **Relate** knowledge graph. Engineers and operators can explore plant topology interactively, ingest new documents with human-in-the-loop verification, and ask natural-language questions answered by a **LangGraph** investigator backed by real Relate Cypher traversals and document provenance.

---

## 2. Problem Statement

Industrial plants store critical engineering and reliability knowledge across siloed files:
- Equipment specifications live in datasheets (`DS-P101`, `DS-T101`).
- Process connectivity lives in P&IDs (`P&ID-PLANT01-001`) and line lists.
- Operational faults live in periodic maintenance reports (`MR-PLANT01-2026-11`).

When an operator asks a cross-cutting reliability question such as:

> *"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."*

keyword search alone fails because it cannot traverse process connectivity (`T-101 -> P-101`, `T-101 -> P-102`) while filtering out unrelated equipment (`P-201` on `TK-201`) and joining against maintenance severity and status.

---

## 3. Solution

PlantGraph AI solves this with an end-to-end pipeline:
1. **Authenticated Workspaces & Document Management**: JWT authentication with per-user isolated workspaces supporting multi-file PDF, CSV, JSON, TXT, and Excel ingestion, document versioning, and ownership checks.
2. **Modular Document Intelligence & Human-in-the-Loop Review**: Automatically classifies engineering documents (`pid`, `pfd`, `datasheet`, `line_list`, `hazop`, `sop`, `maintenance_report`, `inspection_report`), extracts entities, bounding-box/page provenance, cross-document entity resolution candidates, and version specification conflicts, requiring human approval before writing verified facts to **Relate**.
3. **Three-Layer Persistent Graph & Memory Architecture**:
   - **Industrial Knowledge Graph (Relate)**: Stores verified `Plant`, `Tank`, `Pump`, `Valve`, `Filter`, `Pipeline`, `Instrument`, `ProcessUnit`, `Document`, `MaintenanceRecord`, `InspectionRecord`, `HazopHazard`, `SafetyNote`, and `EngineeringSpecification` nodes in `./data/plantgraph.rl`.
   - **Agent Memory Graph (Relate)**: Stores consolidated `AgentMemory` records (`decision`, `observation`, `task`, `discussion`) scoped by `(workspace_id, user_id)` cleanly separated from verified industrial facts.
   - **LangGraph Conversation Checkpoints (SQLite)**: Stores resumable multi-turn thread execution state (`thread_id`) in `./data/langgraph_checkpoints.db` so conversations survive backend restarts.
4. **LangGraph Investigation Agent**: Translates natural-language questions (including multi-hop failure impact analysis, HAZOP/inspection lookup, and hybrid document chunk search) into validated, read-only workspace-scoped Relate Cypher queries.

---

## 4. Architecture Diagram

```mermaid
flowchart LR
    U["Industrial Engineer (React + Tailwind + React Flow)"] -->|"REST API (Axios)"| API["FastAPI Backend"]
    API -->|"Preview & Review"| ING["Document Ingestion Pipeline (PyMuPDF / CSV / JSON / TXT)"]
    API -->|"NL Query"| LG["LangGraph AI Agent (LLM or Deterministic Fallback)"]
    LG -->|"Read-Only Tools + conn.classify()"| REL["Relate Embedded Graph DB (./data/plantgraph.rl)"]
    ING -->|"Transactional MERGE + commit()"| REL
    API -->|"Graph / Stats / Maintenance"| REL
```

---

## 5. Why Relate Is Used

- **Zero External Database Server**: Relate (`relate-db`) runs embedded in-process with file-backed persistence (`./data/plantgraph.rl`), eliminating Docker/Aura setup friction while keeping full Cypher graph semantics.
- **Native Cypher Expressiveness**: Supports multi-label equipment nodes (`:Equipment:Pump`), `MERGE` idempotency, `shortestPath(...)`, variable-length traversals (`*1..3`), and parameterized queries.
- **Built-In Agent Safety (`Connection.classify`)**: Relate natively classifies statements before execution (`r`, `w`, `rw`, `s`) and supports `read_only=True` connections, ensuring the AI agent can never mutate the graph.

### Official Relate Resources
- GitHub: https://github.com/relatedb/relate
- Installation: https://relatedb.ai/docs/get-started/install/
- Python Quickstart: https://relatedb.ai/docs/get-started/python/
- Python API Reference: https://relatedb.ai/docs/reference/api/python/
- Agent Quickstart: https://relatedb.ai/docs/get-started/agent-quickstart/

---

## 6. How Relate Works in This Project

- **Connection, Storage Modes & Persistence** ([relate_client.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/database/relate_client.py)): Supports configurable `RELATE_STORAGE_MODE`:
  - `file` *(production default)*: Single-file persistent Relate database (`./data/plantgraph.rl`). Opens under a thread-safe `RLock` and closes connections cleanly after each operation so FastAPI and CLI scripts avoid file lock contention.
  - `directory`: Multi-file directory Relate store (omit `.rl` extension), allowing concurrent readers alongside a writer on Relate 1.6.0.
  - `memory`: Ephemeral `:memory:` Relate store intended strictly for isolated unit tests.
- **Backup & Recovery**: Back up persistent stores cleanly when backend writers are idle by copying `./data/plantgraph.rl` (or the directory store) alongside `./data/langgraph_checkpoints.db` and `./data/uploads`. Validate store health on startup via `RelateClient.validate_storage_on_startup()`.
- **Idempotent Writes & Versioned Provenance** ([graph_store.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/database/graph_store.py)): Uses `MERGE` with workspace-scoped `ws_key` properties inside explicit `autocommit = False` transactions with `conn.commit()` and `conn.rollback()`. Specification conflicts across document versions surface for human review and preserve historical `EngineeringSpecification` nodes (`superseded` vs `active`) rather than silently overwriting facts.
- **Read-Only Query Guard & Optional MCP** ([tools.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/agent/tools.py), [mcp_server.py](file:///Users/diganttiwari/Documents/PlantGraph%20AI/backend/app/mcp_server.py)): Agent Cypher queries open a `read_only=True` Relate connection, call `conn.classify(query, params)` to reject non-read queries, block access to `AgentMemory`, require `$workspace_id` filtering, and reject injection patterns.

---

## 7. Knowledge Graph Schema

### Node Labels
- `Plant` (`id`, `name`, `description`)
- `Equipment` + subtype label (`Tank`, `Pump`, `Valve`, `Filter`, `Pipeline`, `Compressor`, `HeatExchanger`, `Instrument`, `ProcessUnit`):
  - `id`, `name`, `equipment_type`, `description`, `status`, `location`, `specifications`, `source_document`, `document_version`, `aliases_json`, `page`, `bbox_json`, `extraction_method`, `confidence`, `review_status`
- `Pipeline` (`id`, `name`, `source_id`, `target_id`, `status`, `description`)
- `Document` (`id`, `filename`, `document_type`, `extracted_text`, `source_path`, `ingested_at`)
- `MaintenanceRecord` (`id`, `equipment_id`, `issue`, `severity`, `status`, `reported_date`, `recommended_action`, `description`, `source_document`, `page`)
- `InspectionRecord` (`id`, `equipment_id`, `finding`, `defect`, `severity`, `status`, `inspection_date`, `recommendation`, `source_document`, `page`, `evidence`)
- `HazopHazard` & `SafetySafeguard` (`id`, `process_node`, `equipment_id`, `deviation`, `hazard`, `cause`, `consequence`, `recommendation`, `severity`, `source_document`, `page`)
- `EngineeringSpecification` (`id`, `equipment_id`, `spec_key`, `value`, `source_document`, `version`, `page`, `evidence`, `status`)
- `SafetyNote` (`id`, `equipment_id`, `title`, `hazard_type`, `severity`, `requirement`, `source_document`, `page`, `evidence`)
- `AgentMemory` *(isolated long-term memory layer)* (`id`, `workspace_id`, `user_id`, `category`, `summary`, `equipment_ids_json`, `document_names_json`, `source_threads_json`, `status`, `consolidated_count`)

### Relationships
- `(Plant)-[:HAS_EQUIPMENT]->(Equipment)`
- `(Plant)-[:HAS_PIPELINE]->(Pipeline)`
- `(Tank)-[:FEEDS {line_tag, edge_key, evidence, source_document, confidence, verified}]->(Pump)`
- `(Pump)-[:DISCHARGES_TO {line_tag, edge_key, evidence, source_document, confidence, verified}]->(Filter)`
- `(Equipment)-[:CONNECTED_TO|MEASURED_BY|CONTROLLED_BY {line_tag, edge_key, evidence, source_document, confidence, verified}]->(Equipment)`
- `(Equipment)-[:DOCUMENTED_IN]->(Document)`
- `(Equipment)-[:HAS_MAINTENANCE_RECORD]->(MaintenanceRecord)`
- `(Equipment)-[:HAS_INSPECTION_RECORD]->(InspectionRecord)`
- `(Equipment)-[:HAS_HAZARD]->(HazopHazard)-[:MITIGATED_BY]->(SafetySafeguard)`
- `(Equipment)-[:HAS_SPECIFICATION]->(EngineeringSpecification)`
- `(Equipment)-[:HAS_SAFETY_NOTE]->(SafetyNote)`
- `(MaintenanceRecord)-[:REPORTED_IN]->(Document)`
- `(AgentMemory)-[:ABOUT_EQUIPMENT]->(Equipment)` / `(AgentMemory)-[:REFERENCES_DOCUMENT]->(Document)`

---

## 8. AI Agent Workflow

```text
User Question
  → Intent Understanding & Tag Extraction (LangGraph)
  → Relate Equipment Lookup (`equipment_lookup`)
  → Relate Graph Traversal (`relationship_traversal` / `relate_graph_query`)
  → Maintenance & Provenance Lookup (`maintenance_lookup` / `document_retrieval`)
  → Evidence Verification (`conn.classify` + Relate results)
  → Evidence-Backed Answer + Highlighted Graph Path
```

When an external LLM key (`OPENAI_API_KEY` or `GEMINI_API_KEY`) is configured, LangGraph runs tool-calling synthesis over the 5 Relate tools. When no API key is configured, PlantGraph AI automatically executes a **deterministic LangGraph + Relate workflow** so the full application works out of the box with zero external API keys.

---

## 9. Demo & Hackathon Walkthrough (1–2 Minutes)

1. **Dashboard**: Show live KPIs from `./data/plantgraph.rl` (`7` equipment, `6` process relationships, `2` active maintenance issues, `6` ingested documents).
2. **AI Assistant (Core Scenario)**: Click *"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."*
   - Inspect the LangGraph steps and executed read-only Relate Cypher queries.
   - Verify the answer:
     - **P-101** is connected to **T-101** and has an **Open, High-severity** elevated vibration issue (`M-0001`, `maintenance_report_nov2026.txt` p.2).
     - **P-102** is connected to **T-101** and its record is **Closed** with a normal inspection (`M-0002`, p.3).
     - **P-201** has an **Open, Medium-severity** seal leakage issue (`M-0003`, p.4), and is **not connected to T-101** (connected to `TK-201`).
3. **Graph Explorer**: Click *"Open in Explorer"* to view the highlighted `T-101 -> P-101 / P-102` subgraph and click nodes/edges to inspect Relate properties.
4. **Document Ingestion**: Upload `sample_data/documents/synthetic_pid_drawing.pdf` to show text extraction, uncertain relationship flagging, human review, and transactional commit to Relate.
5. **CLI Verification**: Run `python backend/scripts/inspect_graph.py` to confirm data persists on disk in `./data/plantgraph.rl`.

---

## 10. Tech Stack

- **Graph Database**: Relate (`relate-db`), Cypher
- **Backend**: Python, FastAPI, LangGraph, LangChain Core/OpenAI, PyMuPDF, Pydantic, Pytest
- **Frontend**: React 18, Vite, Tailwind CSS v4, React Flow (`reactflow`), Lucide React, Axios

---

## 11. Installation Instructions

### Prerequisites
- Python 3.10+ (tested on Python 3.14)
- Node.js 18+ and npm

### Backend Setup
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Frontend Setup
```bash
cd frontend
npm install
```

---

## 12. Environment Variables

Copy `.env.example` to `.env` in the repository root if you want to customize settings or add an optional LLM key:

```bash
cp .env.example .env
```

| Variable | Default | Description |
|---|---|---|
| `RELATE_DB_PATH` | `./data/plantgraph.rl` | Persistent Relate database path |
| `RELATE_STORAGE_MODE` | `file` | Storage backend mode: `file`, `directory`, or `memory` |
| `CHECKPOINT_DB_PATH` | `./data/langgraph_checkpoints.db` | Persistent SQLite checkpoint store for LangGraph threads |
| `JWT_SECRET_KEY` | *(dev fallback)* | Secret signing key for bearer JWT tokens (override in production) |
| `UPLOAD_DIR` | `./data/uploads` | Directory for uploaded source documents |
| `SAMPLE_DATA_DIR` | `./sample_data` | Synthetic dataset folder |
| `API_PORT` | `8000` | FastAPI port |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed frontend origins |
| `OPENAI_API_KEY` | *(empty)* | Optional OpenAI/compatible API key |
| `OPENAI_BASE_URL` | *(empty)* | Optional custom OpenAI-compatible base URL |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model name when using `OPENAI_API_KEY` |
| `GEMINI_API_KEY` | *(empty)* | Optional Gemini API key |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model name |

---

## 13. Dataset Setup

Generate and seed the persistent Relate database from `sample_data/`:

```bash
backend/.venv/bin/python backend/scripts/seed_dataset.py
```

Re-running `seed_dataset.py` is idempotent (`nodes_created: 0`, `relationships_created: 0` on subsequent runs).

---

## 14. How to Run the Backend

From the project root:

```bash
cd backend
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

API docs are available at `http://localhost:8000/docs`.

---

## 15. How to Run the Frontend

In a separate terminal:

```bash
cd frontend
npm run dev
```

Open `http://localhost:5173` in your browser.

---

## 16. How to Inspect the Relate Graph

Inspect node counts, relationship counts, equipment, maintenance records, and persistence directly against `./data/plantgraph.rl`:

```bash
backend/.venv/bin/python backend/scripts/inspect_graph.py
```

Run backend tests:

```bash
backend/.venv/bin/pytest -v backend/tests/test_plantgraph_backend.py
```

---

## 17. Example Queries & Expected Results

1. **"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."**
   - `P-101` (connected via `FEEDS` line `L-101`): **Open**, **High** severity — *Elevated vibration observed at bearing housing* (`M-0001`).
   - `P-102` (connected via `FEEDS` line `L-102`): **Closed**, **Low** severity — *Routine inspection completed; no abnormality found* (`M-0002`).
   - `P-201` (connected to `TK-201`, not `T-101`): **Open**, **Medium** severity — *Seal leakage detected during inspection* (`M-0003`).
2. **"Which pumps are connected to Tank T-101?"**
   - `P-101` (Transfer Pump A) and `P-102` (Transfer Pump B).
3. **"Show the path between Tank T-101 and Filter F-101."**
   - `T-101 -[FEEDS (L-101)]-> P-101 -[DISCHARGES_TO (L-103)]-> F-101` (and `P-102` via `L-102`/`L-104`).
4. **"Find equipment associated with open high-severity maintenance records."**
   - `P-101` (`M-0001`, reported `2026-11-18`).
5. **"Which documents mention Pump P-101?"**
   - `pump_datasheet_P101.txt`, `maintenance_report_nov2026.txt`, `pid_drawing_extracted_text.txt`, `synthetic_pid_drawing.pdf`.

---

## 18. Limitations & Future Improvements

- **P&ID Vision**: PDF ingestion extracts embedded PDF text with block bounding boxes (`PyMuPDF`), non-crossing geometric drawing line traces (`get_drawings()`), and optional Tesseract OCR when installed; scanned bitmap CAD drawings without embedded vector geometry still require human confirmation for inferred connections (`uncertain`).
- **Role-Based Team Workspaces**: Currently each registered user receives a dedicated isolated workspace; adding organization-level RBAC sharing (`viewer`, `reviewer`, `admin`) across shared workspace IDs is a natural extension.
- **Time-Series Sensor Telemetry**: Link real-time vibration/pressure telemetry streams to Relate equipment nodes for predictive maintenance alerts.
