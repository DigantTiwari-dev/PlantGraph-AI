# Architecture Evolution Across Your 4 Stages

This diagram summarizes how **PlantGraph AI** grew layer by layer as your requirements matured from a hackathon graph demo into a governed Industrial Intelligence Platform.

```mermaid
flowchart LR
    S1["Stage 1: Core Demo\n• Relate plantgraph.rl\n• Seed + Inspect CLI\n• React Flow Explorer\n• Single-Turn Agent"]
    S2["Stage 2: Multi-Tenant App\n• JWT Auth + Workspaces\n• Multi-File Uploads\n• HITL Review Queue"]
    S3["Stage 3: Industrial Depth\n• Classifier + 8 Extractors\n• Entity Resolution + Spec Conflicts\n• 3-Layer Memory + Checkpoints\n• Failure Impact + MCP"]
    S4["Stage 4: Natural UX & Governance\n• NL Context & Clarifications\n• Multi-Step Offline Planner\n• Data & Records Manager (13 Types)\n• Dependency Impact + Archive + Audit"]

    S1 --> S2 --> S3 --> S4
```

## Key Architectural Principles Preserved Throughout

1. **Incremental Extension Without Rewrites**: Every stage extended the existing Relate (`relate-db`) + LangGraph + FastAPI + React codebase rather than discarding working components.
2. **Relate as Ground Truth**: Relate remained the core graph engine across every upgrade, with SQLite serving strictly as the operational checkpoint/token/audit store.
3. **Human Control Over Production Facts**: Neither automated extraction nor natural-language commands can silently overwrite verified specifications or permanently delete records without explicit impact preview and human confirmation.
