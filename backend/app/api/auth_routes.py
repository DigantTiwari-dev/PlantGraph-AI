from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.auth.dependencies import get_current_session, get_current_user
from app.auth.security import create_access_token
from app.auth.service import (
    AuthError,
    DuplicateUserError,
    InvalidCredentialsError,
    authenticate_user,
    register_user,
    revoke_token,
)
from app.database.relate_client import RelateDatabaseError, relate_client
from app.schemas.models import (
    TokenResponse,
    UserLoginRequest,
    UserProfile,
    UserRegisterRequest,
)

auth_router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@auth_router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: UserRegisterRequest):
    try:
        user = register_user(
            email=payload.email,
            password=payload.password,
            full_name=payload.full_name,
            workspace_name=payload.workspace_name,
            client=relate_client,
        )
    except DuplicateUserError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate database unavailable: {exc}") from exc

    token, expires_in, _ = create_access_token(
        user_id=user.id,
        email=user.email,
        workspace_id=user.workspace_id,
    )
    return TokenResponse(access_token=token, expires_in=expires_in, user=user)


@auth_router.post("/login", response_model=TokenResponse)
def login(payload: UserLoginRequest):
    try:
        user = authenticate_user(
            email=payload.email,
            password=payload.password,
            client=relate_client,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate database unavailable: {exc}") from exc

    token, expires_in, _ = create_access_token(
        user_id=user.id,
        email=user.email,
        workspace_id=user.workspace_id,
    )
    return TokenResponse(access_token=token, expires_in=expires_in, user=user)


@auth_router.post("/logout")
def logout(session=Depends(get_current_session)):
    user, jti, exp = session
    try:
        revoke_token(jti, exp, client=relate_client)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate database unavailable: {exc}") from exc
    return {"status": "logged_out", "user_id": user.id}


@auth_router.get("/me", response_model=UserProfile)
def me(current_user: UserProfile = Depends(get_current_user)):
    return current_user
