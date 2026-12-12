from sqlalchemy.orm import Session

from app.models import AuditLog


def audit(
    db: Session,
    *,
    tenant_id: str,
    user_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str,
    task_id: str | None = None,
    details: dict | None = None,
) -> AuditLog:
    record = AuditLog(
        tenant_id=tenant_id,
        user_id=user_id,
        task_id=task_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=details or {},
    )
    db.add(record)
    db.flush()
    return record
