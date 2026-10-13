import asyncio
import json
import logging
import time

from pymodbus.exceptions import ConnectionException, ModbusIOException, ModbusException

log = logging.getLogger()

# --- WB-MSW (датчик движения/климата) — Input-регистры (FC 0x04) ---
# Движение: рег 283 — уровень движения; гистерезис: > on — есть движение, < off — нет.
# Климат: (topic_suffix, json_key, addr, signed, scale)
# CO2 (рег 8) не опрашиваем: модуля в датчике нет, регистр всегда 65535.
MOTION_REG = 283
_ENV = [
    ("Temperature", "Temperature", 0,  True,  10),
    ("Humidity",    "Humidity",    1,  False, 10),
    ("Lux",         "Lux",         10, False, 100),
]


class WB_MSW():
    """Датчик WB-MSW на общем шлюзе.

    Публикует в те же плейнтекст-топики, что и прежний motion.service (их ждёт
    configuration.yaml HA): <topic>/motion = 1|0 (при смене и раз в republish
    секунд), <topic>/<Temperature|Humidity|Lux> = {"<имя>": значение} раз в
    env_interval секунд. Шлюз — низкий приоритет (уступает диммеру).
    """

    def __init__(self, client, cfg, sensor_id, mqtt, gw_lock):
        self.client = client
        self.mqtt = mqtt
        self.gw_lock = gw_lock
        self.sensor_id = sensor_id
        self.address = int(cfg["address"])
        self.topic = cfg.get("topic", "hall")
        self.motion_interval = cfg.get("motion_interval", 0.2)
        self.env_interval = cfg.get("env_interval", 30)
        self.republish = cfg.get("republish", 60)
        self.on_level = cfg.get("on", 50)
        self.off_level = cfg.get("off", 40)
        self.motion = None              # None — ещё не публиковали
        self.log = logging.getLogger()

    async def _read(self, addr):
        async with self.gw_lock.low():
            rr = await self.client.read_input_registers(addr, count=1, device_id=self.address)
        if rr.isError():
            raise ModbusException(f"isError при чтении рег {addr}")
        return rr.registers[0]

    def _publish_motion(self):
        self.mqtt.publish(f"{self.topic}/motion", "1" if self.motion else "0", qos=1)

    async def poll_env(self):
        for suffix, key, addr, signed, scale in _ENV:
            try:
                raw = await self._read(addr)
            except (ConnectionException, ModbusIOException, ModbusException) as e:
                self.log.info(f"WB-MSW {self.sensor_id}: ошибка чтения {key}: {e}")
                continue
            if signed and raw >= 0x8000:
                raw -= 0x10000
            self.mqtt.publish(f"{self.topic}/{suffix}", json.dumps({key: raw / scale}), qos=1)

    async def poll_loop(self, stop):
        self.log.info(f"WB-MSW {self.sensor_id}: старт опроса, адрес {self.address}, "
                      f"движение каждые {self.motion_interval}s, климат каждые {self.env_interval}s")
        last_env = 0.0
        last_pub = 0.0
        errors = 0
        while not stop.is_set():
            try:
                level = await self._read(MOTION_REG)
                errors = 0
                new = self.motion
                if level > self.on_level:
                    new = True
                elif level < self.off_level:
                    new = False
                elif self.motion is None:
                    new = False
                now = time.monotonic()
                if new != self.motion or now - last_pub >= self.republish:
                    self.motion = new
                    self._publish_motion()
                    last_pub = now
            except (ConnectionException, ModbusIOException, ModbusException) as e:
                errors += 1
                if errors in (1, 10) or errors % 100 == 0:
                    self.log.warning(f"WB-MSW {self.sensor_id}: нет ответа от датчика ({errors} подряд): {e}")
            if time.monotonic() - last_env >= self.env_interval:
                last_env = time.monotonic()
                await self.poll_env()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.motion_interval)
            except asyncio.TimeoutError:
                pass
        self.log.info(f"WB-MSW {self.sensor_id}: опрос остановлен")
