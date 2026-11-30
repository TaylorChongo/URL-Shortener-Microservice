from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError

from app.config import ACCESS_TOKEN_MINUTES, LOGIN_RATE_LIMIT
from app.dependencies import get_user_repository, oauth2_scheme
from app.rate_limit import limiter
from app.repositories import UserRepository
from app.routers.helpers import API_PREFIX
from app.schemas import (
    AccessTokenResponse,
    ErrorResponse,
    RefreshRequest,
    TokenResponse,
    UserCreate,
    UserRead,
    ValidationErrorResponse,
)
from app.security import (
    InvalidTokenError,
    create_access_token,
    create_refresh_token,
    hash_password,
    read_token,
    revoke_token,
    verify_password,
)

# ---------- /api/v1/auth: register, login, refresh, logout ----------

auth_router = APIRouter(prefix=f"{API_PREFIX}/auth", tags=["auth"])


@auth_router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new account",
    description=(
        "Send an email and a password (8 to 72 characters). The password is stored hashed, never as plain text. "
        f"Rate limited per visitor address ({LOGIN_RATE_LIMIT})."
    ),
    responses={
        409: {"model": ErrorResponse, "description": "This email is already registered"},
        429: {"model": ErrorResponse, "description": "Too many registration attempts: wait before trying again"},
        422: {"model": ValidationErrorResponse, "description": "The email or password is not valid"},
    },
)
@limiter.limit(LOGIN_RATE_LIMIT)
def register(
    request: Request,
    body: UserCreate,
    users: UserRepository = Depends(get_user_repository),
) -> UserRead:
    email = body.email.lower()

    if users.get_by_email(email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already registered")

    try:
        user = users.create(email=email, hashed_password=hash_password(body.password))
    except IntegrityError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already registered")

    return user


@auth_router.post(
    "/login",
    response_model=TokenResponse,
    summary="Log in and receive an access token and a refresh token",
    description=(
        "Send your email (in the 'username' field, as the OAuth2 standard names it) and your password "
        "as form data. You get an access token (valid 30 minutes) to send with every request, and a "
        "refresh token (valid 7 days) to get new access tokens. In Swagger, use the 'Authorize' button: "
        "it logs in through this endpoint and keeps the token for you. "
        "At most 5 attempts per minute from the same address (then 429)."
    ),
    responses={
        401: {"model": ErrorResponse, "description": "The email or password is incorrect"},
        403: {"model": ErrorResponse, "description": "The account is disabled"},
        429: {"model": ErrorResponse, "description": "Too many login attempts: wait a minute"},
    },
)
@limiter.limit(LOGIN_RATE_LIMIT)  # counts every attempt, right or wrong, per visitor address
def login(
    request: Request,  # slowapi reads the visitor's address from it
    form: OAuth2PasswordRequestForm = Depends(),
    users: UserRepository = Depends(get_user_repository),
) -> TokenResponse:
    user = users.get_by_email(form.username.lower())

    # same message for "unknown email" and "wrong password", so nobody can find out who has an account
    if user is None or not verify_password(form.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account is disabled")

    return TokenResponse(
        access_token=create_access_token(user.id),
        refresh_token=create_refresh_token(user.id),
        expires_in=ACCESS_TOKEN_MINUTES * 60,
    )


@auth_router.post(
    "/refresh",
    response_model=AccessTokenResponse,
    summary="Get a new access token",
    description="Send the refresh token you got at login. You get a new access token, without typing your password again.",
    responses={
        401: {"model": ErrorResponse, "description": "The refresh token is invalid or has expired: log in again"},
        403: {"model": ErrorResponse, "description": "The account is disabled"},
    },
)
def refresh(
    body: RefreshRequest,
    users: UserRepository = Depends(get_user_repository),
) -> AccessTokenResponse:
    try:
        user_id = read_token(body.refresh_token, expected_type="refresh")
    except InvalidTokenError as error:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(error))

    user = users.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account is disabled")

    return AccessTokenResponse(access_token=create_access_token(user.id), expires_in=ACCESS_TOKEN_MINUTES * 60)


@auth_router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out: cancel your access token and refresh token",
    description=(
        "Send your access token (Authorization header, as usual) and your refresh token in the body. "
        "Both stop working immediately: they go on a blacklist in Redis until they would have expired anyway."
    ),
    responses={
        401: {"model": ErrorResponse, "description": "A token is invalid, expired, already revoked, or belongs to another account"},
    },
)
def logout(
    body: RefreshRequest,
    access_token: str = Depends(oauth2_scheme),  # the token from "Authorization: Bearer ..."
) -> Response:
    try:
        # check both tokens first, so we never cancel only one of them
        access_user_id = read_token(access_token, expected_type="access")
        refresh_user_id = read_token(body.refresh_token, expected_type="refresh")
        if access_user_id != refresh_user_id:
            raise InvalidTokenError("The refresh token belongs to another account")

        revoke_token(access_token, expected_type="access")
        revoke_token(body.refresh_token, expected_type="refresh")
    except InvalidTokenError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(error),
            headers={"WWW-Authenticate": "Bearer"},
        )

    return Response(status_code=status.HTTP_204_NO_CONTENT)
