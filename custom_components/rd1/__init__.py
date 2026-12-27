"""RD1 local REST integration for Home Assistant.

One HA device per control unit; its entities come entirely from the device's
catalog (GET /api/ha). No product-specific code lives here.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client, device_registry as dr

from .api import Rd1ApiClient
from .const import CONF_HOST, CONF_TOKEN, DOMAIN
from .coordinator import Rd1Coordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.LIGHT,
    Platform.FAN,
    Platform.CLIMATE,
    Platform.HUMIDIFIER,
    Platform.COVER,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = aiohttp_client.async_get_clientsession(hass)
    client = Rd1ApiClient(session, entry.data[CONF_HOST], entry.data.get(CONF_TOKEN))
    coordinator = Rd1Coordinator(hass, client, entry)

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    # Сама голова: модули на линиях ссылаются на неё через via_device, даже если у неё нет сущностей
    dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, **coordinator.device_info())
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # A catalog `rev` change means the entity set changed (e.g. ventilation
    # role rebinding). Reload the entry so platforms pick up added/removed
    # entities without an HA restart.
    def _reload_on_rev_change() -> None:
        if coordinator.rev != coordinator.last_reload_rev:
            coordinator.last_reload_rev = coordinator.rev
            hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))

    coordinator.last_reload_rev = coordinator.rev
    coordinator.sync_entry_title()
    # Прошивка с каналом изменений шлёт их сама; без него остаётся опрос
    coordinator.start_push()
    entry.async_on_unload(
        coordinator.async_add_listener(_reload_on_rev_change)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
