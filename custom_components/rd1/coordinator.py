"""DataUpdateCoordinator for the RD1 integration.

Polls GET /api/status every POLL_INTERVAL. The catalog (GET /api/ha) is
re-fetched only when `ha_rev` in the status document changes (or on the
first poll / older firmware that does not publish `ha_rev`).

Firmware with a change channel (GET /api/events, WebSocket) pushes every change
as it happens: while the channel is open the poll is only a safety net
(PUSH_POLL_INTERVAL). Without the channel, or when it drops, polling is as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import Rd1ApiClient, Rd1PushUnsupported
from .config_flow import entry_title
from .const import (
    CONF_HOST,
    DOMAIN,
    POLL_INTERVAL,
    PUSH_POLL_INTERVAL,
    PUSH_RETRY_MAX,
    PUSH_RETRY_MIN,
    PUSH_STABLE,
    PUSH_RETRY_UNSUPPORTED,
)
from .state_resolver import (
    apply_pointer_patches,
    command_status_patches,
    expand_linked_patches,
    merge_changes,
    pointer_get,
)

_LOGGER = logging.getLogger(__name__)


class Rd1Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches catalog + status and exposes them to the platform entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: Rd1ApiClient,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.data['serial']}",
            update_interval=POLL_INTERVAL,
        )
        self.client = client
        self.entry = entry
        self.catalog: dict[str, Any] = {}
        self.status: dict[str, Any] = {}
        self.rev: int | None = None
        self.last_reload_rev: int | None = None
        self._optimistic: dict[str, Any] = {}
        self._optimistic_until: float = 0.0
        self.push_connected = False

    @property
    def serial(self) -> str:
        return str(self.entry.data.get("registry_serial", self.entry.data["serial"]))

    @property
    def entities(self) -> list[dict[str, Any]]:
        return list(self.catalog.get("entities") or [])

    def device_info(self, sub: dict[str, Any] | None = None) -> dict[str, Any]:
        """The CU itself, or a module behind it when the descriptor names one.

        Голова щита отдаёт у сущности `device` {id, name, model, area}: модуль на линии
        становится своим устройством HA за головой (via_device), с комнатой из сетапа.
        """
        if isinstance(sub, dict) and sub.get("id"):
            info: dict[str, Any] = {
                "identifiers": {(DOMAIN, f"{self.serial}:{sub['id']}")},
                "name": str(sub.get("name") or sub["id"]),
                "manufacturer": "rd1.io",
                "via_device": (DOMAIN, self.serial),
            }
            if sub.get("model"):
                info["model"] = str(sub["model"])
            if sub.get("area"):
                info["suggested_area"] = str(sub["area"])
            return info
        host = str(self.entry.data.get(CONF_HOST) or self.client.host)
        info: dict[str, Any] = {
            "identifiers": {(DOMAIN, self.serial)},
            "name": self.catalog.get("name") or self.catalog.get("product") or self.serial,
            "manufacturer": "rd1.io",
            "model": self.catalog.get("product") or self.serial,
        }
        if host:
            info["configuration_url"] = f"http://{host}"
        if self.catalog.get("sw_version"):
            info["sw_version"] = self.catalog["sw_version"]
        if self.catalog.get("hw_version"):
            info["hw_version"] = self.catalog["hw_version"]
        return info

    def sync_entry_title(self) -> None:
        host = str(self.entry.data.get(CONF_HOST) or self.client.host)
        name = str(self.catalog.get("name") or self.catalog.get("product") or self.serial)
        title = entry_title(name, host)
        if self.entry.title != title:
            self.hass.config_entries.async_update_entry(self.entry, title=title)

    def apply_command_optimistic(
        self,
        desc: dict[str, Any],
        command_name: str,
        command: dict[str, Any],
        fields: dict[str, Any],
    ) -> None:
        """Show the commanded values immediately; keep them over stale polls."""
        patches = expand_linked_patches(
            self.catalog,
            command_status_patches(desc, command_name, command, fields),
        )
        if not patches:
            return
        self._optimistic.update(patches)
        self._optimistic_until = time.monotonic() + 10.0
        self.status = apply_pointer_patches(self.status, self._optimistic)
        self.async_set_updated_data({"catalog": self.catalog, "status": self.status})

    def clear_optimistic(self) -> None:
        self._optimistic.clear()
        self._optimistic_until = 0.0

    def _reconcile_optimistic(self, status: dict[str, Any]) -> dict[str, Any]:
        if not self._optimistic:
            return status
        if time.monotonic() > self._optimistic_until:
            self._optimistic.clear()
            return status
        confirmed: list[str] = []
        for ptr, expected in self._optimistic.items():
            try:
                actual = pointer_get(status, ptr)
            except (KeyError, TypeError, ValueError):
                continue
            if actual == expected:
                confirmed.append(ptr)
        for ptr in confirmed:
            del self._optimistic[ptr]
        if not self._optimistic:
            return status
        return apply_pointer_patches(status, self._optimistic)

    # ---- канал изменений: голова сама шлёт то, что сменилось

    def start_push(self) -> None:
        """Listen to the change channel for as long as the entry is loaded."""
        self.entry.async_create_background_task(
            self.hass, self._push_loop(), name=f"{self.name} changes"
        )

    def _set_push(self, connected: bool) -> None:
        if connected == self.push_connected:
            return
        self.push_connected = connected
        self.update_interval = PUSH_POLL_INTERVAL if connected else POLL_INTERVAL
        _LOGGER.debug("%s: change channel %s", self.client.host, "open" if connected else "closed")
        if not connected:
            # снова опрос: сразу узнать, что пропустили
            self.hass.async_create_task(self.async_request_refresh())

    def apply_push(self, message: Any) -> None:
        """One frame of the change channel: show it at once."""
        status = merge_changes(self.status, message)
        if status is None or not self.catalog:
            return
        if status.get("ha_rev") != self.rev:
            # другой каталог: его приносит опрос, он же перезагрузит сущности
            self.hass.async_create_task(self.async_request_refresh())
            return
        status = self._reconcile_optimistic(status)
        self.status = status
        self.async_set_updated_data({"catalog": self.catalog, "status": status})

    async def _push_loop(self) -> None:
        delay = PUSH_RETRY_MIN
        while True:
            try:
                ws = await self.client.open_events()
                opened = self.hass.loop.time()
                try:
                    self._set_push(True)
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                self.apply_push(json.loads(msg.data))
                            except ValueError:
                                _LOGGER.debug("%s: bad frame on the change channel", self.client.host)
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            break
                finally:
                    # Канал, который контроллер закрывает сразу (нет места слушателю), не
                    # переоткрывается каждую секунду: пауза растёт, пока он не продержится
                    if self.hass.loop.time() - opened >= PUSH_STABLE:
                        delay = PUSH_RETRY_MIN
                    self._set_push(False)
                    await ws.close()
            except Rd1PushUnsupported:
                delay = PUSH_RETRY_UNSUPPORTED
            except Exception as exc:  # noqa: BLE001 — опрос продолжает работать, канал пробуем снова
                _LOGGER.debug("%s: change channel: %s", self.client.host, exc)
            await asyncio.sleep(delay)
            if delay < PUSH_RETRY_MAX:
                delay = min(delay * 2, PUSH_RETRY_MAX)

    async def _async_update_data(self) -> dict[str, Any]:
        host = str(self.entry.data.get(CONF_HOST) or "")
        if host and host != self.client.host:
            self.client.set_host(host)
            self.sync_entry_title()

        try:
            status = await self.client.get_status()
        except Exception as exc:  # noqa: BLE001 — surfaced to HA as UpdateFailed
            raise UpdateFailed(f"Ошибка опроса {self.client.host}: {exc}") from exc

        status_rev = status.get("ha_rev")
        # First poll, missing ha_rev (old firmware), or a real rev change.
        need_catalog = (
            not self.catalog
            or self.rev is None
            or status_rev is None
            or status_rev != self.rev
        )
        if need_catalog:
            try:
                catalog = await self.client.get_catalog()
            except Exception as exc:  # noqa: BLE001
                raise UpdateFailed(f"Ошибка опроса {self.client.host}: {exc}") from exc
            if catalog.get("ha_api") != 1:
                raise UpdateFailed(
                    f"Устройство отдало неподдерживаемый ha_api={catalog.get('ha_api')}"
                )
            new_rev = catalog.get("rev")
            if self.catalog == {} or self.rev is None or new_rev != self.rev:
                _LOGGER.info(
                    "catalog rev %s → %s (%d entities)",
                    self.rev,
                    new_rev,
                    len(catalog.get("entities") or []),
                )
                self.catalog = catalog
                self.rev = new_rev

        status = self._reconcile_optimistic(status)
        self.status = status
        return {"catalog": self.catalog, "status": status}
