from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from app.auth.security import hash_password, verify_password
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import UserProfile, WorkspaceMemberItem, WorkspaceSummary

VALID_ROLES = {"viewer", "reviewer", "admin"}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthError(Exception):
    """Base authentication error."""


class DuplicateUserError(AuthError):
    """Raised when registering with an already-used email."""


class InvalidCredentialsError(AuthError):
    """Raised on invalid email/password or inactive user."""


def _normalize_email(email: str) -> str:
    cleaned = email.strip().lower()
    if not EMAIL_RE.match(cleaned):
        raise AuthError("Please enter a valid email address.")
    return cleaned


def register_user(
    *,
    email: str,
    password: str,
    full_name: str,
    workspace_name: Optional[str] = None,
    client: RelateClient = relate_client,
) -> UserProfile:
    norm_email = _normalize_email(email)
    clean_name = full_name.strip()
    if not clean_name:
        raise AuthError("Full name is required.")

    if client.store_exists():
        existing = client.execute_read(
            "MATCH (u:User {email: $email}) RETURN u.id AS id LIMIT 1",
            {"email": norm_email},
        )
        if existing:
            raise DuplicateUserError(f"An account with email '{norm_email}' already exists.")

    user_id = f"USR-{uuid.uuid4().hex[:12]}"
    workspace_id = f"WS-{uuid.uuid4().hex[:12]}"
    ws_name = (workspace_name or "").strip() or f"{clean_name}'s Plant Workspace"
    created_at = datetime.now(timezone.utc).isoformat()
    pw_hash = hash_password(password)

    client.execute_write_batch(
        [
            (
                    """
                CREATE (u:User {
                    id: $user_id,
                    email: $email,
                    full_name: $full_name,
                    password_hash: $password_hash,
                    created_at: $created_at,
                    is_active: true
                })
                CREATE (w:Workspace {
                    id: $workspace_id,
                    name: $workspace_name,
                    workspace_type: 'personal',
                    owner_user_id: $user_id,
                    created_at: $created_at
                })
                CREATE (u)-[:OWNS_WORKSPACE]->(w)
                CREATE (u)-[:MEMBER_OF {role: 'admin', joined_at: $created_at, invited_by: $user_id}]->(w)
                """,
                {
                    "user_id": user_id,
                    "email": norm_email,
                    "full_name": clean_name,
                    "password_hash": pw_hash,
                    "created_at": created_at,
                    "workspace_id": workspace_id,
                    "workspace_name": ws_name,
                },
            )
        ]
    )

    return UserProfile(
        id=user_id,
        email=norm_email,
        full_name=clean_name,
        workspace_id=workspace_id,
        workspace_name=ws_name,
        workspace_role="admin",
        workspace_type="personal",
        is_workspace_owner=True,
        created_at=created_at,
    )


def authenticate_user(
    *,
    email: str,
    password: str,
    client: RelateClient = relate_client,
) -> UserProfile:
    norm_email = _normalize_email(email)
    if not client.store_exists():
        raise InvalidCredentialsError("Invalid email or password.")

    rows = client.execute_read(
        """
        MATCH (u:User {email: $email})-[:OWNS_WORKSPACE]->(w:Workspace)
        RETURN u.id AS id, u.email AS email, u.full_name AS full_name,
               u.password_hash AS password_hash, u.is_active AS is_active,
               u.created_at AS created_at,
               w.id AS workspace_id, w.name AS workspace_name,
               coalesce(w.workspace_type, 'personal') AS workspace_type,
               coalesce(w.owner_user_id, u.id) AS owner_user_id
        LIMIT 1
        """,
        {"email": norm_email},
    )
    if not rows:
        raise InvalidCredentialsError("Invalid email or password.")

    row = rows[0]
    if not row.get("is_active", True):
        raise InvalidCredentialsError("Account is disabled.")
    if not verify_password(password, row["password_hash"]):
        raise InvalidCredentialsError("Invalid email or password.")

    return UserProfile(
        id=row["id"],
        email=row["email"],
        full_name=row["full_name"],
        workspace_id=row["workspace_id"],
        workspace_name=row["workspace_name"],
        workspace_role="admin",
        workspace_type=row.get("workspace_type") or "personal",
        is_workspace_owner=True,
        created_at=row.get("created_at"),
    )


def get_user_by_id(
    user_id: str,
    workspace_id: Optional[str] = None,
    client: RelateClient = relate_client,
) -> Optional[UserProfile]:
    """
    Resolve an authenticated user and verify live workspace membership & RBAC role in Relate.
    Raises PermissionError if user exists but is not an authorized member of requested workspace_id.
    """
    if not client.store_exists():
        return None

    user_rows = client.execute_read(
        """
        MATCH (u:User {id: $user_id})
        RETURN u.id AS id, u.email AS email, u.full_name AS full_name,
               u.is_active AS is_active, u.created_at AS created_at
        LIMIT 1
        """,
        {"user_id": user_id},
    )
    if not user_rows:
        return None
    u = user_rows[0]
    if not u.get("is_active", True):
        return None

    if workspace_id:
        mem_rows = client.execute_read(
            """
            MATCH (u:User {id: $user_id})-[m:MEMBER_OF]->(w:Workspace {id: $workspace_id})
            RETURN w.id AS workspace_id, w.name AS workspace_name,
                   coalesce(w.workspace_type, 'personal') AS workspace_type,
                   coalesce(w.owner_user_id, '') AS owner_user_id,
                   coalesce(m.role, 'viewer') AS role
            LIMIT 1
            """,
            {"user_id": user_id, "workspace_id": workspace_id},
        )
        if mem_rows:
            wr = mem_rows[0]
            return UserProfile(
                id=u["id"],
                email=u["email"],
                full_name=u["full_name"],
                workspace_id=wr["workspace_id"],
                workspace_name=wr["workspace_name"],
                workspace_role=wr["role"] if wr["role"] in VALID_ROLES else "viewer",
                workspace_type=wr["workspace_type"],
                is_workspace_owner=(wr["owner_user_id"] == u["id"]),
                created_at=u.get("created_at"),
            )
        own_rows = client.execute_read(
            """
            MATCH (u:User {id: $user_id})-[:OWNS_WORKSPACE]->(w:Workspace {id: $workspace_id})
            RETURN w.id AS workspace_id, w.name AS workspace_name,
                   coalesce(w.workspace_type, 'personal') AS workspace_type
            LIMIT 1
            """,
            {"user_id": user_id, "workspace_id": workspace_id},
        )
        if own_rows:
            wr = own_rows[0]
            return UserProfile(
                id=u["id"],
                email=u["email"],
                full_name=u["full_name"],
                workspace_id=wr["workspace_id"],
                workspace_name=wr["workspace_name"],
                workspace_role="admin",
                workspace_type=wr["workspace_type"],
                is_workspace_owner=True,
                created_at=u.get("created_at"),
            )
        raise PermissionError(f"User is not an authorized member of workspace '{workspace_id}'.")

    # Fallback default workspace when no workspace_id specified
    default_rows = client.execute_read(
        """
        MATCH (u:User {id: $user_id})-[:OWNS_WORKSPACE]->(w:Workspace)
        RETURN w.id AS workspace_id, w.name AS workspace_name,
               coalesce(w.workspace_type, 'personal') AS workspace_type
        LIMIT 1
        """,
        {"user_id": user_id},
    )
    if not default_rows:
        return None
    wr = default_rows[0]
    return UserProfile(
        id=u["id"],
        email=u["email"],
        full_name=u["full_name"],
        workspace_id=wr["workspace_id"],
        workspace_name=wr["workspace_name"],
        workspace_role="admin",
        workspace_type=wr["workspace_type"],
        is_workspace_owner=True,
        created_at=u.get("created_at"),
    )


def list_user_workspaces(user_id: str, client: RelateClient = relate_client) -> List[WorkspaceSummary]:
    if not client.store_exists():
        return []
    mem_rows = client.execute_read(
        """
        MATCH (u:User {id: $user_id})-[m:MEMBER_OF]->(w:Workspace)
        RETURN w.id AS id, w.name AS name,
               coalesce(w.workspace_type, 'personal') AS workspace_type,
               coalesce(w.owner_user_id, $user_id) AS owner_user_id,
               coalesce(m.role, 'viewer') AS role,
               w.created_at AS created_at
        """,
        {"user_id": user_id},
    )
    own_rows = client.execute_read(
        """
        MATCH (u:User {id: $user_id})-[:OWNS_WORKSPACE]->(w:Workspace)
        RETURN w.id AS id, w.name AS name,
               coalesce(w.workspace_type, 'personal') AS workspace_type,
               coalesce(w.owner_user_id, $user_id) AS owner_user_id,
               'admin' AS role,
               w.created_at AS created_at
        """,
        {"user_id": user_id},
    )
    merged: Dict[str, Dict] = {}
    for row in [*own_rows, *mem_rows]:
        wid = row["id"]
        if wid not in merged:
            merged[wid] = dict(row)
        else:
            # Prefer explicit MEMBER_OF role for team memberships, admin if owner
            merged[wid]["role"] = row["role"]

    out: List[WorkspaceSummary] = []
    for wid, info in merged.items():
        cnt_rows = client.execute_read(
            "MATCH (:User)-[m:MEMBER_OF]->(w:Workspace {id: $wid}) RETURN count(m) AS cnt",
            {"wid": wid},
        )
        mcnt = max(1, int(cnt_rows[0]["cnt"]) if cnt_rows else 1)
        out.append(
            WorkspaceSummary(
                id=wid,
                name=info["name"],
                workspace_type=info["workspace_type"],
                owner_user_id=info["owner_user_id"],
                role=info["role"] if info["role"] in VALID_ROLES else "viewer",
                is_owner=(info["owner_user_id"] == user_id),
                member_count=mcnt,
                created_at=info.get("created_at"),
            )
        )
    out.sort(key=lambda w: (0 if w.workspace_type == "personal" else 1, w.name.lower()))
    return out


def create_team_workspace(
    *,
    owner_user_id: str,
    name: str,
    client: RelateClient = relate_client,
) -> WorkspaceSummary:
    clean_name = name.strip()
    if len(clean_name) < 2:
        raise AuthError("Team workspace name must be at least 2 characters.")
    workspace_id = f"TEAM-{uuid.uuid4().hex[:10].upper()}"
    created_at = datetime.now(timezone.utc).isoformat()
    client.execute_write_batch(
        [
            (
                """
                MATCH (u:User {id: $owner_user_id})
                CREATE (w:Workspace {
                    id: $workspace_id,
                    name: $name,
                    workspace_type: 'team',
                    owner_user_id: $owner_user_id,
                    created_at: $created_at
                })
                CREATE (u)-[:OWNS_WORKSPACE]->(w)
                CREATE (u)-[:MEMBER_OF {role: 'admin', joined_at: $created_at, invited_by: $owner_user_id}]->(w)
                """,
                {
                    "owner_user_id": owner_user_id,
                    "workspace_id": workspace_id,
                    "name": clean_name,
                    "created_at": created_at,
                },
            )
        ]
    )
    return WorkspaceSummary(
        id=workspace_id,
        name=clean_name,
        workspace_type="team",
        owner_user_id=owner_user_id,
        role="admin",
        is_owner=True,
        member_count=1,
        created_at=created_at,
    )


def _assert_workspace_admin(workspace_id: str, acting_user_id: str, client: RelateClient) -> Dict:
    profile = get_user_by_id(acting_user_id, workspace_id=workspace_id, client=client)
    if profile is None or profile.workspace_role != "admin":
        raise PermissionError("Administrator role is required for workspace member management.")
    ws_rows = client.execute_read(
        """
        MATCH (w:Workspace {id: $wid})
        RETURN w.id AS id, w.name AS name,
               coalesce(w.workspace_type, 'personal') AS workspace_type,
               coalesce(w.owner_user_id, '') AS owner_user_id
        LIMIT 1
        """,
        {"wid": workspace_id},
    )
    if not ws_rows:
        raise AuthError(f"Workspace '{workspace_id}' not found.")
    return ws_rows[0]


def list_workspace_members(
    *,
    workspace_id: str,
    acting_user_id: str,
    client: RelateClient = relate_client,
) -> List[WorkspaceMemberItem]:
    # Must belong to this workspace to view members
    profile = get_user_by_id(acting_user_id, workspace_id=workspace_id, client=client)
    if profile is None:
        raise PermissionError("Not authorized to view this workspace.")
    ws_rows = client.execute_read(
        "MATCH (w:Workspace {id: $wid}) RETURN coalesce(w.owner_user_id, '') AS owner_user_id LIMIT 1",
        {"wid": workspace_id},
    )
    owner_id = ws_rows[0]["owner_user_id"] if ws_rows else ""

    mem_rows = client.execute_read(
        """
        MATCH (u:User)-[m:MEMBER_OF]->(w:Workspace {id: $wid})
        RETURN u.id AS user_id, u.email AS email, u.full_name AS full_name,
               coalesce(m.role, 'viewer') AS role, m.joined_at AS joined_at, m.invited_by AS invited_by
        """,
        {"wid": workspace_id},
    )
    own_rows = client.execute_read(
        """
        MATCH (u:User)-[:OWNS_WORKSPACE]->(w:Workspace {id: $wid})
        RETURN u.id AS user_id, u.email AS email, u.full_name AS full_name,
               'admin' AS role, w.created_at AS joined_at, u.id AS invited_by
        """,
        {"wid": workspace_id},
    )
    by_uid: Dict[str, WorkspaceMemberItem] = {}
    for r in [*own_rows, *mem_rows]:
        uid = r["user_id"]
        by_uid[uid] = WorkspaceMemberItem(
            user_id=uid,
            email=r["email"],
            full_name=r["full_name"],
            role=r["role"] if r["role"] in VALID_ROLES else "viewer",
            is_owner=(uid == owner_id),
            joined_at=r.get("joined_at"),
            invited_by=r.get("invited_by"),
        )
    return sorted(by_uid.values(), key=lambda m: (0 if m.is_owner else 1, m.full_name.lower()))


def invite_workspace_member(
    *,
    workspace_id: str,
    acting_user_id: str,
    invitee_email: str,
    role: str,
    client: RelateClient = relate_client,
) -> WorkspaceMemberItem:
    ws_info = _assert_workspace_admin(workspace_id, acting_user_id, client)
    if role not in VALID_ROLES:
        raise AuthError(f"Unsupported role '{role}'. Must be one of {sorted(VALID_ROLES)}.")
    norm_email = _normalize_email(invitee_email)
    user_rows = client.execute_read(
        "MATCH (u:User {email: $email}) RETURN u.id AS id, u.email AS email, u.full_name AS full_name LIMIT 1",
        {"email": norm_email},
    )
    if not user_rows:
        raise AuthError(f"No registered user found with email '{norm_email}'.")
    target = user_rows[0]
    now = datetime.now(timezone.utc).isoformat()
    client.execute_write_batch(
        [
            (
                """
                MATCH (u:User {id: $uid}), (w:Workspace {id: $wid})
                MERGE (u)-[m:MEMBER_OF]->(w)
                SET m.role = $role,
                    m.joined_at = coalesce(m.joined_at, $now),
                    m.invited_by = $invited_by
                """,
                {
                    "uid": target["id"],
                    "wid": workspace_id,
                    "role": role,
                    "now": now,
                    "invited_by": acting_user_id,
                },
            )
        ]
    )
    return WorkspaceMemberItem(
        user_id=target["id"],
        email=target["email"],
        full_name=target["full_name"],
        role=role,
        is_owner=(target["id"] == ws_info["owner_user_id"]),
        joined_at=now,
        invited_by=acting_user_id,
    )


def update_member_role(
    *,
    workspace_id: str,
    acting_user_id: str,
    target_user_id: str,
    new_role: str,
    client: RelateClient = relate_client,
) -> WorkspaceMemberItem:
    ws_info = _assert_workspace_admin(workspace_id, acting_user_id, client)
    if new_role not in VALID_ROLES:
        raise AuthError(f"Invalid role '{new_role}'.")
    if target_user_id == ws_info["owner_user_id"] and new_role != "admin":
        raise AuthError("Workspace owner cannot be demoted below admin without transferring ownership first.")

    rows = client.execute_read(
        """
        MATCH (u:User {id: $uid})-[m:MEMBER_OF]->(w:Workspace {id: $wid})
        RETURN u.id AS user_id, u.email AS email, u.full_name AS full_name,
               m.joined_at AS joined_at, m.invited_by AS invited_by
        LIMIT 1
        """,
        {"uid": target_user_id, "wid": workspace_id},
    )
    if not rows:
        raise AuthError(f"Member '{target_user_id}' not found in workspace '{workspace_id}'.")
    client.execute_write_batch(
        [
            (
                """
                MATCH (u:User {id: $uid})-[m:MEMBER_OF]->(w:Workspace {id: $wid})
                SET m.role = $role
                """,
                {"uid": target_user_id, "wid": workspace_id, "role": new_role},
            )
        ]
    )
    r = rows[0]
    return WorkspaceMemberItem(
        user_id=r["user_id"],
        email=r["email"],
        full_name=r["full_name"],
        role=new_role,
        is_owner=(target_user_id == ws_info["owner_user_id"]),
        joined_at=r.get("joined_at"),
        invited_by=r.get("invited_by"),
    )


def remove_or_leave_member(
    *,
    workspace_id: str,
    acting_user_id: str,
    target_user_id: str,
    client: RelateClient = relate_client,
) -> None:
    ws_rows = client.execute_read(
        """
        MATCH (w:Workspace {id: $wid})
        RETURN w.id AS id, coalesce(w.workspace_type, 'personal') AS workspace_type,
               coalesce(w.owner_user_id, '') AS owner_user_id
        LIMIT 1
        """,
        {"wid": workspace_id},
    )
    if not ws_rows:
        raise AuthError(f"Workspace '{workspace_id}' not found.")
    ws_info = ws_rows[0]

    if acting_user_id != target_user_id:
        _assert_workspace_admin(workspace_id, acting_user_id, client)
    else:
        # Must be a member to leave
        get_user_by_id(acting_user_id, workspace_id=workspace_id, client=client)

    if target_user_id == ws_info["owner_user_id"]:
        raise AuthError("Workspace owner cannot leave or be removed without transferring ownership (or deleting the team workspace).")

    client.execute_write_batch(
        [
            (
                """
                MATCH (u:User {id: $uid})-[m:MEMBER_OF]->(w:Workspace {id: $wid})
                DELETE m
                """,
                {"uid": target_user_id, "wid": workspace_id},
            )
        ]
    )


def transfer_workspace_ownership(
    *,
    workspace_id: str,
    acting_user_id: str,
    new_owner_user_id: str,
    client: RelateClient = relate_client,
) -> None:
    ws_info = _assert_workspace_admin(workspace_id, acting_user_id, client)
    if ws_info["owner_user_id"] != acting_user_id:
        raise PermissionError("Only the current workspace owner can transfer ownership.")
    # Verify target is already a member
    mem = client.execute_read(
        "MATCH (u:User {id: $uid})-[m:MEMBER_OF]->(w:Workspace {id: $wid}) RETURN u.id AS id LIMIT 1",
        {"uid": new_owner_user_id, "wid": workspace_id},
    )
    if not mem:
        raise AuthError("New owner must already be a member of the workspace.")
    client.execute_write_batch(
        [
            (
                """
                MATCH (old:User {id: $old_uid})-[r:OWNS_WORKSPACE]->(w:Workspace {id: $wid})
                DELETE r
                """,
                {"old_uid": acting_user_id, "wid": workspace_id},
            ),
            (
                """
                MATCH (new_u:User {id: $new_uid}), (w:Workspace {id: $wid})
                SET w.owner_user_id = $new_uid
                MERGE (new_u)-[:OWNS_WORKSPACE]->(w)
                MERGE (new_u)-[m:MEMBER_OF]->(w)
                SET m.role = 'admin'
                """,
                {"new_uid": new_owner_user_id, "wid": workspace_id},
            ),
        ]
    )


def delete_team_workspace(
    *,
    workspace_id: str,
    acting_user_id: str,
    client: RelateClient = relate_client,
) -> None:
    ws_info = _assert_workspace_admin(workspace_id, acting_user_id, client)
    if ws_info["workspace_type"] != "team":
        raise AuthError("Personal default workspaces cannot be deleted.")
    if ws_info["owner_user_id"] != acting_user_id:
        raise PermissionError("Only the team workspace owner can delete the workspace.")
    client.execute_write_batch(
        [
            (
                "MATCH (u:User)-[r:MEMBER_OF|OWNS_WORKSPACE]->(w:Workspace {id: $wid}) DELETE r",
                {"wid": workspace_id},
            ),
            (
                "MATCH (w:Workspace {id: $wid}) DETACH DELETE w",
                {"wid": workspace_id},
            ),
        ]
    )


def revoke_token(jti: str, exp: int, client: RelateClient = relate_client) -> None:
    if not jti:
        return
    client.execute_write_batch(
        [
            (
                """
                MERGE (t:RevokedToken {jti: $jti})
                SET t.exp = $exp,
                    t.revoked_at = $revoked_at
                """,
                {
                    "jti": jti,
                    "exp": int(exp),
                    "revoked_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        ]
    )


def is_token_revoked(jti: str, client: RelateClient = relate_client) -> bool:
    if not jti or not client.store_exists():
        return False
    rows = client.execute_read(
        "MATCH (t:RevokedToken {jti: $jti}) RETURN t.jti AS jti LIMIT 1",
        {"jti": jti},
    )
    return len(rows) > 0
