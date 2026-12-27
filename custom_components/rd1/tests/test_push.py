"""Канал изменений (GET /api/events): настоящий Home Assistant против подменной головы.

Подменная голова это маленький сервер aiohttp на этом же компьютере: каталог, состояние и
WebSocket, в который тест сам кладёт кадры. Проверяется то, чего не видно на стенде: возврат
к опросу при обрыве, старая прошивка без канала, смена каталога.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from aiohttp import web  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.rd1.const import (  # noqa: E402
    CONF_HOST,
    CONF_SERIAL,
    CONF_TOKEN,
    DOMAIN,
    POLL_INTERVAL,
    PUSH_POLL_INTERVAL,
)

SERIAL = "RD1C-A1B2C3"


class FakeHead:
    """Голова щита с одним входом: /api/ha, /api/status и, если push, /api/events."""

    def __init__(self, push: bool = True) -> None:
        self.push = push
        self.rev = 1
        self.key = False
        self.sockets: list[web.WebSocketResponse] = []
        self.opened: list[float] = []
        self.full = False
        self.status_calls = 0
        self.auth: list[str | None] = []
        self.runner: web.AppRunner | None = None
        self.host = ""

    def catalog(self) -> dict:
        return {
            "ha_api": 1, "rev": self.rev, "product": "controller2", "serial": SERIAL, "name": "Щит",
            "sw_version": "0.2.15", "hw_version": "k2",
            "entities": [{
                "platform": "binary_sensor", "id": "sw.in1", "name": "Клавиша",
                "state": {"is_on": {"ptr": "/d/sw/in1", "valid": "/d/sw/online"}},
            }],
        }

    def status(self) -> dict:
        return {"ha_rev": self.rev, "d": {"sw": {"online": True, "in1": self.key}}}

    async def _ha(self, request: web.Request) -> web.Response:
        return web.json_response(self.catalog())

    async def _status(self, request: web.Request) -> web.Response:
        self.status_calls += 1
        return web.json_response(self.status())

    async def _events(self, request: web.Request) -> web.StreamResponse:
        self.auth.append(request.headers.get("Authorization"))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        self.opened.append(asyncio.get_running_loop().time())
        if self.full:                                  # нет места слушателю: голова закрывает сразу
            await ws.close()
            return ws
        await ws.send_json({"ha_rev": self.rev, "seq": 1, "d": self.status()["d"]})
        async for _ in ws:
            pass
        return ws

    async def send(self, frame: dict) -> None:
        for ws in self.sockets:
            if not ws.closed:
                await ws.send_json(frame)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/api/ha", self._ha)
        app.router.add_get("/api/status", self._status)
        if self.push:
            app.router.add_get("/api/events", self._events)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.host = f"127.0.0.1:{site._server.sockets[0].getsockname()[1]}"  # noqa: SLF001

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()


async def _setup(hass: HomeAssistant, head: FakeHead):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL,
                            data={CONF_HOST: head.host, CONF_SERIAL: SERIAL, CONF_TOKEN: "t0ken"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entity_id = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, f"{SERIAL}:binary_sensor:sw.in1")
    assert entity_id
    return entry, coordinator, entity_id


async def _until(cond, what: str, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        assert loop.time() < end, what
        await asyncio.sleep(0.01)


async def test_changes_arrive_without_polling(socket_enabled, hass: HomeAssistant, enable_custom_integrations) -> None:
    head = FakeHead()
    await head.start()
    try:
        entry, coordinator, key = await _setup(hass, head)
        await _until(lambda: coordinator.push_connected, "канал изменений не открылся")
        assert head.auth == ["Bearer t0ken"]
        assert coordinator.update_interval == PUSH_POLL_INTERVAL
        assert hass.states.get(key).state == "off"
        polls = head.status_calls

        # нажатие: кадр с устройством целиком, HA показывает его сразу, без запроса состояния
        await head.send({"ha_rev": 1, "seq": 2, "d": {"sw": {"online": True, "in1": True}}})
        await _until(lambda: hass.states.get(key).state == "on", "нажатие не дошло")
        await head.send({"ha_rev": 1, "seq": 3, "d": {"sw": {"online": True, "in1": False}}})
        await _until(lambda: hass.states.get(key).state == "off", "отпускание не дошло")
        # модуль пропал со связи: сущность недоступна
        await head.send({"ha_rev": 1, "seq": 4, "d": {"sw": {"online": False}}})
        await _until(lambda: hass.states.get(key).state == "unavailable", "потеря связи не дошла")
        assert head.status_calls == polls
        # мусор в канале ничего не ломает
        await head.send({"what": "ever"})
        await head.send({"ha_rev": 1, "seq": 5, "d": {"sw": {"online": True, "in1": True}}})
        await _until(lambda: hass.states.get(key).state == "on", "кадр после мусора не дошёл")

        # обрыв канала: снова опрос раз в 5 с, и сразу один запрос, чтобы узнать пропущенное
        head.key = False
        for ws in head.sockets:
            await ws.close()
        await _until(lambda: not coordinator.push_connected, "обрыв не замечен")
        assert coordinator.update_interval == POLL_INTERVAL
        await _until(lambda: hass.states.get(key).state == "off", "после обрыва состояние не перечитано")

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await head.stop()


async def test_channel_reopens_in_a_second(socket_enabled, hass: HomeAssistant, enable_custom_integrations,
                                           monkeypatch) -> None:
    monkeypatch.setattr("custom_components.rd1.coordinator.PUSH_STABLE", 0.2)
    head = FakeHead()
    await head.start()
    try:
        entry, coordinator, key = await _setup(hass, head)
        await _until(lambda: coordinator.push_connected, "канал изменений не открылся")
        await asyncio.sleep(0.3)
        # канал поработал и оборвался: он открыт снова через секунду, а не через пять
        closed = asyncio.get_running_loop().time()
        await head.sockets[0].close()
        await _until(lambda: len(head.opened) == 2 and coordinator.push_connected, "канал не открылся снова", 3.0)
        assert 0.8 < head.opened[1] - closed < 2.0
        # голова закрывает канал сразу, раз за разом: паузы растут, а не остаются в секунду
        await asyncio.sleep(0.3)
        head.full = True
        await head.sockets[1].close()
        await _until(lambda: len(head.opened) == 4, "канал не пробовали открыть снова", 6.0)
        assert head.opened[3] - head.opened[2] > 1.8
        assert coordinator.update_interval == POLL_INTERVAL

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await head.stop()


async def test_new_catalog_rev_goes_through_poll(socket_enabled, hass: HomeAssistant, enable_custom_integrations) -> None:
    head = FakeHead()
    await head.start()
    try:
        entry, coordinator, key = await _setup(hass, head)
        await _until(lambda: coordinator.push_connected, "канал изменений не открылся")
        polls = head.status_calls
        # сетап сменился: кадр с новой ревизией не применяется, каталог и состояние приносит опрос
        head.rev = 2
        head.key = True
        await head.send({"ha_rev": 2, "seq": 9, "d": {"sw": {"online": True, "in1": True}}})
        await _until(lambda: head.status_calls > polls and coordinator.rev == 2, "каталог не перечитан")
        await hass.async_block_till_done()
        assert hass.states.get(key).state == "on"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await head.stop()


async def test_old_firmware_keeps_polling(socket_enabled, hass: HomeAssistant, enable_custom_integrations) -> None:
    head = FakeHead(push=False)
    await head.start()
    try:
        entry, coordinator, key = await _setup(hass, head)
        await asyncio.sleep(0.3)                       # канал попробовали открыть: его нет (404)
        assert not coordinator.push_connected
        assert coordinator.update_interval == POLL_INTERVAL
        head.key = True
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(key).state == "on"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await head.stop()
