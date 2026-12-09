from __future__ import annotations

"""Optional, strictly read-only, JWT-authorized MCP tool adapter for PlantGraph AI.

Design choices:
- Preserves the FastAPI + LangGraph backend as primary interface.
- Exposes only controlled, read-only workspace-scoped capabilities (no arbitrary Cypher write access).
- Enforces the exact same JWT signature, revocation, and workspace isolation rules as REST routes.
"""

from typing import Any, Dict, Optional

import jwt

from app.agent.memory import list_memories
from app.agent.tools import (
    equipment_lookup,
    hazop_lookup,
    impact_analysis_traversal,
    maintenance_lookup,
)
from app.auth.security import decode_access_token
from app.auth.service import get_user_by_id, is_token_revoked
from app.database.relate_client import RelateClient, relate_client


class McpAuthorizationError(PermissionError):
    """Raised when an MCP invocation lacks a valid workspace-scoped token."""


def _authorize_mcp_token(token: str, client: RelateClient = relate_client):
    if not token or not token.strip():
        raise McpAuthorizationError("Bearer JWT token is required for PlantGraph MCP tools.")
    clean = token.replace("Bearer ", "", 1).strip()
    try:
        payload = decode_access_token(clean)
    except jwt.PyJWTError as exc:
        raise McpAuthorizationError(f"Invalid or expired MCP token: {exc}") from exc

    user_id = payload.get("sub")
    jti = payload.get("jti", "")
    if not user_id or is_token_revoked(jti, client=client):
        raise McpAuthorizationError("Token is invalid or has been revoked.")

    user = get_user_by_id(user_id, client=client)
    if user is None:
        raise McpAuthorizationError("Authenticated user not found.")
    return user


ALLOWED_MCP_TOOLS = {
    "plantgraph_equipment_lookup",
    "plantgraph_impact_analysis",
    "plantgraph_maintenance_lookup",
    "plantgraph_hazop_lookup",
    "plantgraph_list_memories",
}


def dispatch_mcp_tool(
    *,
    token: str,
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    """Dispatch a controlled read-only MCP tool inside the authenticated user's workspace."""
    if tool_name not in ALLOWED_MCP_TOOLS:
        raise ValueError(f"Tool '{tool_name}' is not permitted on the PlantGraph MCP surface.")

    user = _authorize_mcp_token(token, client=client)
    args = dict(arguments or {})

    # Enforce strict workspace boundary regardless of caller input
    requested_ws = args.get("workspace_id")
    if requested_ws and requested_ws != user.workspace_id:
        raise McpAuthorizationError("Cross-workspace access is forbidden via MCP.")

    ws_id = user.workspace_id
    if tool_name == "plantgraph_equipment_lookup":
        return equipment_lookup(str(args.get("query") or ""), client=client, workspace_id=ws_id)
    if tool_name == "plantgraph_impact_analysis":
        eq_id = str(args.get("equipment_id") or "").strip().upper()
        if not eq_id:
            raise ValueError("equipment_id is required.")
        return impact_analysis_traversal(
            eq_id,
            max_hops=int(args.get("max_hops") or 3),
            client=client,
            workspace_id=ws_id,
        )
    if tool_name == "plantgraph_maintenance_lookup":
        eq_ids = args.get("equipment_ids")
        return maintenance_lookup(
            equipment_ids=eq_ids,
            status=args.get("status"),
            severity=args.get("severity"),
            client=client,
            workspace_id=ws_id,
        )
    if tool_name == "plantgraph_hazop_lookup":
        return hazop_lookup(
            equipment_ids=args.get("equipment_ids"),
            severity=args.get("severity"),
            query=args.get("query"),
            client=client,
            workspace_id=ws_id,
        )
    if tool_name == "plantgraph_list_memories":
        return {
            "tool": "plantgraph_list_memories",
            "results": list_memories(
                workspace_id=ws_id,
                user_id=user.id,
                category=args.get("category"),
                client=client,
            ),
        }
    raise ValueError(f"Unhandled MCP tool '{tool_name}'.")


def create_optional_fastmcp_server():
    """Create a FastMCP instance only if the optional `mcp` SDK is installed."""
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore
    except ImportError:
        return None

    server = FastMCP("PlantGraphAI-ReadOnly")

    @server.tool()
    def plantgraph_equipment_lookup(token: str, query: str) -> Dict[str, Any]:
        return dispatch_mcp_tool(token=token, tool_name="plantgraph_equipment_lookup", arguments={"query": query})

    @server.tool()
    def plantgraph_impact_analysis(token: str, equipment_id: str, max_hops: int = 3) -> Dict[str, Any]:
        return dispatch_mcp_tool(
            token=token,
            tool_name="plantgraph_impact_analysis",
            arguments={"equipment_id": equipment_id, "max_hops": max_hops},
        )

    @server.tool()
    def plantgraph_hazop_lookup(token: str, query: str = "") -> Dict[str, Any]:
        return dispatch_mcp_tool(token=token, tool_name="plantgraph_hazop_lookup", arguments={"query": query or None})

    return server
