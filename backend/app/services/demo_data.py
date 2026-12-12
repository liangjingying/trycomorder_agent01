from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Order


POLICY = {
    "id": "after-sales-7d",
    "version": "2026.1",
    "title": "七天无理由退货政策",
    "content": "商品签收后七天内，且商品及配件保持完好，可申请七天无理由退货。定制商品和已激活的软件除外。",
    "citation_span": "商品签收后七天内",
}


def seed_demo_data(db: Session) -> None:
    if db.scalar(select(Order.id).limit(1)):
        return
    now = datetime.now(timezone.utc)
    db.add_all(
        [
            Order(
                id="SO-1001",
                customer_name="演示客户",
                product="便携式显示器",
                amount=1299.00,
                status="delivered",
                delivered_at=now - timedelta(days=3),
            ),
            Order(
                id="SO-1002",
                customer_name="演示客户",
                product="机械键盘",
                amount=499.00,
                status="delivered",
                delivered_at=now - timedelta(days=12),
            ),
            Order(
                id="SO-1003",
                customer_name="演示客户",
                product="扩展坞",
                amount=699.00,
                status="shipped",
                delivered_at=None,
            ),
            Order(
                id="SO-2001",
                tenant_id="tenant-b",
                customer_name="其他租户客户",
                product="专用扩展坞",
                amount=899.00,
                status="delivered",
                delivered_at=now - timedelta(days=2),
            ),
        ]
    )
    db.commit()
