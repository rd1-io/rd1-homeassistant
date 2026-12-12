"""Cover platform for the RD1 catalog (curtain and shutter drives)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import CoverDeviceClass, CoverEntity, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import Rd1Coordinator
from .entity import Rd1Entity


def cover_supported_features(desc: dict[str, Any]) -> CoverEntityFeature:
    commands = desc.get("commands") or {}
    features = CoverEntityFeature(0)
    if commands.get("open_cover"):
        features |= CoverEntityFeature.OPEN
    if commands.get("close_cover"):
        features |= CoverEntityFeature.CLOSE
    if commands.get("stop_cover"):
        features |= CoverEntityFeature.STOP
    return features


class Rd1Cover(Rd1Entity, CoverEntity):
    """A catalog cover: is_opening / is_closing / is_closed ← state pointers.

    Привод без датчика положения (Шторы 3): голова знает только, едет ли он и куда. Тогда
    is_closed неизвестно, состояние HA «неизвестно» между ходами, обе кнопки доступны.
    """

    def __init__(self, coordinator: Rd1Coordinator, desc: dict[str, Any]) -> None:
        super().__init__(coordinator, desc)
        self._attr_supported_features = cover_supported_features(desc)
        dc = desc.get("device_class")
        try:
            self._attr_device_class = CoverDeviceClass(dc) if dc else None
        except ValueError:
            self._attr_device_class = None
        self._attr_assumed_state = "is_closed" not in (desc.get("state") or {})

    @property
    def is_opening(self) -> bool | None:
        return self._attr_bool("is_opening")

    @property
    def is_closing(self) -> bool | None:
        return self._attr_bool("is_closing")

    @property
    def is_closed(self) -> bool | None:
        if "is_closed" not in (self.desc.get("state") or {}):
            return None
        return self._attr_bool("is_closed")

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._send_command("open_cover")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._send_command("close_cover")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._send_command("stop_cover")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: Rd1Coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        Rd1Cover(coordinator, desc)
        for desc in coordinator.entities
        if desc["platform"] == "cover"
    )
