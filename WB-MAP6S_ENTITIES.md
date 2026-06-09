# Фаза 1 — HA-сущности WB-MAP6S и autodiscovery (контракт)

Счётчик: **WB-MAP6S**, Modbus slave **56**, шина **Modbus TCP `192.168.55.197`** (порт 23).
6 токовых каналов, общее напряжение (одно), частота. Все регистры — **Input RO** (FC 0x04).

Объём (выбрано: **Стандарт**): на канал — ток, активная мощность, коэф. мощности,
прямая активная энергия; плюс общие напряжение и частота. Итого **26 сенсоров**.

## Сенсоры и классы HA

| Ключ (JSON) | Величина | `device_class` | `state_class` | unit |
|---|---|---|---|---|
| `v` | Напряжение (общее) | `voltage` | `measurement` | `V` |
| `f` | Частота | `frequency` | `measurement` | `Hz` |
| `chN_i` | Ток канала N | `current` | `measurement` | `A` |
| `chN_p` | Активная мощность N | `power` | `measurement` | `W` |
| `chN_pf` | Коэф. мощности N | `power_factor` | `measurement` | — (0..1) |
| `chN_e` | Активная энергия (прямая) N | `energy` | `total_increasing` | `kWh` |

N = 1..6. `total_increasing` для энергии → корректно для HA Energy dashboard
(регистр счётчика — нарастающий пожизненный итог).

## Формат состояния (один JSON-топик на устройство)

State topic: `englishmile/sensor/wb_map6s_56/state`, публикуется с `retain=True`,
период обновления — конфигурируемый (по умолчанию ~10 с).

```json
{
  "v": 230.1, "f": 50.0,
  "ch1_i": 1.23, "ch1_p": 280.5, "ch1_pf": 0.98, "ch1_e": 12.34567,
  "ch2_i": 0.0,  "ch2_p": 0.0,   "ch2_pf": 0.0,  "ch2_e": 0.0,
  "...": "ch3..ch6 аналогично"
}
```

## Discovery-конфиг (на каждый сенсор)

Топик: `homeassistant/sensor/<object_id>/config`, `retain=True`.
Пример для активной мощности канала 1:

```json
{
  "~": "englishmile/sensor/wb_map6s_56",
  "object_id": "wb_map6s_56_ch1_p",
  "unique_id": "<crc32(wb_map6s_56_ch1_p)>",
  "name": "Channel 1 Power",
  "device_class": "power",
  "state_class": "measurement",
  "unit_of_measurement": "W",
  "stat_t": "~/state",
  "value_template": "{{ value_json.ch1_p }}",
  "device": {
    "identifiers": ["wb-map6s-56"],
    "name": "WB-MAP6S 56",
    "manufacturer": "Wirenboard",
    "model": "WB-MAP6S"
  }
}
```

- `unique_id` — по аналогии с `WB_Light.unique_id()` (crc32 от `object_id`).
- Все 26 сенсоров несут общий блок `device` → группируются в одно устройство в HA.
- `value_template` тянет своё поле из общего JSON-состояния.

## Конфиг счётчика (предложение для `settings.conf`)

Рядом с `devices`/`lights` на TCP-шине добавить секцию `meters`. Имя устройства и
дружелюбные имена каналов берутся отсюда (по умолчанию — «Channel N»):

```json
"meters": {
  "wb_map6s_56": {
    "type": "WB-MAP6S",
    "address": 56,
    "name": "Квартирный щит",
    "poll_interval": 10,
    "channels": { "1": "Кухня", "2": "Комнаты", "3": "...", "4": "...", "5": "...", "6": "..." }
  }
}
```

## Карта регистров (ЧЕРНОВИК — сверить вживую на Фазе 3)

Извлечено парсингом вики, требует проверки на реальном счётчике (slave 56).

Общие: `Urms` 4313 (u16, ×0.01 → V); частота 4344 (u16, ×0.01 → Hz).

| Величина | формат, масштаб | Ch1 | Ch2 | Ch3 | Ch4 | Ch5 | Ch6 |
|---|---|---|---|---|---|---|---|
| Irms | u32, ×2.44141e‑7 A | 5146 | 5144 | 5142 | 9242 | 9240 | 9238 |
| P | s32, ×2.44141e‑4 W | 4870 | 4868 | 4866 | 8966 | 8964 | 8962 |
| PF | s16, ×0.001 | 4287 | 4286 | 4285 | 8383 | 8382 | 8381 |
| Энергия (фвд) | u64 LE (4 рег.), ×1e‑5 kWh | 4620 | 4616 | 4612 | 8716 | 8712 | 8708 |

Источник: https://wiki.wirenboard.com/wiki/WB-MAP6S_Data_Registers_v.2
