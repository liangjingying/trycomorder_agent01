import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import User, new_id
from app.services.auth_state import get_auth_state_store


DEMO_USERS = [
    ("user-operator", "operator", "运营专员", "Demo123!", "tenant-a", ["customer_service", "office", "viewer"]),
    ("user-viewer", "viewer", "只读访客", "Viewer123!", "tenant-a", ["viewer"]),
    ("user-tenant-b", "tenantb", "其他租户专员", "TenantB123!", "tenant-b", ["customer_service", "office", "viewer"]),
]


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


class RefreshTokenError(Exception):
    pass


class RefreshTokenReplay(RefreshTokenError):
    def __init__(self, family_id: str, user_id: str):
        super().__init__("刷新令牌已轮换或撤销，检测到重复使用。")
        self.family_id = family_id
        self.user_id = user_id


def create_access_token(
    user: User,
    family_id: str | None = None,
    refresh_expires_at: datetime | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "tenant_id": user.tenant_id,
        "roles": user.roles,
        "jti": new_id(),
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
    }
    if family_id and refresh_expires_at:
        payload["sid"] = family_id
        payload["s_exp"] = refresh_expires_at.timestamp()
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_refresh_session(db: Session, user: User) -> tuple[str, str, datetime]:
    token = secrets.token_urlsafe(48)
    family_id = new_id()
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    store = get_auth_state_store()
    store.cleanup_expired(db)
    store.create_refresh_session(
        db,
        hash_refresh_token(token),
        family_id,
        user.id,
        expires_at,
    )
    return token, family_id, expires_at


def rotate_refresh_token(db: Session, token: str) -> tuple[User, str, str, datetime]:
    replacement = secrets.token_urlsafe(48)
    result = get_auth_state_store().rotate_refresh_session(
        db,
        hash_refresh_token(token),
        hash_refresh_token(replacement),
    )
    if result is None:
        raise RefreshTokenError("刷新登录状态无效或已过期，请重新登录。")
    if result["status"] == "replayed":
        raise RefreshTokenReplay(result["family_id"], result["user_id"])
    refresh_expires_at = result["expires_at"]
    if refresh_expires_at.tzinfo is None:
        refresh_expires_at = refresh_expires_at.replace(tzinfo=timezone.utc)
    user = db.get(User, result["user_id"])
    if user is None or not user.is_active:
        revoke_refresh_family(db, result["family_id"], refresh_expires_at)
        raise RefreshTokenError("用户已停用，刷新登录状态被拒绝。")
    return user, replacement, result["family_id"], refresh_expires_at


def revoke_refresh_family(db: Session, family_id: str, expires_at: datetime) -> None:
    get_auth_state_store().revoke_refresh_family(db, family_id, expires_at)


def is_refresh_family_revoked(db: Session, family_id: str) -> bool:
    return get_auth_state_store().is_refresh_family_revoked(db, family_id)


def login_lockout_remaining(db: Session, username: str) -> int | None:
    return get_auth_state_store().login_lockout_remaining(db, username)


def record_login_failure(db: Session, username: str) -> None:
    get_auth_state_store().record_login_failure(db, username)


def reset_login_failures(db: Session, username: str) -> None:
    get_auth_state_store().reset_login_failures(db, username)


def revoke_token(db: Session, jti: str, expires_at: datetime) -> None:
    get_auth_state_store().revoke_token(db, jti, expires_at)


def is_token_revoked(db: Session, jti: str) -> bool:
    return get_auth_state_store().is_token_revoked(db, jti)


def seed_users(db: Session) -> None:
    for user_id, username, display_name, password, tenant_id, roles in DEMO_USERS:
        if db.scalar(select(User.id).where(User.username == username)):
            continue
        db.add(
            User(
                id=user_id,
                username=username,
                display_name=display_name,
                password_hash=hash_password(password),
                tenant_id=tenant_id,
                roles=roles,
            )
        )
    db.commit()
