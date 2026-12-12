from collections.abc import Callable

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import Task, User
from app.services.auth import is_refresh_family_revoked, is_token_revoked


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/v1/auth/token", auto_error=False)


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="登录状态无效或已过期，请重新登录。",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_error
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        user_id = payload["sub"]
    except (jwt.InvalidTokenError, KeyError):
        raise credentials_error from None
    if is_token_revoked(db, payload.get("jti", "")):
        raise credentials_error
    family_id = payload.get("sid")
    if family_id and is_refresh_family_revoked(db, family_id):
        raise credentials_error
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise credentials_error
    return user


def require_roles(*allowed_roles: str) -> Callable:
    def dependency(user: User = Depends(get_current_user)) -> User:
        if not set(user.roles).intersection(allowed_roles):
            raise HTTPException(status_code=403, detail="当前角色没有执行此操作的权限。")
        return user

    return dependency


def get_owned_task(db: Session, task_id: str, user: User) -> Task:
    task = db.get(Task, task_id)
    if task is None or task.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return task
