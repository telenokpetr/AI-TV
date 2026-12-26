from __future__ import annotations

from typing import Any

import httpx


class OllamaError(RuntimeError):
    """Ollama returned an unusable response or is unavailable."""


class OllamaUnavailable(OllamaError):
    """The local model server could not be reached or could not answer."""


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        *,
        connect_timeout_s: float = 5,
        read_timeout_s: float = 300,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url + "/",
            timeout=httpx.Timeout(read_timeout_s, connect=connect_timeout_s),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OllamaClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as error:
            raise OllamaError("Ollama вернула не JSON") from error
        if not isinstance(data, dict):
            raise OllamaError("Ollama вернула неожиданный ответ")
        return data

    def tags(self) -> list[dict[str, Any]]:
        try:
            response = self._client.get(
                "api/tags", timeout=httpx.Timeout(15, connect=5)
            )
        except httpx.HTTPError as error:
            raise OllamaUnavailable(
                "Ollama недоступна: " + type(error).__name__
            ) from error
        if response.status_code != 200:
            raise OllamaUnavailable(f"Ollama /api/tags: HTTP {response.status_code}")
        data = self._json(response)
        models = data.get("models")
        if not isinstance(models, list):
            raise OllamaError("Ollama /api/tags не вернула models")
        return models

    def has_model(self, model: str) -> bool:
        names: set[str] = set()
        for item in self.tags():
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if name:
                    names.add(str(name))
        if model in names:
            return True
        return ":" not in model and f"{model}:latest" in names

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        options: dict[str, Any],
        keep_alive: str = "5m",
    ) -> str:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": keep_alive,
            "options": options,
        }
        try:
            response = self._client.post("api/chat", json=payload)
        except httpx.TimeoutException as error:
            raise OllamaUnavailable("Ollama не ответила вовремя") from error
        except httpx.HTTPError as error:
            raise OllamaUnavailable(
                "Ollama недоступна: " + type(error).__name__
            ) from error
        if response.status_code != 200:
            raise OllamaUnavailable(f"Ollama /api/chat: HTTP {response.status_code}")
        data = self._json(response)
        if data.get("error"):
            raise OllamaUnavailable("Ollama: " + str(data["error"])[:400])
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Ollama вернула пустой ответ модели")
        return content
