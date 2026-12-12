import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import TypeVar

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import LoginAttempt, RefreshSession, RevokedToken, utcnow


T = TypeVar("T")


class AuthStateUnavailable(RuntimeError):
    pass


class DatabaseAuthStateStore:
    def ping(self) -> None:
        return None

    def close(self) -> None:
        return None

    def login_lockout_remaining(self, db: Session, username: str) -> int | None:
        attempt = db.get(LoginAttempt, username)
        if attempt is None or attempt.locked_until is None:
            return None
        locked_until = attempt.locked_until
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        remaining = (locked_until - utcnow()).total_seconds()
        return max(1, int(remaining)) if remaining > 0 else None

    def record_login_failure(self, db: Session, username: str) -> None:
        attempt = db.get(LoginAttempt, username)
        if attempt is None:
            attempt = LoginAttempt(username=username, failed_count=0)
            db.add(attempt)
        attempt.failed_count += 1
        attempt.last_failed_at = utcnow()
        if attempt.failed_count >= settings.login_max_failures:
            attempt.locked_until = utcnow() + timedelta(minutes=settings.login_lockout_minutes)
            attempt.failed_count = 0

    def reset_login_failures(self, db: Session, username: str) -> None:
        attempt = db.get(LoginAttempt, username)
        if attempt is not None:
            attempt.failed_count = 0
            attempt.locked_until = None

    def revoke_token(self, db: Session, jti: str, expires_at: datetime) -> None:
        if db.get(RevokedToken, jti) is None:
            db.add(RevokedToken(jti=jti, expires_at=expires_at))

    def is_token_revoked(self, db: Session, jti: str) -> bool:
        if not jti:
            return False
        return db.get(RevokedToken, jti) is not None

    def cleanup_expired(self, db: Session) -> tuple[int, int]:
        now = utcnow()
        revoked = db.execute(
            delete(RevokedToken)
            .where(RevokedToken.expires_at <= now)
            .execution_options(synchronize_session=False)
        )
        sessions = db.execute(
            delete(RefreshSession)
            .where(RefreshSession.expires_at <= now)
            .execution_options(synchronize_session=False)
        )
        return revoked.rowcount, sessions.rowcount

    def create_refresh_session(
        self,
        db: Session,
        token_hash: str,
        family_id: str,
        user_id: str,
        expires_at: datetime,
    ) -> None:
        db.add(
            RefreshSession(
                token_hash=token_hash,
                family_id=family_id,
                user_id=user_id,
                expires_at=expires_at,
            )
        )

    def rotate_refresh_session(self, db: Session, old_hash: str, new_hash: str) -> dict | None:
        session = db.get(RefreshSession, old_hash)
        if session is None:
            return None
        if session.rotated_at is not None or session.revoked_at is not None:
            self.revoke_refresh_family(db, session.family_id, session.expires_at)
            return {
                "status": "replayed",
                "family_id": session.family_id,
                "user_id": session.user_id,
                "expires_at": session.expires_at,
            }
        expires_at = session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= utcnow():
            return None
        result = db.execute(
            update(RefreshSession)
            .where(
                RefreshSession.token_hash == old_hash,
                RefreshSession.rotated_at.is_(None),
                RefreshSession.revoked_at.is_(None),
                RefreshSession.expires_at > utcnow(),
            )
            .values(rotated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            db.refresh(session)
            if session.rotated_at is None and session.revoked_at is None:
                return None
            self.revoke_refresh_family(db, session.family_id, session.expires_at)
            return {
                "status": "replayed",
                "family_id": session.family_id,
                "user_id": session.user_id,
                "expires_at": session.expires_at,
            }
        db.add(
            RefreshSession(
                token_hash=new_hash,
                family_id=session.family_id,
                user_id=session.user_id,
                expires_at=session.expires_at,
            )
        )
        return {
            "status": "rotated",
            "family_id": session.family_id,
            "user_id": session.user_id,
            "expires_at": session.expires_at,
        }

    def revoke_refresh_family(self, db: Session, family_id: str, expires_at: datetime) -> None:
        db.execute(
            update(RefreshSession)
            .where(RefreshSession.family_id == family_id, RefreshSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )

    def is_refresh_family_revoked(self, db: Session, family_id: str) -> bool:
        return (
            db.scalar(
                select(RefreshSession.token_hash)
                .where(RefreshSession.family_id == family_id, RefreshSession.revoked_at.is_not(None))
                .limit(1)
            )
            is not None
        )


class RedisAuthStateStore:
    def __init__(self, client: Redis | None = None):
        self.client = client or Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=settings.redis_timeout_seconds,
            socket_connect_timeout=settings.redis_timeout_seconds,
        )
        self.record_failure_script = self.client.register_script(
            """
            local key = KEYS[1]
            local maximum = tonumber(ARGV[1])
            local lock_seconds = tonumber(ARGV[2])
            local count = redis.call('HINCRBY', key, 'failed_count', 1)
            local now = redis.call('TIME')
            redis.call('HSET', key, 'last_failed_at', now[1])
            if count >= maximum then
                local locked_until = now[1] + lock_seconds
                redis.call('HSET', key, 'failed_count', 0, 'locked_until', locked_until)
                redis.call('PEXPIRE', key, lock_seconds * 1000)
            end
            return count
            """
        )
        self.lockout_script = self.client.register_script(
            """
            local locked_until = redis.call('HGET', KEYS[1], 'locked_until')
            if not locked_until then
                return 0
            end
            local now = redis.call('TIME')
            local remaining = tonumber(locked_until) - now[1]
            if remaining <= 0 then
                return 0
            end
            return math.ceil(remaining)
            """
        )
        self.rotate_refresh_script = self.client.register_script(
            """
            local old_key = KEYS[1]
            local new_key = KEYS[2]
            if redis.call('EXISTS', old_key) == 0 then
                return {0}
            end
            local family = redis.call('HGET', old_key, 'family_id')
            local user = redis.call('HGET', old_key, 'user_id')
            local expires = redis.call('HGET', old_key, 'expires_at')
            local family_key = ARGV[1] .. ':refresh-family:' .. family
            local now_reply = redis.call('TIME')
            local now = tonumber(now_reply[1])
            local ttl = math.max(1, math.floor((tonumber(expires) - now) * 1000))
            local status = redis.call('HGET', old_key, 'status')
            if status ~= 'active' or redis.call('EXISTS', family_key) == 1 then
                redis.call('SET', family_key, '1', 'PX', ttl)
                return {2, family, user, expires}
            end
            if tonumber(expires) <= now then
                return {0}
            end
            redis.call('HSET', old_key, 'status', 'rotated')
            redis.call('HSET', new_key,
                'family_id', family,
                'user_id', user,
                'expires_at', expires,
                'status', 'active')
            redis.call('PEXPIRE', old_key, ttl)
            redis.call('PEXPIRE', new_key, ttl)
            return {1, family, user, expires}
            """
        )

    def _execute(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except RedisError as exc:
            raise AuthStateUnavailable("Redis 认证状态服务不可用，请稍后重试。") from exc

    def _login_key(self, username: str) -> str:
        digest = hashlib.sha256(username.encode("utf-8")).hexdigest()
        return f"{settings.redis_key_prefix}:login:{digest}"

    def _revoked_key(self, jti: str) -> str:
        return f"{settings.redis_key_prefix}:revoked:{jti}"

    def _refresh_key(self, token_hash: str) -> str:
        return f"{settings.redis_key_prefix}:refresh:{token_hash}"

    def _refresh_family_key(self, family_id: str) -> str:
        return f"{settings.redis_key_prefix}:refresh-family:{family_id}"

    def ping(self) -> None:
        self._execute(self.client.ping)

    def close(self) -> None:
        self.client.close()

    def login_lockout_remaining(self, db: Session, username: str) -> int | None:
        remaining = self._execute(lambda: self.lockout_script(keys=[self._login_key(username)]))
        return int(remaining) if remaining else None

    def record_login_failure(self, db: Session, username: str) -> None:
        self._execute(
            lambda: self.record_failure_script(
                keys=[self._login_key(username)],
                args=[settings.login_max_failures, settings.login_lockout_minutes * 60],
            )
        )

    def reset_login_failures(self, db: Session, username: str) -> None:
        self._execute(lambda: self.client.delete(self._login_key(username)))

    def revoke_token(self, db: Session, jti: str, expires_at: datetime) -> None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        ttl_ms = max(1, int((expires_at - utcnow()).total_seconds() * 1000))
        self._execute(lambda: self.client.set(self._revoked_key(jti), "1", px=ttl_ms))

    def is_token_revoked(self, db: Session, jti: str) -> bool:
        if not jti:
            return False
        return bool(self._execute(lambda: self.client.exists(self._revoked_key(jti))))

    def cleanup_expired(self, db: Session) -> tuple[int, int]:
        return 0, 0

    def create_refresh_session(
        self,
        db: Session,
        token_hash: str,
        family_id: str,
        user_id: str,
        expires_at: datetime,
    ) -> None:
        ttl_ms = max(1, int((expires_at - utcnow()).total_seconds() * 1000))
        self._execute(
            lambda: self.client.hset(
                self._refresh_key(token_hash),
                mapping={
                    "family_id": family_id,
                    "user_id": user_id,
                    "expires_at": str(expires_at.timestamp()),
                    "status": "active",
                },
            )
        )
        self._execute(lambda: self.client.pexpire(self._refresh_key(token_hash), ttl_ms))

    def rotate_refresh_session(self, db: Session, old_hash: str, new_hash: str) -> dict | None:
        result = self._execute(
            lambda: self.rotate_refresh_script(
                keys=[self._refresh_key(old_hash), self._refresh_key(new_hash)],
                args=[settings.redis_key_prefix],
            )
        )
        if not result or int(result[0]) == 0:
            return None
        return {
            "status": "rotated" if int(result[0]) == 1 else "replayed",
            "family_id": result[1],
            "user_id": result[2],
            "expires_at": datetime.fromtimestamp(float(result[3]), timezone.utc),
        }

    def revoke_refresh_family(self, db: Session, family_id: str, expires_at: datetime) -> None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        ttl_ms = max(1, int((expires_at - utcnow()).total_seconds() * 1000))
        self._execute(lambda: self.client.set(self._refresh_family_key(family_id), "1", px=ttl_ms))

    def is_refresh_family_revoked(self, db: Session, family_id: str) -> bool:
        return bool(self._execute(lambda: self.client.exists(self._refresh_family_key(family_id))))


@lru_cache
def get_auth_state_store() -> DatabaseAuthStateStore | RedisAuthStateStore:
    if settings.auth_state_provider == "redis":
        return RedisAuthStateStore()
    return DatabaseAuthStateStore()


def prepare_auth_state() -> None:
    get_auth_state_store().ping()


def shutdown_auth_state() -> None:
    get_auth_state_store().close()
    get_auth_state_store.cache_clear()
