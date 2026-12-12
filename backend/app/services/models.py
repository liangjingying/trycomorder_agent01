from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.services.telemetry import observed_span


T = TypeVar("T", bound=BaseModel)


def strict_json_schema(schema: type[BaseModel]) -> dict:
    result = schema.model_json_schema()

    def enforce(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for value in node.values():
                enforce(value)
        elif isinstance(node, list):
            for value in node:
                enforce(value)

    enforce(result)
    return result


class ModelAdapterError(Exception):
    pass


class ModelAdapter(Protocol):
    def generate_structured(
        self,
        schema: type[T],
        system_prompt: str,
        user_prompt: str,
    ) -> T: ...


class OpenAICompatibleAdapter:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if not settings.model_name:
            raise ModelAdapterError("使用 OpenAI 兼容模型时必须配置 AGENT_MODEL_NAME。")
        self.base_url = settings.model_base_url.rstrip("/")
        self.model_name = settings.model_name
        self.api_key = settings.model_api_key
        self.timeout = settings.model_timeout_seconds
        self.client = client

    def generate_structured(
        self,
        schema: type[T],
        system_prompt: str,
        user_prompt: str,
    ) -> T:
        with observed_span(
            "model.generate_structured",
            attributes={"app.component": "model", "model.name": self.model_name, "model.provider": "openai"},
        ):
            return self._generate_structured(schema, system_prompt, user_prompt)

    def _generate_structured(
        self,
        schema: type[T],
        system_prompt: str,
        user_prompt: str,
    ) -> T:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": strict_json_schema(schema),
                },
            },
            "temperature": 0,
        }
        try:
            if self.client is None:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            else:
                response = self.client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ModelAdapterError(f"模型请求失败：HTTP {exc.response.status_code}。") from exc
        except httpx.HTTPError as exc:
            raise ModelAdapterError("模型服务连接失败，请检查接口地址和网络。") from exc

        try:
            content = response.json()["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("structured content must be text")
            return schema.model_validate_json(content)
        except (KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
            raise ModelAdapterError("模型未返回符合约定 Schema 的结构化结果。") from exc


def get_model_adapter(settings: Settings) -> ModelAdapter | None:
    if settings.model_provider == "rules":
        return None
    return OpenAICompatibleAdapter(settings)
