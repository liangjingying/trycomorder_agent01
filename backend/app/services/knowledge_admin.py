from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import KnowledgeChunk, KnowledgeDocument, User
from app.schemas import KnowledgeDocumentCreate, KnowledgeSearchRequest
from app.services.audit import audit
from app.services.embeddings import get_embedding_adapter
from app.services.knowledge import ingest_document, retrieve_knowledge, select_current_documents


class KnowledgeAdminError(Exception):
    pass


class KnowledgeValidationError(Exception):
    pass


class KnowledgeDocumentNotFound(Exception):
    pass


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def list_documents(db: Session, user: User) -> list[dict]:
    documents = list(
        db.scalars(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.tenant_id == user.tenant_id)
            .order_by(KnowledgeDocument.document_key, KnowledgeDocument.effective_at.desc(), KnowledgeDocument.created_at.desc())
        ).all()
    )
    now = datetime.now(timezone.utc)
    current_documents = select_current_documents(
        [
            document
            for document in documents
            if document.is_active
            and _aware(document.effective_at) <= now
            and (document.expires_at is None or _aware(document.expires_at) > now)
        ]
    )
    current_ids = {document.id for document in current_documents}
    counts = dict(
        db.execute(
            select(KnowledgeChunk.document_id, func.count())
            .where(KnowledgeChunk.tenant_id == user.tenant_id)
            .group_by(KnowledgeChunk.document_id)
        ).all()
    )
    visible_documents = documents if "office" in user.roles else [
        document for document in documents if set(document.acl).intersection(user.roles)
    ]
    result = []
    for document in visible_documents:
        if not document.is_active:
            document_status = "disabled"
        elif _aware(document.effective_at) > now:
            document_status = "scheduled"
        elif document.expires_at is not None and _aware(document.expires_at) <= now:
            document_status = "expired"
        elif document.id not in current_ids:
            document_status = "superseded"
        else:
            document_status = "current"
        result.append(
            {
                "id": document.id,
                "document_key": document.document_key,
                "title": document.title,
                "kind": document.kind,
                "version": document.version,
                "content": document.content,
                "source_uri": document.source_uri,
                "source_hash": document.source_hash,
                "acl": document.acl,
                "effective_at": document.effective_at,
                "expires_at": document.expires_at,
                "is_active": document.is_active,
                "status": document_status,
                "chunk_count": counts.get(document.id, 0),
                "created_at": document.created_at,
            }
        )
    return result


def create_document(db: Session, request: KnowledgeDocumentCreate, user: User) -> list[dict]:
    existing = db.scalar(
        select(KnowledgeDocument.id).where(
            KnowledgeDocument.tenant_id == user.tenant_id,
            KnowledgeDocument.document_key == request.document_key,
            KnowledgeDocument.version == request.version,
        )
    )
    if existing is not None:
        raise KnowledgeAdminError("同一文档标识下已存在该版本。")
    try:
        document = ingest_document(
            db,
            document_key=request.document_key,
            tenant_id=user.tenant_id,
            title=request.title.strip(),
            kind=request.kind,
            version=request.version.strip(),
            content=request.content,
            source_uri=request.source_uri or f"manual://knowledge/{request.document_key}/{request.version}",
            acl=request.acl,
            effective_at=request.effective_at,
            expires_at=request.expires_at,
            is_active=request.is_active,
            embedding_adapter=get_embedding_adapter(settings),
            commit=False,
        )
    except ValueError as exc:
        db.rollback()
        raise KnowledgeValidationError(str(exc)) from exc
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="knowledge.create",
        resource_type="knowledge_document",
        resource_id=document.id,
        details={
            "document_key": document.document_key,
            "version": document.version,
            "source_hash": document.source_hash,
            "is_active": document.is_active,
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise KnowledgeAdminError("同一文档标识下已存在该版本。") from exc
    return list_documents(db, user)


def get_owned_document(db: Session, document_id: str, user: User) -> KnowledgeDocument:
    document = db.get(KnowledgeDocument, document_id)
    if document is None or document.tenant_id != user.tenant_id:
        raise KnowledgeDocumentNotFound("知识文档不存在。")
    return document


def set_document_active(db: Session, document_id: str, is_active: bool, user: User) -> list[dict]:
    document = get_owned_document(db, document_id, user)
    if is_active:
        siblings = db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id == user.tenant_id,
                KnowledgeDocument.document_key == document.document_key,
                KnowledgeDocument.id != document.id,
            )
        ).all()
        for sibling in siblings:
            sibling.is_active = False
    document.is_active = is_active
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="knowledge.activate" if is_active else "knowledge.deactivate",
        resource_type="knowledge_document",
        resource_id=document.id,
        details={"document_key": document.document_key, "version": document.version},
    )
    db.commit()
    return list_documents(db, user)


def preview_search(db: Session, request: KnowledgeSearchRequest, user: User) -> list[dict]:
    return retrieve_knowledge(
        db,
        request.query,
        tenant_id=user.tenant_id,
        roles=user.roles,
        kind=request.kind,
        limit=request.limit,
        embedding_adapter=get_embedding_adapter(settings),
    )
