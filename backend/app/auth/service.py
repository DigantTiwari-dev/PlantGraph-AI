from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.auth.security import hash_password, verify_password
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import UserProfile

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

    if client.db_path.exists():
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
                    owner_user_id: $user_id,
                    created_at: $created_at
                })
                CREATE (u)-[:OWNS_WORKSPACE]->(w)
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
        created_at=created_at,
    )


def authenticate_user(
    *,
    email: str,
    password: str,
    client: RelateClient = relate_client,
) -> UserProfile:
    norm_email = _normalize_email(email)
    if not client.db_path.exists():
        raise InvalidCredentialsError("Invalid email or password.")

    rows = client.execute_read(
        """
        MATCH (u:User {email: $email})-[:OWNS_WORKSPACE]->(w:Workspace)
        RETURN u.id AS id, u.email AS email, u.full_name AS full_name,
               u.password_hash AS password_hash, u.is_active AS is_active,
               u.created_at AS created_at,
               w.id AS workspace_id, w.name AS workspace_name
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
        created_at=row.get("created_at"),
    )


def get_user_by_id(user_id: str, client: RelateClient = relate_client) -> Optional[UserProfile]:
    if not client.db_path.exists():
        return None
    rows = client.execute_read(
        """
        MATCH (u:User {id: $user_id})-[:OWNS_WORKSPACE]->(w:Workspace)
        RETURN u.id AS id, u.email AS email, u.full_name AS full_name,
               u.is_active AS is_active, u.created_at AS created_at,
               w.id AS workspace_id, w.name AS workspace_name
        LIMIT 1
        """,
        {"user_id": user_id},
    )
    if not rows:
        return None
    row = rows[0]
    if not row.get("is_active", True):
        return None
    return UserProfile(
        id=row["id"],
        email=row["email"],
        full_name=row["full_name"],
        workspace_id=row["workspace_id"],
        workspace_name=row["workspace_name"],
        created_at=row.get("created_at"),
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
    if not jti or not client.db_path.exists():
        return False
    rows = client.execute_read(
        "MATCH (t:RevokedToken {jti: $jti}) RETURN t.jti AS jti LIMIT 1",
        {"jti": jti},
    )
    return len(rows) > 0
