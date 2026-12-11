from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.auth.dependencies import get_current_session, get_current_user
from app.auth.security import create_access_token
from app.auth.service import (
    AuthError,
    DuplicateUserError,
    InvalidCredentialsError,
    authenticate_user,
    create_team_workspace,
    delete_team_workspace,
    get_user_by_id,
    invite_workspace_member,
    list_user_workspaces,
    list_workspace_members,
    register_user,
    remove_or_leave_member,
    revoke_token,
    transfer_workspace_ownership,
    update_member_role,
)
from app.database.relate_client import RelateDatabaseError, relate_client
from app.schemas.models import (
    TokenResponse,
    UserLoginRequest,
    UserProfile,
    UserRegisterRequest,
    WorkspaceCreateRequest,
    WorkspaceInviteRequest,
    WorkspaceMemberItem,
    WorkspaceMemberRoleUpdateRequest,
    WorkspaceSummary,
    WorkspaceTransferOwnershipRequest,
)

auth_router = APIRouter(prefix="/api/auth", tags=["Authentication"])
workspace_router = APIRouter(prefix="/api/workspaces", tags=["Team Workspaces & RBAC"])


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


@workspace_router.get("", response_model=list[WorkspaceSummary])
def get_my_workspaces(current_user: UserProfile = Depends(get_current_user)):
    return list_user_workspaces(current_user.id, client=relate_client)


@workspace_router.post("", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreateRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        ws = create_team_workspace(
            owner_user_id=current_user.id,
            name=payload.name,
            client=relate_client,
        )
        updated_user = get_user_by_id(current_user.id, workspace_id=ws.id, client=relate_client)
        if updated_user is None:
            raise HTTPException(status_code=500, detail="Failed to resolve created workspace.")
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token, expires_in, _ = create_access_token(
        user_id=updated_user.id,
        email=updated_user.email,
        workspace_id=updated_user.workspace_id,
    )
    return TokenResponse(access_token=token, expires_in=expires_in, user=updated_user)


@workspace_router.post("/{workspace_id}/switch", response_model=TokenResponse)
def switch_active_workspace(
    workspace_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        updated_user = get_user_by_id(current_user.id, workspace_id=workspace_id, client=relate_client)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if updated_user is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    token, expires_in, _ = create_access_token(
        user_id=updated_user.id,
        email=updated_user.email,
        workspace_id=updated_user.workspace_id,
    )
    return TokenResponse(access_token=token, expires_in=expires_in, user=updated_user)


@workspace_router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberItem])
def get_members(
    workspace_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return list_workspace_members(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            client=relate_client,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@workspace_router.post("/{workspace_id}/invite", response_model=WorkspaceMemberItem)
def invite_member(
    workspace_id: str,
    payload: WorkspaceInviteRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return invite_workspace_member(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            invitee_email=payload.email,
            role=payload.role,
            client=relate_client,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@workspace_router.patch("/{workspace_id}/members/{member_user_id}", response_model=WorkspaceMemberItem)
def change_member_role(
    workspace_id: str,
    member_user_id: str,
    payload: WorkspaceMemberRoleUpdateRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return update_member_role(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            target_user_id=member_user_id,
            new_role=payload.role,
            client=relate_client,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@workspace_router.delete("/{workspace_id}/members/{member_user_id}")
def remove_member(
    workspace_id: str,
    member_user_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        remove_or_leave_member(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            target_user_id=member_user_id,
            client=relate_client,
        )
        return {"status": "removed", "workspace_id": workspace_id, "user_id": member_user_id}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@workspace_router.delete("/{workspace_id}/leave")
def leave_team_workspace(
    workspace_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        remove_or_leave_member(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            target_user_id=current_user.id,
            client=relate_client,
        )
        return {"status": "left", "workspace_id": workspace_id}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@workspace_router.post("/{workspace_id}/transfer-ownership")
def transfer_ownership(
    workspace_id: str,
    payload: WorkspaceTransferOwnershipRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        transfer_workspace_ownership(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            new_owner_user_id=payload.new_owner_user_id,
            client=relate_client,
        )
        return {"status": "transferred", "workspace_id": workspace_id, "new_owner_user_id": payload.new_owner_user_id}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@workspace_router.delete("/{workspace_id}")
def remove_workspace(
    workspace_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        delete_team_workspace(
            workspace_id=workspace_id,
            acting_user_id=current_user.id,
            client=relate_client,
        )
        return {"status": "deleted", "workspace_id": workspace_id}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
