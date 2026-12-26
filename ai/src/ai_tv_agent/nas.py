from __future__ import annotations

import time
from typing import Any, Callable

import httpx


class NasError(RuntimeError):
    """NAS is unavailable or returned an unexpected response."""


class NasAuthError(NasError):
    """The NAS rejected the configured administrator credentials."""


class NasClient:
    """Read-only client for the AI-TV panel.

    Only GET endpoints are implemented on purpose for stage 0. The agent must
    not accidentally download or change panel settings while it is being
    evaluated in dry-run mode.
    """

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout_s: float = 30,
        connect_timeout_s: float = 5,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=self.base_url + "/",
            auth=httpx.BasicAuth(username, password),
            headers={"Accept": "application/json"},
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "NasClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _get_json(self, path: str) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.get(path)
            except (httpx.TimeoutException, httpx.TransportError) as error:
                last_error = error
                if attempt < self.max_retries:
                    self._sleep(0.2 * (2**attempt))
                    continue
                raise NasError(f"NAS недоступен: {type(error).__name__}") from error
            if response.status_code in {401, 403}:
                raise NasAuthError(
                    f"NAS отклонил вход (HTTP {response.status_code}). Проверьте NAS_ADMIN_USER и NAS_ADMIN_PASSWORD"
                )
            if response.status_code == 429 or response.status_code >= 500:
                last_error = NasError(
                    f"NAS временно недоступен: GET {path} → HTTP {response.status_code}"
                )
                if attempt < self.max_retries:
                    self._sleep(0.2 * (2**attempt))
                    continue
                raise last_error
            if response.status_code >= 400:
                raise NasError(f"NAS вернул HTTP {response.status_code} на GET {path}")
            try:
                return response.json()
            except ValueError as error:
                raise NasError(f"NAS вернул не JSON на GET {path}") from error
        raise NasError(f"NAS недоступен: {type(last_error).__name__}")

    def health(self) -> dict[str, Any]:
        data = self._get_json("health")
        if not isinstance(data, dict):
            raise NasError("NAS /health вернул неожиданный ответ")
        return data

    def list_channels(self) -> list[dict[str, Any]]:
        data = self._get_json("api/channels")
        if not isinstance(data, list) or not data:
            raise NasError("NAS не вернул список каналов")
        return data

    def get_curation(self, channel: str) -> dict[str, Any]:
        data = self._get_json(f"api/channels/{channel}/curation")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise NasError(f"NAS вернул неожиданный каталог для канала {channel}")
        return data
