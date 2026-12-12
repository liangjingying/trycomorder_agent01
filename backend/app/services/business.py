from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import quote

import httpx
from pydantic import ValidationError
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Order, ReturnAppointment
from app.services.tools import AppointmentOutput, OrderOutput


class BusinessError(Exception):
    pass


class BusinessAdapter(Protocol):
    def get_order(self, tenant_id: str, order_id: str) -> dict: ...

    def evaluate_return_eligibility(self, tenant_id: str, order_id: str, policy: dict) -> dict: ...

    def find_return_appointment(self, tenant_id: str, order_id: str) -> dict | None: ...

    def create_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict: ...

    def cancel_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict: ...


def serialize_order(order: Order) -> dict:
    return {
        "id": order.id,
        "customer_name": order.customer_name,
        "product": order.product,
        "amount": order.amount,
        "status": order.status,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


def serialize_appointment(appointment: ReturnAppointment, duplicate_prevented: bool) -> dict:
    return {
        "appointment_id": appointment.id,
        "order_id": appointment.order_id,
        "status": appointment.status,
        "duplicate_prevented": duplicate_prevented,
    }


def evaluate_order_return_eligibility(order: dict, policy: dict) -> dict:
    if order["status"] != "delivered" or order["delivered_at"] is None:
        return {
            "eligible": False,
            "reason": "订单尚未签收，不能预约退货。",
            "days_since_delivery": None,
            "policy_id": policy["id"],
            "policy_version": policy["version"],
            "citation_span": policy["citation_span"],
        }
    delivered_at = datetime.fromisoformat(order["delivered_at"])
    if delivered_at.tzinfo is None:
        delivered_at = delivered_at.replace(tzinfo=timezone.utc)
    days = (datetime.now(timezone.utc) - delivered_at).days
    eligible = days <= 7
    return {
        "eligible": eligible,
        "days_since_delivery": days,
        "reason": "签收时间在七天内，符合退货条件。" if eligible else f"已签收 {days} 天，超过七天退货期限。",
        "policy_id": policy["id"],
        "policy_version": policy["version"],
        "citation_span": policy["citation_span"],
    }


class LocalBusinessAdapter:
    def get_order(self, tenant_id: str, order_id: str) -> dict:
        with SessionLocal() as db:
            order = db.scalar(select(Order).where(Order.id == order_id, Order.tenant_id == tenant_id))
            if order is None:
                raise BusinessError(f"订单 {order_id} 不存在。")
            return serialize_order(order)

    def evaluate_return_eligibility(self, tenant_id: str, order_id: str, policy: dict) -> dict:
        with SessionLocal() as db:
            order = db.scalar(select(Order).where(Order.id == order_id, Order.tenant_id == tenant_id))
            if order is None:
                raise BusinessError("订单在校验阶段不存在。")
            return evaluate_order_return_eligibility(serialize_order(order), policy)

    def find_return_appointment(self, tenant_id: str, order_id: str) -> dict | None:
        with SessionLocal() as db:
            appointment = db.scalar(
                select(ReturnAppointment).where(
                    ReturnAppointment.order_id == order_id,
                    ReturnAppointment.tenant_id == tenant_id,
                )
            )
            return serialize_appointment(appointment, True) if appointment else None

    def create_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict:
        with SessionLocal() as db:
            order = db.scalar(select(Order).where(Order.id == order_id, Order.tenant_id == tenant_id))
            if order is None:
                raise BusinessError(f"订单 {order_id} 不存在，不能创建退货预约。")
            existing = db.scalar(
                select(ReturnAppointment).where(
                    ReturnAppointment.order_id == order_id,
                    ReturnAppointment.tenant_id == tenant_id,
                )
            )
            if existing:
                return serialize_appointment(existing, True)
            appointment = ReturnAppointment(order_id=order_id, tenant_id=tenant_id, reason=reason)
            db.add(appointment)
            db.commit()
            db.refresh(appointment)
            return serialize_appointment(appointment, False)

    def cancel_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict:
        with SessionLocal() as db:
            appointment = db.scalar(
                select(ReturnAppointment).where(
                    ReturnAppointment.order_id == order_id,
                    ReturnAppointment.tenant_id == tenant_id,
                )
            )
            if appointment is None:
                raise BusinessError(f"订单 {order_id} 没有可补偿的退货预约。")
            if appointment.status == "cancelled":
                return serialize_appointment(appointment, True)
            if appointment.status != "scheduled":
                raise BusinessError(f"退货预约当前状态 {appointment.status} 不允许补偿取消。")
            appointment.status = "cancelled"
            db.commit()
            db.refresh(appointment)
            return serialize_appointment(appointment, False)


class HttpBusinessAdapter:
    def __init__(self, client: httpx.Client | None = None):
        if not settings.business_http_base_url:
            raise BusinessError("使用 HTTP 业务适配器时必须配置 AGENT_BUSINESS_HTTP_BASE_URL。")
        self.base_url = settings.business_http_base_url.rstrip("/")
        if httpx.URL(self.base_url).scheme not in {"http", "https"}:
            raise BusinessError("HTTP 业务接口地址必须使用 http 或 https。")
        self.api_key = settings.business_http_api_key
        self.timeout = settings.business_http_timeout_seconds
        self.client = client

    def _request(
        self,
        method: str,
        path: str,
        tenant_id: str,
        *,
        payload: dict | None = None,
        idempotency_key: str | None = None,
        allow_not_found: bool = False,
    ) -> dict | None:
        headers = {"X-Tenant-ID": tenant_id}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            if self.client is None:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.request(method, f"{self.base_url}{path}", headers=headers, json=payload)
            else:
                response = self.client.request(method, f"{self.base_url}{path}", headers=headers, json=payload)
            if allow_not_found and response.status_code == 404:
                return None
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise BusinessError(f"业务系统请求失败：HTTP {exc.response.status_code}。") from exc
        except httpx.HTTPError as exc:
            raise BusinessError("业务系统连接失败，请检查接口地址和网络。") from exc
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError("business response must be an object")
            return data
        except (TypeError, ValueError) as exc:
            raise BusinessError("业务系统返回的数据不是有效 JSON 对象。") from exc

    @staticmethod
    def _order(data: dict, order_id: str) -> dict:
        try:
            order = OrderOutput.model_validate(data)
            if order.id != order_id:
                raise ValueError("order id mismatch")
            return order.model_dump(mode="json")
        except (ValidationError, TypeError, ValueError) as exc:
            raise BusinessError("业务系统返回的订单不符合约定 Schema 或与请求不一致。") from exc

    @staticmethod
    def _appointment(data: dict, order_id: str) -> dict:
        try:
            appointment = AppointmentOutput.model_validate(data)
            if appointment.order_id != order_id:
                raise ValueError("order id mismatch")
            return appointment.model_dump(mode="json")
        except (ValidationError, TypeError, ValueError) as exc:
            raise BusinessError("业务系统返回的预约不符合约定 Schema 或与请求不一致。") from exc

    def get_order(self, tenant_id: str, order_id: str) -> dict:
        path = f"/orders/{quote(order_id, safe='')}"
        data = self._request("GET", path, tenant_id, allow_not_found=True)
        if data is None:
            raise BusinessError(f"订单 {order_id} 不存在。")
        return self._order(data, order_id)

    def evaluate_return_eligibility(self, tenant_id: str, order_id: str, policy: dict) -> dict:
        return evaluate_order_return_eligibility(self.get_order(tenant_id, order_id), policy)

    def find_return_appointment(self, tenant_id: str, order_id: str) -> dict | None:
        path = f"/return-appointments/{quote(order_id, safe='')}"
        data = self._request("GET", path, tenant_id, allow_not_found=True)
        return self._appointment(data, order_id) if data is not None else None

    def create_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict:
        data = self._request(
            "POST",
            "/return-appointments",
            tenant_id,
            payload={"order_id": order_id, "reason": reason},
            idempotency_key=f"return:{order_id}",
        )
        return self._appointment(data, order_id)

    def cancel_return_appointment(self, tenant_id: str, order_id: str, reason: str) -> dict:
        path = f"/return-appointments/{quote(order_id, safe='')}/cancel"
        data = self._request(
            "POST",
            path,
            tenant_id,
            payload={"reason": reason},
            idempotency_key=f"saga:return:{order_id}",
        )
        return self._appointment(data, order_id)


def get_business_adapter() -> BusinessAdapter:
    if settings.business_adapter == "local":
        return LocalBusinessAdapter()
    if settings.business_adapter == "http":
        return HttpBusinessAdapter()
    raise BusinessError(f"不支持的业务适配器：{settings.business_adapter}")
