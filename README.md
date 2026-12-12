# rd1.io for Home Assistant

## Install

1. HACS → ⋮ → Custom repositories.
2. URL: `https://github.com/rd1-io/rd1-homeassistant`  
   Category: **Integration**.
3. HACS → Integrations → **rd1.io** → Download.
4. Restart Home Assistant.
5. Settings → Devices & services → Add integration → **rd1.io**.

On the same network the device is discovered automatically. Otherwise enter the controller IP.

## Голова щита (Контроллер 2 и 3)

Подключается так же. Сущности берутся из сетапа головы: свет (с 0.3.0 и цвет, и температура ленты), розетки, входы, датчики, шторы и термостаты зон отопления (с 0.3.0), числа и сцены, каждое устройство сетапа отдельным устройством HA с комнатой из сетапа. Голове нужен токен: создайте его на странице «Сервис» контроллера и вставьте в поле «Токен».
