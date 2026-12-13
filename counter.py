import asyncio
import json
import logging
from binascii import crc32

from pymodbus.exceptions import ConnectionException, ModbusIOException, ModbusException

log = logging.getLogger()

# --- Карта регистров WB-MAP6S (ЧЕРНОВИК — сверить вживую на Фазе 3) ---
# Все величины — Input RO (FC 0x04). word_order: порядок 16-битных слов для
# многорегистровых значений ('big' = старшее слово первым, 'little' = младшее первым).
#
# Общие регистры: (key, addr, regs, signed, scale, word_order, ndigits, name, device_class, state_class, unit)
_COMMON = [
    ("v", 4313, 1, False, 0.01, "big", 1, "Напряжение", "voltage",   "measurement", "V"),
    ("f", 4344, 1, False, 0.01, "big", 2, "Частота",    "frequency", "measurement", "Hz"),
]

# Поканальные величины:
# (suffix, regs, signed, scale, word_order, ndigits, name, device_class, state_class, unit, addrs[6])
_PER_CHANNEL = [
    ("i",  2, False, 2.44141e-7, "big",    3, "Ток",            "current",      "measurement",      "A",   [5146, 5144, 5142, 9242, 9240, 9238]),
    ("p",  2, True,  2.44141e-4, "big",    1, "Мощность",       "power",        "measurement",      "W",   [4870, 4868, 4866, 8966, 8964, 8962]),
    ("pf", 1, True,  0.001,      "big",    3, "Коэф. мощности", "power_factor", "measurement",      None,  [4287, 4286, 4285, 8383, 8382, 8381]),
    ("e",  4, False, 1e-5,       "little", 5, "Энергия",        "energy",       "total_increasing", "kWh", [4620, 4616, 4612, 8716, 8712, 8708]),
]

NUM_CHANNELS = 6


def _combine(regs, word_order):
    """Собирает список 16-битных регистров в одно целое по порядку слов."""
    words = list(regs)
    if word_order == "little":
        words = words[::-1]
    val = 0
    for w in words:
        val = (val << 16) | (w & 0xFFFF)
    return val


def _decode(regs, signed, word_order, scale, ndigits):
    """Декодирует сырые регистры в физическую величину."""
    raw = _combine(regs, word_order)
    if signed:
        bits = 16 * len(regs)
        if raw >= 1 << (bits - 1):
            raw -= 1 << bits
    return round(raw * scale, ndigits)


class WB_MAP6S():
    """Многоканальный счётчик электроэнергии WB-MAP6S.

    Только чтение (Input-регистры). Публикует MQTT autodiscovery и единый
    JSON-state по контракту из WB-MAP6S_ENTITIES.md.
    """

    def __init__(self, client, cfg, meter_id, topic_prefix, mqtt, gw_lock):
        self.client = client
        self.mqtt = mqtt
        self.gw_lock = gw_lock          # общая приоритетная блокировка шлюза (низкий приоритет)
        self.address = int(cfg.get("address"))
        self.meter_id = meter_id
        self.name = cfg.get("name", meter_id)
        self.poll_interval = cfg.get("poll_interval", 10)
        self.channel_names = cfg.get("channels", {})
        # state topic: <prefix>sensor/<meter_id>  → .../state
        self.state_topic = f"{topic_prefix}sensor/{meter_id}"
        self.log = logging.getLogger()
        self.sensors = self._build_sensors()
        self.values = {}

    def _build_sensors(self):
        """Разворачивает карту регистров в плоский список спецификаций сенсоров."""
        sensors = []
        for key, addr, regs, signed, scale, wo, nd, name, dc, sc, unit in _COMMON:
            sensors.append(dict(key=key, addr=addr, regs=regs, signed=signed, scale=scale,
                                word_order=wo, ndigits=nd, name=name,
                                device_class=dc, state_class=sc, unit=unit,
                                object_id=f"{self.meter_id}_{key}"))
        for suffix, regs, signed, scale, wo, nd, name, dc, sc, unit, addrs in _PER_CHANNEL:
            for ch in range(NUM_CHANNELS):
                cn = ch + 1
                ch_label = self.channel_names.get(str(cn), f"Канал {cn}")
                key = f"ch{cn}_{suffix}"
                sensors.append(dict(key=key, addr=addrs[ch], regs=regs, signed=signed, scale=scale,
                                    word_order=wo, ndigits=nd, name=f"{ch_label} {name}",
                                    device_class=dc, state_class=sc, unit=unit,
                                    object_id=f"{self.meter_id}_{key}"))
        return sensors

    def _device_block(self):
        return {"identifiers": [f"wb-map6s-{self.address}"],
                "name": self.name, "manufacturer": "Wirenboard", "model": "WB-MAP6S"}

    def discovery_payloads(self):
        """Возвращает [(config_topic, json_payload)] для всех сенсоров."""
        out = []
        for s in self.sensors:
            cfg = {"~": self.state_topic,
                   "object_id": s["object_id"],
                   "unique_id": crc32(s["object_id"].encode("utf-8")),
                   "name": s["name"],
                   "stat_t": "~/state",
                   "value_template": f"{{{{ value_json.{s['key']} }}}}",
                   "device": self._device_block()}
            if s["device_class"]:
                cfg["device_class"] = s["device_class"]
            if s["state_class"]:
                cfg["state_class"] = s["state_class"]
            if s["unit"]:
                cfg["unit_of_measurement"] = s["unit"]
            out.append((f"homeassistant/sensor/{s['object_id']}/config", json.dumps(cfg)))
        return out

    def publish_discovery(self):
        for topic, payload in self.discovery_payloads():
            self.mqtt.publish(topic, payload, retain=True)
        self.log.info(f"WB-MAP6S {self.meter_id}: опубликовали discovery для {len(self.sensors)} сенсоров")

    async def read_sensor(self, s):
        # низкий приоритет: уступаем диммеру на общем шлюзе
        async with self.gw_lock.low():
            rr = await self.client.read_input_registers(s["addr"], count=s["regs"], device_id=self.address)
        if rr.isError():
            raise ModbusException(f"isError при чтении {s['key']} @ {s['addr']}")
        return _decode(rr.registers, s["signed"], s["word_order"], s["scale"], s["ndigits"])

    async def poll_once(self):
        """Один цикл опроса: читает все сенсоры, публикует JSON-state."""
        for s in self.sensors:
            try:
                self.values[s["key"]] = await self.read_sensor(s)
            except (ConnectionException, ModbusIOException, ModbusException) as e:
                self.log.info(f"WB-MAP6S {self.meter_id}: ошибка чтения {s['key']} @ {s['addr']}: {e}")
        if self.values:
            self.mqtt.publish(f"{self.state_topic}/state", json.dumps(self.values), retain=True)

    async def poll_loop(self, stop):
        """Периодический опрос до установки события stop."""
        self.log.info(f"WB-MAP6S {self.meter_id}: старт опроса, интервал {self.poll_interval}s")
        while not stop.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass
        self.log.info(f"WB-MAP6S {self.meter_id}: опрос остановлен")
