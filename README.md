# Wirenboard2MQTT JSON

Мост между устройствами Wiren Board на шине Modbus и Home Assistant через MQTT.
Управляет светом, публикует показания счётчика и датчиков, поддерживает MQTT Discovery для светильников и счётчика.

| Устройство | Возможности |
| --- | --- |
| WB-MRGBW-D, WB-MDM3 | Включение, выключение и регулировка яркости. Один светильник может объединять несколько каналов диммера. |
| WB-MAP6S | Напряжение, частота, ток, активная мощность, коэффициент мощности и накопленная энергия. |
| WB-MSW | Движение, температура, влажность и освещённость. |

Мост подключается к одной шине через последовательный порт **Modbus RTU** (9600, 8N2) или через шлюз **Modbus TCP**. Для нескольких шин запустите отдельный экземпляр на каждую с собственным конфигурационным файлом и уникальным `udp_port`.

## Установка и запуск

Понадобятся Python 3.13, доступный MQTT-брокер и подключение к шине Modbus. Для RTU пользователю процесса нужен доступ к последовательному порту.

```bash
git clone --branch python3.13-migration https://github.com/mzhur/Wirenboard2MQTT_JSON.git
cd Wirenboard2MQTT_JSON
python3.13 -m venv venv
venv/bin/python -m pip install -r requirements.txt
```

Создайте локальный `settings.conf` в формате JSON. Файл игнорируется Git.
В примере ниже замените адрес брокера, адрес и порт шлюза и адрес устройства на свои.

```json
{
  "mqtt_host": "mqtt.local",
  "modbus_tcp_server": "192.0.2.10",
  "modbus_tcp_port": 502,
  "udp_server": "127.0.0.1",
  "udp_port": 7077,
  "devices": {
    "1": "WB_MRGBW_D"
  },
  "lights": {
    "desk": {
      "address": 1,
      "chanels": [0],
      "name": "Свет над столом"
    }
  }
}
```

- Для RTU замените `modbus_tcp_server` и `modbus_tcp_port` полем `"serial_port": "/dev/ttyUSB0"`. Для TCP задайте порт шлюза явно. Если поле пропущено, мост использует порт 23.
- В `devices` укажите адреса диммеров и их типы `WB_MRGBW_D` или `WB-MDM3`. Поле `chanels` принимает один номер канала или список. Нумерация начинается с нуля.
- Счётчики задаются в необязательной секции `meters`. Формат и список показателей описаны в [WB-MAP6S_ENTITIES.md](WB-MAP6S_ENTITIES.md).
- Датчики WB-MSW задаются в необязательной секции `sensors`. Для каждого датчика укажите `address` и при необходимости свой префикс `topic` (по умолчанию `hall`).
- Мост принимает UDP-пакеты от энкодеров на `udp_port` на всех IPv4-интерфейсах. Ключ `udp_server` обязателен для проверки конфигурации.

Запустите мост из каталога репозитория.

```bash
venv/bin/python wb2mqtt.py -c settings.conf
```

Для запуска через systemd в каталоге [systemd](systemd/) есть примеры юнитов. Перед установкой подставьте своего пользователя, рабочий каталог, путь к Python и имя конфигурации. Журнал моста пишется в `wb<udp_port>.log` в рабочем каталоге. Установите `WB_LOG_LEVEL=INFO` для диагностики.

## Темы MQTT

В Home Assistant настройте интеграцию MQTT с тем же брокером и включите Discovery для автоматического добавления светильников и счётчиков.

`<light_prefix>` и `<sensor_prefix>` обозначают базовые префиксы тем света и счётчиков. Их значения заданы в [wb2mqtt.py](wb2mqtt.py).

| Тема | Назначение |
| --- | --- |
| `homeassistant/light/<id>/config` | MQTT Discovery для светильника |
| `<light_prefix>/<id>/cmd` | Команды Home Assistant |
| `<light_prefix>/<id>/set` | Команды настенных выключателей |
| `<light_prefix>/<id>/state` | Состояние и яркость светильника, сохраняются брокером (retained) |
| `homeassistant/sensor/<id>/config` | MQTT Discovery для показателя счётчика |
| `<sensor_prefix>/<meter_id>/state` | Показания счётчика в JSON, сохраняются брокером (retained) |
| `<topic>/motion` | Движение WB-MSW, значение `1` или `0` |
| `<topic>/Temperature`, `<topic>/Humidity`, `<topic>/Lux` | Показания WB-MSW в JSON |

Чтобы включить светильник `desk` на заданной яркости, отправьте эту команду в `<light_prefix>/desk/cmd`.

```json
{"state": "ON", "brightness": 80}
```

Максимальная яркость — 255 для WB-MRGBW-D и 100 для WB-MDM3. При вращении энкодера мост публикует итоговую яркость после 0,3 с без новых изменений.

## Лицензия

[GNU General Public License v3](LICENSE).
