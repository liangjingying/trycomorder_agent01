import math
import re
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.services.embeddings import EmbeddingAdapter, get_embedding_adapter
from app.models import KnowledgeChunk, KnowledgeDocument


def chunk_text(text: str, max_chars: int = 500, overlap: int = 80) -> list[str]:
    content = re.sub(r"\s+", " ", text).strip()
    if not content:
        raise ValueError("文档内容不能为空。")
    if max_chars <= overlap or overlap < 0:
        raise ValueError("切分长度必须大于重叠长度，且重叠长度不能为负数。")
    chunks = []
    start = 0
    while start < len(content):
        end = min(start + max_chars, len(content))
        if end < len(content):
            boundary = max(content.rfind("。", start, end), content.rfind("；", start, end))
            if boundary > start + overlap:
                end = boundary + 1
        chunks.append(content[start:end].strip())
        if end == len(content):
            break
        start = max(end - overlap, start + 1)
    return chunks


def ingest_document(
    db: Session,
    *,
    document_key: str,
    tenant_id: str,
    title: str,
    kind: str,
    version: str,
    content: str,
    source_uri: str,
    acl: list[str],
    effective_at: datetime,
    expires_at: datetime | None = None,
    is_active: bool = True,
    embedding_adapter: EmbeddingAdapter | None = None,
    commit: bool = True,
) -> KnowledgeDocument:
    now = datetime.now(timezone.utc)
    source_hash = sha256(content.encode("utf-8")).hexdigest()
    document = KnowledgeDocument(
        document_key=document_key,
        tenant_id=tenant_id,
        title=title,
        kind=kind,
        version=version,
        content=content,
        source_uri=source_uri,
        source_hash=source_hash,
        acl=acl,
        effective_at=effective_at,
        expires_at=expires_at,
        is_active=is_active,
    )
    db.add(document)
    db.flush()
    current = is_active and effective_at <= now and (expires_at is None or expires_at > now)
    if current:
        previous_versions = db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id == tenant_id,
                KnowledgeDocument.document_key == document_key,
                KnowledgeDocument.id != document.id,
                KnowledgeDocument.is_active.is_(True),
            )
        ).all()
        for previous in previous_versions:
            previous.is_active = False

    chunks = chunk_text(content)
    embeddings = embedding_adapter.embed(chunks) if embedding_adapter else [None] * len(chunks)
    if len(embeddings) != len(chunks):
        raise ValueError("向量数量与文档分块数量不一致。")
    db.add_all(
        [
            KnowledgeChunk(
                document_id=document.id,
                tenant_id=tenant_id,
                position=position,
                content=chunk,
                embedding=embeddings[position],
            )
            for position, chunk in enumerate(chunks)
        ]
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return document


def rewrite_query(query: str) -> list[str]:
    original = re.sub(r"\s+", " ", query).strip()
    rewritten = original.replace("退掉", "退货").replace("怎么退", "如何退货")
    return [original] if rewritten == original else [original, rewritten]


def tokenize(text: str) -> list[str]:
    tokens = []
    for part in re.findall(r"[a-z0-9_-]+|[\u4e00-\u9fff]+", text.lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", part):
            if len(part) == 1:
                tokens.append(part)
            else:
                tokens.extend(part[index : index + 2] for index in range(len(part) - 1))
            if 2 <= len(part) <= 12:
                tokens.append(part)
        else:
            tokens.append(part)
    return tokens


def select_current_documents(documents: list[KnowledgeDocument]) -> list[KnowledgeDocument]:
    current: dict[str, KnowledgeDocument] = {}
    for document in documents:
        effective_at = document.effective_at
        if effective_at.tzinfo is None:
            effective_at = effective_at.replace(tzinfo=timezone.utc)
        previous = current.get(document.document_key)
        if previous is None:
            current[document.document_key] = document
            continue
        previous_effective_at = previous.effective_at
        if previous_effective_at.tzinfo is None:
            previous_effective_at = previous_effective_at.replace(tzinfo=timezone.utc)
        if (effective_at, document.id) > (previous_effective_at, previous.id):
            current[document.document_key] = document
    return list(current.values())


def _allowed_chunks(
    db: Session,
    tenant_id: str,
    roles: list[str],
    kind: str | None,
) -> list[tuple[KnowledgeDocument, KnowledgeChunk]]:
    now = datetime.now(timezone.utc)
    conditions = [
        KnowledgeDocument.tenant_id == tenant_id,
        KnowledgeDocument.is_active.is_(True),
        KnowledgeDocument.effective_at <= now,
        or_(KnowledgeDocument.expires_at.is_(None), KnowledgeDocument.expires_at > now),
    ]
    if kind:
        conditions.append(KnowledgeDocument.kind == kind)
    documents = db.scalars(select(KnowledgeDocument).where(*conditions)).all()
    documents = select_current_documents(documents)
    allowed_documents = [document for document in documents if set(document.acl).intersection(roles)]
    result = []
    for document in allowed_documents:
        chunks = db.scalars(
            select(KnowledgeChunk).where(
                KnowledgeChunk.document_id == document.id,
                KnowledgeChunk.tenant_id == tenant_id,
            )
        ).all()
        result.extend((document, chunk) for chunk in chunks)
    return result


def _bm25_ranking(query: str, contents: list[str]) -> list[tuple[int, float]]:
    documents = [tokenize(content) for content in contents]
    query_terms = tokenize(query)
    if not query_terms or not documents:
        return []
    frequencies = Counter(term for document in documents for term in set(document))
    average_length = sum(len(document) for document in documents) / max(len(documents), 1)
    scores = []
    for index, document in enumerate(documents):
        counts = Counter(document)
        score = 0.0
        for term in query_terms:
            if term not in counts:
                continue
            frequency = counts[term]
            inverse_frequency = math.log(1 + (len(documents) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
            denominator = frequency + 1.5 * (0.25 + 0.75 * len(document) / max(average_length, 1))
            score += inverse_frequency * frequency * 2.5 / denominator
        scores.append((index, score))
    return sorted((item for item in scores if item[1] > 0), key=lambda item: item[1], reverse=True)


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("查询向量与文档向量维度不一致。")
    numerator = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    return numerator / (left_norm * right_norm) if left_norm and right_norm else 0.0


def _dense_ranking(query_vector: list[float], embeddings: list[list[float]]) -> list[tuple[int, float]]:
    scores = [(index, _cosine(query_vector, embedding)) for index, embedding in enumerate(embeddings)]
    return sorted((item for item in scores if item[1] > 0), key=lambda item: item[1], reverse=True)


def compress_evidence(content: str, query: str, max_chars: int = 240) -> str:
    sentences = [sentence.strip() for sentence in re.split(r"(?<=[。！？；])", content) if sentence.strip()]
    if not sentences:
        return content[:max_chars]
    query_terms = set(tokenize(query))
    best = max(sentences, key=lambda sentence: len(query_terms.intersection(tokenize(sentence))))
    return best[:max_chars]


def retrieve_knowledge(
    db: Session,
    query: str,
    *,
    tenant_id: str | None = None,
    roles: list[str] | None = None,
    kind: str | None = None,
    limit: int = 3,
    embedding_adapter: EmbeddingAdapter | None = None,
) -> list[dict]:
    tenant = tenant_id or settings.knowledge_tenant_id
    allowed_roles = roles if roles is not None else settings.knowledge_roles.split(",")
    candidates = _allowed_chunks(db, tenant, allowed_roles, kind)
    if not candidates:
        return []
    adapter = embedding_adapter or get_embedding_adapter(settings)
    if adapter and any(chunk.embedding is None for _, chunk in candidates):
        raise ValueError("混合检索要求所有候选分块均已建立向量索引。")

    contents = [chunk.content for _, chunk in candidates]
    queries = rewrite_query(query)
    rrf_scores = Counter()
    for rewritten in queries:
        for rank, (index, _) in enumerate(_bm25_ranking(rewritten, contents), start=1):
            rrf_scores[index] += 1 / (60 + rank)
    if adapter:
        query_vectors = adapter.embed(queries)
        for query_vector in query_vectors:
            rankings = _dense_ranking(query_vector, [chunk.embedding for _, chunk in candidates])
            for rank, (index, _) in enumerate(rankings, start=1):
                rrf_scores[index] += 1 / (60 + rank)

    query_terms = set(tokenize(query))
    ranked = sorted(
        rrf_scores,
        key=lambda index: (
            rrf_scores[index] + 0.001 * len(query_terms.intersection(tokenize(contents[index]))) / max(len(query_terms), 1),
            -index,
        ),
        reverse=True,
    )
    evidence = []
    for index in ranked[:limit]:
        document, chunk = candidates[index]
        evidence.append(
            {
                "document_key": document.document_key,
                "title": document.title,
                "kind": document.kind,
                "version": document.version,
                "content": chunk.content,
                "citation_span": compress_evidence(chunk.content, query),
                "source_uri": document.source_uri,
                "source_hash": document.source_hash,
                "chunk_id": chunk.id,
                "chunk_position": chunk.position,
                "effective_at": document.effective_at.isoformat(),
                "score": round(rrf_scores[index], 6),
            }
        )
    return evidence


def search_current_policy(
    db: Session,
    query: str,
    *,
    tenant_id: str | None = None,
    roles: list[str] | None = None,
) -> dict | None:
    results = retrieve_knowledge(
        db,
        query,
        tenant_id=tenant_id,
        roles=roles,
        kind="after_sales_policy",
        limit=1,
    )
    if not results:
        return None
    result = results[0]
    return {
        "id": result["document_key"],
        "version": result["version"],
        "title": result["title"],
        "content": result["content"],
        "citation_span": result["citation_span"],
        "source_uri": result["source_uri"],
        "source_hash": result["source_hash"],
        "chunk_id": result["chunk_id"],
    }
