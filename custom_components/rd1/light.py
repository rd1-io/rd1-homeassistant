"""Light platform for the RD1 catalog."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import Rd1Coordinator
from .entity import Rd1Entity

DEFAULT_MIN_KELVIN = 2700
DEFAULT_MAX_KELVIN = 6500


def light_color_modes(desc: dict[str, Any]) -> set[ColorMode]:
    """Color modes from the catalog: color_modes ["hs", "color_temp"], else brightness or on/off."""
    modes: set[ColorMode] = set()
    for name in desc.get("color_modes") or []:
        if name == "hs":
            modes.add(ColorMode.HS)
        elif name == "color_temp":
            modes.add(ColorMode.COLOR_TEMP)
    if modes:
        return modes
    if desc.get("supports_brightness") is True:
        return {ColorMode.BRIGHTNESS}
    return {ColorMode.ONOFF}


def kelvin_to_pct(desc: dict[str, Any], kelvin: float) -> float:
    """Kelvin → 0…100 % of the CU's warm-to-cool scale (0 % = min_color_temp_kelvin)."""
    lo = float(desc.get("min_color_temp_kelvin") or DEFAULT_MIN_KELVIN)
    hi = float(desc.get("max_color_temp_kelvin") or DEFAULT_MAX_KELVIN)
    if hi <= lo:
        return 0.0
    return max(0.0, min(100.0, (float(kelvin) - lo) * 100.0 / (hi - lo)))


def pct_to_kelvin(desc: dict[str, Any], pct: float) -> int:
    lo = float(desc.get("min_color_temp_kelvin") or DEFAULT_MIN_KELVIN)
    hi = float(desc.get("max_color_temp_kelvin") or DEFAULT_MAX_KELVIN)
    pct = max(0.0, min(100.0, float(pct)))
    return round(lo + (hi - lo) * pct / 100.0)


class Rd1Light(Rd1Entity, LightEntity):
    """A catalog light: is_on / brightness_pct / hue+saturation / color_temp_pct ← state pointers."""

    def __init__(self, coordinator: Rd1Coordinator, desc: dict[str, Any]) -> None:
        super().__init__(coordinator, desc)
        self._attr_supported_color_modes = light_color_modes(desc)
        self._attr_min_color_temp_kelvin = int(desc.get("min_color_temp_kelvin") or DEFAULT_MIN_KELVIN)
        self._attr_max_color_temp_kelvin = int(desc.get("max_color_temp_kelvin") or DEFAULT_MAX_KELVIN)

    @property
    def color_mode(self) -> ColorMode:
        modes = self._attr_supported_color_modes
        if len(modes) == 1:
            return next(iter(modes))
        # Оба режима у одного выхода: что задано последним, голова не говорит, берём цвет
        return ColorMode.HS if ColorMode.HS in modes else next(iter(modes))

    @property
    def is_on(self) -> bool | None:
        return self._attr_bool("is_on")

    @property
    def brightness(self) -> int | None:
        pct = self._attr("brightness_pct")
        if pct is None:
            return None
        return round(float(pct) * 255 / 100)

    @property
    def hs_color(self) -> tuple[float, float] | None:
        hue, sat = self._attr("hue"), self._attr("saturation")
        if hue is None or sat is None:
            return None
        return (float(hue) % 360, float(sat))

    @property
    def color_temp_kelvin(self) -> int | None:
        pct = self._attr("color_temp_pct")
        return None if pct is None else pct_to_kelvin(self.desc, pct)

    async def async_turn_on(self, **kwargs: Any) -> None:
        commands = self.desc.get("commands") or {}
        fields: dict[str, Any] = {}
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        if brightness is not None:
            fields["brightness_pct"] = round(float(brightness) * 100 / 255)
        hs = kwargs.get(ATTR_HS_COLOR)
        if hs is not None:
            fields["hue"] = round(float(hs[0])) % 360
            fields["saturation"] = round(float(hs[1]))
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        if kelvin is not None:
            fields["color_temp_pct"] = round(kelvin_to_pct(self.desc, kelvin))
        if fields and commands.get("set"):
            await self._send_command("set", fields)
            return
        if "brightness_pct" in fields and commands.get("set_brightness"):
            await self._send_command("set_brightness", {"brightness_pct": fields["brightness_pct"]})
            return
        await self._send_command("turn_on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send_command("turn_off")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: Rd1Coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        Rd1Light(coordinator, desc)
        for desc in coordinator.entities
        if desc["platform"] == "light"
    )
