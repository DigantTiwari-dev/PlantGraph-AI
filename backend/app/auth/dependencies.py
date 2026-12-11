from __future__ import annotations

from typing import Optional, Tuple

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.security import decode_access_token
from app.auth.service import get_user_by_id, is_token_revoked
from app.database.relate_client import RelateDatabaseError, relate_client
from app.schemas.models import UserProfile

bearer_scheme = HTTPBearer(auto_error=False)


def _decode_and_verify(
    credentials: HTTPAuthorizationCredentials | None,
    requested_workspace_id: Optional[str] = None,
) -> Tuple[UserProfile, str, int]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please log in again.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = payload.get("sub")
    token_ws_id = payload.get("workspace_id")
    effective_ws_id = (requested_workspace_id or "").strip() or token_ws_id
    jti = payload.get("jti", "")
    exp = int(payload.get("exp", 0))
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        if is_token_revoked(jti, client=relate_client):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has been logged out.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        user = get_user_by_id(user_id, workspace_id=effective_ws_id, client=relate_client)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate database error: {exc}") from exc

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user, jti, exp


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_workspace_id: Optional[str] = Header(default=None),
) -> UserProfile:
    user, _, _ = _decode_and_verify(credentials, requested_workspace_id=x_workspace_id)
    return user


def get_current_session(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_workspace_id: Optional[str] = Header(default=None),
) -> Tuple[UserProfile, str, int]:
    return _decode_and_verify(credentials, requested_workspace_id=x_workspace_id)


def require_role(*allowed_roles: str):
    """FastAPI dependency enforcing live RBAC workspace roles (viewer, reviewer, admin)."""
    allowed = set(allowed_roles)

    def _checker(current_user: UserProfile = Depends(get_current_user)) -> UserProfile:
        if current_user.workspace_role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Permission denied: role '{current_user.workspace_role}' cannot perform this action "
                    f"(requires one of: {', '.join(sorted(allowed))})."
                ),
            )
        return current_user

    return _checker
