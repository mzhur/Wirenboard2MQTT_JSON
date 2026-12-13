# План миграции на Python 3.13 + pymodbus 3.x

Перенос моста Wirenboard ↔ MQTT с Python 3.8 / pymodbus ≤2.x на **Python 3.13.13** /
**pymodbus 3.13**. gmqtt и uvloop в коде не меняются — вся миграция вокруг pymodbus
(полностью переписанный async-слой в 3.x).

## Зависимости (`requirements.txt`)

```
pymodbus==3.13.0
pyserial==3.5
gmqtt==0.7.0
uvloop==0.22.1
```

venv: `/home/homeassistant/wbmqtt/venv` (Python 3.13.13).

## Карта изменений API (pymodbus old → 3.13)

| Что | pymodbus ≤2.x (текущий код) | pymodbus 3.13 |
|---|---|---|
| Импорт клиента | `from pymodbus.client.asynchronous.tcp import AsyncModbusTCPClient` | `from pymodbus.client import AsyncModbusTcpClient, AsyncModbusSerialClient` |
| Фабрика/планировщик | `ModbusClient(schedulers.ASYNC_IO, …)` → `(loop, client)` | прямой конструктор `AsyncModbusTcpClient(host, port=…)` |
| Когда создавать клиент | до запуска loop | **только внутри запущенного loop** (конструктор зовёт `get_running_loop()`) |
| Подключение | неявно через фабрику | `await client.connect()` (корутина) |
| Доступ к методам | `client.protocol.read_holding_registers(…)` | `client.read_holding_registers(…)` (без `.protocol`) |
| Чтение | `read_holding_registers(0, N, unit=addr)` | `read_holding_registers(0, count=N, device_id=addr)` |
| Запись | `write_registers(0, vals, unit=addr)` | `write_registers(0, vals, device_id=addr)` |
| Serial-параметры | `port=…, baudrate=9600, method="rtu", bytesize=8, stopbits=2, parity='N'` | `AsyncModbusSerialClient(port, baudrate=9600, bytesize=8, stopbits=2, parity='N')` (framer=RTU по умолчанию) |
| Ошибки протокола | ловились через `except` | ответ с `response.isError()`; обрыв связи → `ConnectionException`/`ModbusIOException` |
| Признак связи | `client.connected` | `client.connected` (без изменений) |

---

## Фаза 0 — Структурный каркас (без логики устройств)

Цель: процесс стартует на 3.13, поднимается event loop, modbus-клиент **создаётся
внутри loop** и коннектится по TCP, MQTT подключается, корректное завершение по сигналу.
Логика устройств пока отключена.

**`wb2mqtt.py`:**
- Импорты: убрать `pymodbus.client.asynchronous.*` и `schedulers`; добавить
  `from pymodbus.client import AsyncModbusTcpClient, AsyncModbusSerialClient`.
- `__main__`: убрать создание клиента отсюда (нет running loop). Оставить
  `loop = asyncio.new_event_loop()` (вместо deprecated `get_event_loop`), регистрацию
  SIGINT/SIGTERM, `loop.run_until_complete(init_loop(loop))`. uvloop:
  `set_event_loop_policy(uvloop.EventLoopPolicy())` оставить (на 3.13 работает) или
  перейти на `uvloop.install()`.
- `init_loop(loop)`: **внутри** создать клиент по конфигу и подключиться:
  ```python
  if CONFIG.get('serial_port'):
      client = AsyncModbusSerialClient(CONFIG['serial_port'],
                  baudrate=9600, bytesize=8, stopbits=2, parity='N')   # framer=RTU по умолчанию
  else:
      client = AsyncModbusTcpClient(CONFIG['modbus_tcp_server'], port=23)
  await client.connect()
  ```
  Дальше — пока заглушки вместо создания диммеров/светильников, MQTT connect/disconnect,
  `STOP.wait()`, teardown.

**Acceptance:** запуск под `venv/bin/python3.13`, успешный `connect()` к
`192.168.55.197:23` и к `mosquitto`, чистый выход по SIGTERM, без трейсбеков.

---

## Фаза 1 — HA-сущность счётчика и autodiscovery

Цель: до кодинга зафиксировать модель данных и формат MQTT discovery, чтобы модуль
(Фаза 2) сразу публиковал в готовый контракт.

**Что определить:**
1. **Тип сущности.** WB-MAP6S — многоканальный счётчик электроэнергии → домен **`sensor`**
   (несколько сенсоров на канал), сгруппированных в один HA-`device` через блок `device`
   в discovery-конфиге.
2. **Набор величин** (что реально читаем из регистров и публикуем). Кандидаты на канал:

   | Величина | `device_class` | `state_class` | `unit_of_measurement` |
   |---|---|---|---|
   | Напряжение | `voltage` | `measurement` | `V` |
   | Ток | `current` | `measurement` | `A` |
   | Активная мощность | `power` | `measurement` | `W` |
   | Потреблённая энергия | `energy` | `total_increasing` | `kWh` |
   | Коэф. мощности (cosφ) | `power_factor` | `measurement` | — |
   | Частота | `frequency` | `measurement` | `Hz` |

3. **Формат состояния.** Один JSON-`state_topic` на устройство + `value_template` на
   каждый сенсор (экономнее по MQTT, как сделано для светильников) — рекомендуется —
   против отдельного state-топика на каждый сенсор.
4. **Discovery-контракт:** топик `homeassistant/sensor/<object_id>/config`, поля `~`,
   `unique_id` (по аналогии с `WB_Light.unique_id()` — crc32 от имени/адреса/канала),
   `name`, `device_class`, `state_class`, `unit_of_measurement`, `state_topic`,
   `value_template`, общий блок `device` (`identifiers`, `name`, `manufacturer`,
   `model: WB-MAP6S`), `retain=True` при публикации.
5. **Карта регистров** WB-MAP6S — какие holding/input-регистры соответствуют выбранным
   величинам и каким каналам (нужна вместе с modbus-адресом счётчика).

**Предусловие:** modbus-адрес счётчика на TCP-шине и его точная модель/карта регистров
(в текущих конфигах счётчика нет — `settings.conf` содержит только диммер `60`).

**Deliverable:** зафиксированный список сенсоров с `device_class`/`state_class`/`unit` +
шаблон discovery-payload и схема state-топика — то, под что Фаза 2 пишет код.

---

## Фаза 2 — Модуль счётчика (`counter.py` / `WB_MAP6S`) под новую структуру

Почему счётчик первым: **только чтение**, без записи, без brightness-машины и UDP —
минимальная вертикаль для обкатки нового read-пути pymodbus и обработки ошибок.

- Дописать `WB_MAP6S` (сейчас пустая заглушка): периодическое чтение регистров через
  новый API
  ```python
  rr = await client.read_holding_registers(addr, count=N, device_id=meter_addr)
  if rr.isError(): ...        # протокольная ошибка
  values = rr.registers
  ```
  обработка `ConnectionException`/`ModbusIOException` (обрыв) отдельно от `isError()`
  (протокол), watchdog по аналогии с диммером.
- Сначала читать и логировать значения (проверка modbus), затем добавить публикацию в
  MQTT (discovery + state) по контракту из Фазы 1.

---

## Фаза 3 — Отладка счётчика по Modbus TCP

- Прогон против реального WB-MAP6S по TCP (при недоступности железа — против
  `pymodbus.server`-симулятора локально).
- Проверить: корректность значений, `isError()`, поведение при обрыве/реконнекте,
  публикацию в MQTT.
- Довести до стабильной работы — это валидация всей новой структуры modbus.

---

## Фаза 4 — Перенос `dimmers.py` (`WB_Dimmer`) на новый API

После того как структура доказана на счётчике:
- `get_update`: `self.client.protocol.read_holding_registers(0, len, unit=…)` →
  `await self.client.read_holding_registers(0, count=len(self.chanels), device_id=int(self.address))`
  + `isError()`.
- `push_data`: убрать `.protocol`, `unit=`→`device_id=`,
  `write_registers(0, vals, device_id=…)` + `isError()`; `self.client.connected` оставить.
- `__init__`: убрать неработающий детект транспорта (`.connected` есть у обоих клиентов) —
  передавать `connection_type` явно из `init_loop`.
- `HA_lights.py` — без изменений (работает через `self.dimmer`).

---

## Фаза 5 — Отладка диммеров по TCP

- TCP-коннект, чтение+запись регистров, brightness, инкремент яркости по UDP, watchdog.
- Боевая шина: `settings.conf` (диммер WB-MDM3, адрес 60, `192.168.55.197`).

---

## Фаза 6 — Отладка RTU

- `AsyncModbusSerialClient` с параметрами из кода (9600/8/N/2, framer RTU).
- Конфиги `rtu100.conf` (`/dev/ttyS0`, RGBW 100/103) и `rtu108.conf`
  (`/dev/ttyUSB1`, RGBW 108).
- Основной кандидат на сюрпризы — serial-транспорт pymodbus 3.x на этом железе.

---

## Деплой (после Фаз 5–6)

Обновить systemd-юниты (`wbtcp2mqtt`, `wbrtu100mqtt`, `wbrtu108mqtt`):
`WorkingDirectory=/home/homeassistant/wbmqtt`,
`ExecStart=…/wbmqtt/venv/bin/python3.13 wb2mqtt.py …`. Конфиги переносятся как есть.
Поочерёдный перезапуск с возможностью отката на `/wirenboard` (Python 3.8).

---

## Сквозные технические заметки

- Клиент pymodbus 3.x **обязан** создаваться внутри запущенного loop.
- `unit=` → `device_id=`, `count` — keyword, `.protocol` убран, `connect()` — корутина.
- Ошибки: обрыв → исключение, протокол → `response.isError()` (две разные ветки в watchdog).
- Мёртвые импорты (`base64`/`http`/`unittest`) и баг `exit_status` (без `global`) —
  почистить попутно.
