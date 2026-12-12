from typing import Protocol

import httpx

from app.config import Settings
from app.services.telemetry import observed_span


class EmbeddingError(Exception):
    pass


class EmbeddingAdapter(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAICompatibleEmbeddingAdapter:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if not settings.embedding_model_name:
            raise EmbeddingError("使用向量检索时必须配置 AGENT_EMBEDDING_MODEL_NAME。")
        self.base_url = settings.model_base_url.rstrip("/")
        self.model_name = settings.embedding_model_name
        self.api_key = settings.model_api_key
        self.timeout = settings.model_timeout_seconds
        self.client = client

    def embed(self, texts: list[str]) -> list[list[float]]:
        with observed_span(
            "model.embed",
            attributes={"app.component": "model", "model.name": self.model_name, "model.provider": "openai"},
        ):
            return self._embed(texts)

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {"model": self.model_name, "input": texts}
        try:
            if self.client is None:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(f"{self.base_url}/embeddings", headers=headers, json=payload)
            else:
                response = self.client.post(f"{self.base_url}/embeddings", headers=headers, json=payload)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise EmbeddingError(f"向量请求失败：HTTP {exc.response.status_code}。") from exc
        except httpx.HTTPError as exc:
            raise EmbeddingError("向量服务连接失败，请检查接口地址和网络。") from exc
        try:
            data = response.json()["data"]
            ordered = sorted(data, key=lambda item: item["index"])
            vectors = [[float(value) for value in item["embedding"]] for item in ordered]
            if len(vectors) != len(texts) or not all(vectors):
                raise ValueError("embedding count mismatch")
            return vectors
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingError("向量服务返回的数据不符合 Embeddings Schema。") from exc


def get_embedding_adapter(settings: Settings) -> EmbeddingAdapter | None:
    if settings.embedding_provider == "none":
        return None
    return OpenAICompatibleEmbeddingAdapter(settings)
