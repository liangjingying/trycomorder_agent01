from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KnowledgeDocument
from app.services.embeddings import EmbeddingAdapter
from app.services.knowledge import ingest_document


DEFAULT_ACL = ["customer_service", "office", "viewer"]


def seed_knowledge(db: Session, embedding_adapter: EmbeddingAdapter | None = None) -> None:
    if db.scalar(select(KnowledgeDocument.id).limit(1)):
        return
    now = datetime.now(timezone.utc)
    documents = [
        {
            "document_key": "after-sales-7d",
            "tenant_id": "tenant-a",
            "title": "七天无理由退货政策",
            "kind": "after_sales_policy",
            "version": "2025.2",
            "content": "商品签收后十五天内，且商品及配件保持完好，可申请退货。",
            "effective_at": now - timedelta(days=700),
            "expires_at": now - timedelta(days=365),
        },
        {
            "document_key": "after-sales-7d",
            "tenant_id": "tenant-a",
            "title": "七天无理由退货政策",
            "kind": "after_sales_policy",
            "version": "2026.1",
            "content": "商品签收后七天内，且商品及配件保持完好，可申请七天无理由退货。定制商品和已激活的软件除外。",
            "effective_at": now - timedelta(days=180),
        },
        {
            "document_key": "after-sales-7d",
            "tenant_id": "tenant-a",
            "title": "七天无理由退货政策",
            "kind": "after_sales_policy",
            "version": "2099.1",
            "content": "商品签收后三十天内可申请退货。",
            "effective_at": now + timedelta(days=365),
        },
        {
            "document_key": "after-sales-7d",
            "tenant_id": "tenant-b",
            "title": "其他租户退货政策",
            "kind": "after_sales_policy",
            "version": "2026.1",
            "content": "其他租户的商品签收后九十天内可申请退货。",
            "effective_at": now - timedelta(days=180),
        },
        {
            "document_key": "display-manual",
            "tenant_id": "tenant-a",
            "title": "便携式显示器使用手册",
            "kind": "product_manual",
            "version": "1.0",
            "content": "便携式显示器支持 USB-C 一线连接。首次使用前请检查配件，并保持接口干燥。",
            "effective_at": now - timedelta(days=180),
        },
        {
            "document_key": "order-fields",
            "tenant_id": "tenant-a",
            "title": "订单字段说明",
            "kind": "order_reference",
            "version": "1.0",
            "content": "delivered 表示订单已签收，shipped 表示运输中；delivered_at 是权威签收时间。",
            "effective_at": now - timedelta(days=180),
        },
        {
            "document_key": "weekly-report-sop",
            "tenant_id": "tenant-a",
            "title": "售后周报办公规范",
            "kind": "office_sop",
            "version": "1.0",
            "content": "售后周报必须包含订单事实、处理结论、政策版本和引用，未完成步骤不得写成已完成。",
            "effective_at": now - timedelta(days=180),
        },
    ]
    for item in documents:
        ingest_document(
            db,
            **item,
            source_uri=f"demo://knowledge/{item['document_key']}/{item['version']}",
            acl=DEFAULT_ACL,
            embedding_adapter=embedding_adapter,
        )
