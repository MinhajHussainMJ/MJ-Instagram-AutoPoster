from datetime import datetime, timedelta, timezone

import jwt
from cryptography.fernet import Fernet
from fastapi import Depends, Header, HTTPException
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import User, get_db


password_hasher = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_hasher.verify(password, password_hash)


def create_access_token(user_id: str) -> str:
    expires = datetime.now(timezone.utc) + timedelta(hours=12)
    return jwt.encode({"sub": user_id, "exp": expires}, get_settings().jwt_secret, algorithm="HS256")


def encrypt_token(token: str) -> str:
    key = get_settings().token_encryption_key.encode("ascii")
    return Fernet(key).encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(encrypted_token: str) -> str:
    key = get_settings().token_encryption_key.encode("ascii")
    return Fernet(key).decrypt(encrypted_token.encode("ascii")).decode("utf-8")


async def current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in required")
    token = authorization.split(" ", 1)[1]
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
        user_id = payload.get("sub")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Session is invalid or expired") from None
    user = db.get(User, user_id) if isinstance(user_id, str) else None
    if user is None:
        raise HTTPException(status_code=401, detail="Session is invalid")
    return user