"""Async REST client for the RD1 control unit."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from homeassistant.exceptions import HomeAssistantError

from .const import CATALOG_PATH, CMD_PATH, EVENTS_PATH, PUSH_HEARTBEAT, REQUEST_TIMEOUT, STATUS_PATH


class Rd1ApiError(HomeAssistantError):
    """Transport-level error talking to the CU."""


class Rd1AuthError(Rd1ApiError):
    """The CU wants a token (local password is set) or the token is wrong."""


class Rd1PushUnsupported(Rd1ApiError):
    """The firmware has no change channel (GET /api/events): keep polling."""


class Rd1CommandRejected(HomeAssistantError):
    """The CU consciously refused a command (interlock)."""


class Rd1ApiClient:
    """Thin wrapper over the CU's local REST API."""

    def __init__(self, session: aiohttp.ClientSession, host: str, token: str | None = None) -> None:
        self._session = session
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.set_host(host)

    @property
    def host(self) -> str:
        return self._host

    def set_host(self, host: str) -> None:
        self._host = host.rstrip("/")
        self._base = f"http://{self._host}"

    async def _get_json(self, path: str) -> dict[str, Any]:
        url = f"{self._base}{path}"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.get(url, headers=self._headers) as resp:
                    if resp.status in (401, 403):
                        raise Rd1AuthError(f"{self._host}: нужен токен доступа")
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
        except TimeoutError as exc:
            raise Rd1ApiError(f"Таймаут запроса к {self._host}") from exc
        except aiohttp.ClientError as exc:
            raise Rd1ApiError(f"Ошибка запроса к {self._host}: {exc}") from exc
        except ValueError as exc:
            raise Rd1ApiError(f"Невалидный JSON от {self._host}") from exc
        if not isinstance(data, dict):
            raise Rd1ApiError(f"Неожиданный ответ от {self._host}")
        return data

    async def get_catalog(self) -> dict[str, Any]:
        """GET /api/ha → the entity descriptor catalog."""
        return await self._get_json(CATALOG_PATH)

    async def get_status(self) -> dict[str, Any]:
        """GET /api/status → the state document the catalog points into."""
        return await self._get_json(STATUS_PATH)

    async def open_events(self) -> aiohttp.ClientWebSocketResponse:
        """GET /api/events (WebSocket): the CU sends the whole state, then every change.

        Each text frame is `{ha_rev, seq, d: {<device>: {...}}}`: the same per-device
        objects as in /api/status, only for the devices that changed.
        """
        url = f"ws://{self._host}{EVENTS_PATH}"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                return await self._session.ws_connect(url, headers=self._headers, heartbeat=PUSH_HEARTBEAT)
        except aiohttp.WSServerHandshakeError as exc:
            if exc.status in (401, 403):
                raise Rd1AuthError(f"{self._host}: нужен токен доступа") from exc
            # 404, 400, 405: прошивка без канала изменений
            raise Rd1PushUnsupported(f"{self._host}: нет канала изменений ({exc.status})") from exc
        except TimeoutError as exc:
            raise Rd1ApiError(f"Таймаут запроса к {self._host}") from exc
        except aiohttp.ClientError as exc:
            raise Rd1ApiError(f"Ошибка запроса к {self._host}: {exc}") from exc

    async def post_command(self, command: dict[str, Any]) -> None:
        """POST /api/cmd. Raises Rd1CommandRejected on a conscious refusal."""
        url = f"{self._base}{CMD_PATH}"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.post(url, json=command, headers=self._headers) as resp:
                    if resp.status in (401, 403):
                        raise Rd1AuthError(f"{self._host}: нужен токен доступа")
                    if resp.status >= 400:
                        text = await resp.text()
                        raise Rd1ApiError(f"CU ответил {resp.status}: {text[:200]}")
                    data = await resp.json(content_type=None)
        except TimeoutError as exc:
            raise Rd1ApiError(f"Таймаут команды к {self._host}") from exc
        except aiohttp.ClientError as exc:
            raise Rd1ApiError(f"Ошибка запроса к {self._host}: {exc}") from exc

        if not isinstance(data, dict):
            raise Rd1ApiError(f"Неожиданный ответ от {self._host}")
        if data.get("ok") is True:
            return
        reason = data.get("reason", "error")
        message = data.get("message") or "Команда отклонена устройством"
        raise Rd1CommandRejected(message, translation_domain="rd1", translation_key=reason)
