"""Constants for the RD1 local REST integration."""

from datetime import timedelta

DOMAIN = "rd1"

CONF_HOST = "host"
CONF_SERIAL = "serial"
CONF_TOKEN = "token"

CATALOG_PATH = "/api/ha"
STATUS_PATH = "/api/status"
CMD_PATH = "/api/cmd"
EVENTS_PATH = "/api/events"

PLATFORMS = [
    "sensor",
    "binary_sensor",
    "switch",
    "button",
    "number",
    "light",
    "fan",
    "climate",
    "humidifier",
    "cover",
]

POLL_INTERVAL = timedelta(seconds=5)
# Пока открыт канал изменений (GET /api/events, WebSocket), опрос только страховка
PUSH_POLL_INTERVAL = timedelta(seconds=30)
PUSH_HEARTBEAT = 30          # пинг раз в столько секунд; нет ответа - канал закрыт, снова опрос
PUSH_RETRY_MIN = 1           # повтор после обрыва: 1 с, 2 с ... до минуты
PUSH_STABLE = 10             # канал прожил столько секунд: следующий повтор снова через 1 с
PUSH_RETRY_MAX = 60
PUSH_RETRY_UNSUPPORTED = 300  # прошивка без канала: вдруг её обновят
REQUEST_TIMEOUT = 8

# Serial pattern from prime/schemas/about.json: RD1S- (прошивки rd1-prime), RD1C- (голова щита)
SERIAL_RE = r"^RD1[A-Z]-[0-9A-F]{6}$"
