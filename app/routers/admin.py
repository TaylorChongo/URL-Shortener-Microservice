from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import get_user_repository, require_admin
from app.models import User
from app.repositories import UserRepository
from app.routers.helpers import API_PREFIX, NOT_LOGGED_IN
from app.schemas import AdminUserUpdate, ErrorResponse, UserRead

# ---------- /api/v1/admin (admins only) ----------
# Every route in this router goes through require_admin first: not an admin -> 403.

admin_router = APIRouter(prefix=f"{API_PREFIX}/admin", tags=["admin"])
ADMINS_ONLY = {403: {"model": ErrorResponse, "description": "You are not an admin"}}


@admin_router.get(
    "/users",
    response_model=list[UserRead],
    summary="List all users (admins only)",
    responses={**NOT_LOGGED_IN, **ADMINS_ONLY},
)
def list_users(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    admin: User = Depends(require_admin),
    users: UserRepository = Depends(get_user_repository),
) -> list[UserRead]:
    return users.list_all(limit=limit, offset=offset)


@admin_router.patch(
    "/users/{user_id}",
    response_model=UserRead,
    summary="Change a user's tier or switch their account on/off (admins only)",
    description=(
        "Send tier (free, premium or admin) and/or is_active. is_premium follows the tier automatically. "
        "An admin cannot demote or disable their own account, and the last active admin can never be "
        "demoted or disabled, so the system always keeps an admin."
    ),
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Nothing to change, you tried to demote/disable yourself, or this is the last active admin",
        },
        **NOT_LOGGED_IN,
        **ADMINS_ONLY,
        404: {"model": ErrorResponse, "description": "No user with this id"},
    },
)
def update_user(
    user_id: int,
    body: AdminUserUpdate,
    admin: User = Depends(require_admin),
    users: UserRepository = Depends(get_user_repository),
) -> UserRead:
    user = users.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not body.model_fields_set:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Send tier and/or is_active")

    # keep only the values that really differ from what is stored now
    changes = {}
    for field_name, value in body.model_dump(exclude_unset=True).items():
        if getattr(user, field_name) != value:
            changes[field_name] = value
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nothing to update: the values you sent are the same as the current ones",
        )

    if user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot change your own tier or disable your own account",
        )

    # Does this change take admin rights away? (demoted to free/premium, or switched off)
    is_admin_now = user.tier == "admin" and user.is_active
    is_admin_after = changes.get("tier", user.tier) == "admin" and changes.get("is_active", user.is_active)
    if is_admin_now and not is_admin_after:
        if users.lock_and_count_active_admins() <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This is the last active admin: the system must keep at least one",
            )

    return users.update(user, changes)
