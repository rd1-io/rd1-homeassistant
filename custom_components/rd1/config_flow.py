"""Config flow for the RD1 local REST integration.

Discovery: the CU advertises `_rd1._tcp.local.` with TXT records
serial/product/ha_api/rev. Manual host entry stays available as a fallback
(different VLAN, mDNS filtered by the router).
"""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers import aiohttp_client

from .api import Rd1ApiClient, Rd1ApiError, Rd1AuthError
from .const import CONF_SERIAL, CONF_TOKEN, DOMAIN, SERIAL_RE

_SERIAL = re.compile(SERIAL_RE)


def _host_from_discovery(info: Any) -> str:
    host = getattr(info, "host", None)
    if not host:
        host = info.get("host")  # dict fallback for tests
    return str(host).rstrip(".")


def entry_title(name: str, host: str) -> str:
    """Integration row: device name plus the address HA talks to."""
    host = host.strip().rstrip(".")
    name = (name or "").strip()
    if not name:
        return host
    if not host:
        return name
    return f"{name} · {host}"


class Rd1ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for RD1."""

    VERSION = 1

    def __init__(self) -> None:
        super().__init__()
        self._discovered_host: str | None = None
        self._catalog: dict[str, Any] | None = None
        self._discovery_placeholders: dict[str, str] = {}
        self._token: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return Rd1OptionsFlow()

    async def _validate_host(self, host: str, token: str | None = None) -> dict[str, Any]:
        """Fetch /api/ha from the host; raise ValueError with a reason on failure."""
        session = aiohttp_client.async_get_clientsession(self.hass)
        client = Rd1ApiClient(session, host, token)
        try:
            catalog = await client.get_catalog()
        except Rd1AuthError as exc:
            raise ValueError("invalid_auth") from exc
        except (Rd1ApiError, TimeoutError) as exc:
            raise ValueError("unreachable") from exc
        if catalog.get("ha_api") != 1:
            raise ValueError("unsupported_api")
        serial = str(catalog.get("serial") or "")
        if not _SERIAL.match(serial):
            raise ValueError("bad_serial")
        self._catalog = catalog
        return catalog

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            self._token = str(user_input.get(CONF_TOKEN) or "").strip() or None
            try:
                catalog = await self._validate_host(host, self._token)
            except ValueError as exc:
                errors["base"] = str(exc)
            else:
                await self.async_set_unique_id(str(catalog["serial"]))
                self._abort_if_unique_id_configured()
                return self._make_entry(host, str(catalog["serial"]), catalog)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str, vol.Optional(CONF_TOKEN): str}),
            errors=errors,
        )

    async def async_step_zeroconf(self, discovery_info: Any) -> ConfigFlowResult:
        """mDNS discovery: `_rd1._tcp.local.` with serial/product TXT records."""
        host = _host_from_discovery(discovery_info)
        props: dict[str, Any] = getattr(discovery_info, "properties", {}) or {}
        serial = str(props.get("serial") or "")
        product = str(props.get("product") or "")

        if not _SERIAL.fullmatch(serial):
            return self.async_abort(reason="bad_serial")
        await self.async_set_unique_id(serial)
        # Не перенаправляем действующий токен по одному объявлению mDNS.
        self._abort_if_unique_id_configured()

        self._discovered_host = host
        self._discovery_placeholders = {
            "serial": serial or "?",
            "product": product or "?",
            "host": host,
        }
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._discovered_host
            self._token = str(user_input.get(CONF_TOKEN) or "").strip() or None
            try:
                catalog = await self._validate_host(host, self._token)
            except ValueError as exc:
                # Голова с паролем: спросить токен ещё раз, остальное - отказ
                if str(exc) != "invalid_auth":
                    return self.async_abort(reason=str(exc))
                errors["base"] = "invalid_auth"
            else:
                if catalog["serial"] != self.unique_id:
                    return self.async_abort(reason="bad_serial")
                self._abort_if_unique_id_configured()
                return self._make_entry(host, str(catalog["serial"]), catalog)
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=vol.Schema({vol.Optional(CONF_TOKEN): str}),
            description_placeholders=self._discovery_placeholders,
            errors=errors,
        )

    def _make_entry(self, host: str, serial: str, catalog: dict[str, Any]) -> ConfigFlowResult:
        name = str(catalog.get("name") or catalog.get("product") or serial)
        return self.async_create_entry(
            title=entry_title(name, host),
            data={
                CONF_HOST: host, CONF_SERIAL: serial,
                **({"site_id": catalog["site_id"]} if catalog.get("site_id") else {}),
                **({CONF_TOKEN: self._token} if self._token else {}),
            },
        )


class Rd1OptionsFlow(OptionsFlow):
    """Change the controller address without removing the integration."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = str(self.config_entry.data.get(CONF_HOST) or "")
        current_token = str(self.config_entry.data.get(CONF_TOKEN) or "")
        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            token = str(user_input.get(CONF_TOKEN) or "").strip() or None
            session = aiohttp_client.async_get_clientsession(self.hass)
            client = Rd1ApiClient(session, host, token)
            try:
                catalog = await client.get_catalog()
            except Rd1AuthError:
                errors["base"] = "invalid_auth"
            except (Rd1ApiError, TimeoutError):
                errors["base"] = "unreachable"
            else:
                if catalog.get("ha_api") != 1:
                    errors["base"] = "unsupported_api"
                elif not _SERIAL.fullmatch(str(catalog.get("serial") or "")):
                    errors["base"] = "serial_mismatch"
                elif str(catalog["serial"]) != str(self.config_entry.data.get(CONF_SERIAL)) and not (
                    user_input.get("replace") and token and token != current_token and
                    catalog.get("site_id") and catalog.get("site_id") == (
                        self.config_entry.data.get("site_id") or
                        "site_" + str(self.config_entry.data[CONF_SERIAL]).lower().replace("-", "_")
                    ) and not any(e.entry_id != self.config_entry.entry_id and
                                  e.data.get(CONF_SERIAL) == catalog["serial"]
                                  for e in self.hass.config_entries.async_entries(DOMAIN))
                ):
                    errors["base"] = "serial_mismatch"
                else:
                    name = str(catalog.get("name") or catalog.get("product") or catalog.get("serial"))
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        unique_id=str(catalog["serial"]),
                        data={
                            **{k: v for k, v in self.config_entry.data.items() if k != CONF_TOKEN},
                            CONF_HOST: host,
                            "registry_serial": self.config_entry.data.get("registry_serial", self.config_entry.data[CONF_SERIAL]),
                            CONF_SERIAL: catalog["serial"],
                            "site_id": catalog.get("site_id"),
                            **({CONF_TOKEN: token} if token else {}),
                        },
                        title=entry_title(name, host),
                    )
                    await self.hass.config_entries.async_reload(self.config_entry.entry_id)
                    return self.async_create_entry(title="", data={})
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=current): str,
                    vol.Optional("replace", default=False): bool,
                    vol.Optional(CONF_TOKEN, description={"suggested_value": current_token}): str,
                }
            ),
            errors=errors,
        )
