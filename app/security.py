import uuid
from datetime import datetime, timedelta, timezone

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher

from app.config import ACCESS_TOKEN_MINUTES, JWT_SECRET_KEY, REFRESH_TOKEN_DAYS
from app.redis_client import redis_client

password_hash = PasswordHash((BcryptHasher(),))

JWT_ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


# ---------- JWT tokens ----------

class InvalidTokenError(Exception):
    pass


def create_token(user_id: int, token_type: str, lifetime: timedelta) -> str:
    now = datetime.now(timezone.utc)
    content = {
        "sub": str(user_id),  # "subject": who the token belongs to
        "type": token_type,   # "access" or "refresh", so one can't be used as the other
        "jti": uuid.uuid4().hex,  # "JWT ID": a unique id, so logout can name exactly this token
        "iat": now,           # issued at
        "exp": now + lifetime,  # expires at: PyJWT refuses the token after this moment
    }
    return jwt.encode(content, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def create_access_token(user_id: int) -> str:
    return create_token(user_id, "access", timedelta(minutes=ACCESS_TOKEN_MINUTES))


def create_refresh_token(user_id: int) -> str:
    return create_token(user_id, "refresh", timedelta(days=REFRESH_TOKEN_DAYS))


def decode_token(token: str, expected_type: str) -> dict:
    """Check the signature, the expiry, the type and the logout list, then return the token's content."""
    try:
        content = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise InvalidTokenError("Token has expired")
    except jwt.InvalidTokenError:
        raise InvalidTokenError("Invalid token")

    if content.get("type") != expected_type:
        raise InvalidTokenError(f"Wrong token type: expected the {expected_type} token")

    # tokens made before logout existed have no id, so they could never be revoked: refuse them
    jti = content.get("jti")
    if jti is None:
        raise InvalidTokenError("Invalid token")

    # logged out? (the blacklist lives in Redis, shared by every worker)
    if redis_client.exists(f"revoked:{jti}"):
        raise InvalidTokenError("Token has been revoked")

    return content


def read_token(token: str, expected_type: str) -> int:
    """Check the token (see decode_token), then return the user id."""
    content = decode_token(token, expected_type)
    return int(content["sub"])


def revoke_token(token: str, expected_type: str) -> None:
    """Put the token on the blacklist until it expires."""
    content = decode_token(token, expected_type)

    # keep the note only while the token could still work; after "exp" the token is refused anyway
    seconds_left = content["exp"] - int(datetime.now(timezone.utc).timestamp())
    if seconds_left > 0:
        redis_client.set(f"revoked:{content['jti']}", "1", ex=seconds_left)  # ex = TTL in seconds
