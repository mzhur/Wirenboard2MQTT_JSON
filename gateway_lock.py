import asyncio
import time
from contextlib import asynccontextmanager


class ModbusGatewayLock:
    """Сериализует доступ к общему Modbus-шлюзу (один TCP/RTU-клиент на несколько
    устройств) с приоритетами:

    - high()  — диммер: запись яркости (команды HA и UDP-энкодер). Никогда не ждёт
      низкоприоритетных и UDP-окна.
    - low()   — счётчик: фоновый опрос. Уступает: (1) пока есть ожидающие high,
      (2) пока идёт UDP-сессия диммирования (после последнего UDP-пакета не прошло
      udp_quiet секунд).

    Цель UDP-окна: во время вращения энкодера поток UDP-пакетов даёт диммеру
    эксклюзивный доступ к шлюзу — инкременты пишутся максимально быстро, а опрос
    счётчика полностью откладывается до тишины udp_quiet секунд.

    Гранулярность — одна modbus-транзакция: лок держится миллисекунды, поэтому диммер
    вклинивается между чтениями счётчика.
    """

    def __init__(self, udp_quiet=1.0):
        self._lock = asyncio.Lock()
        self._hp_waiters = 0
        self._udp_quiet = udp_quiet
        self._udp_block_until = 0.0     # monotonic-дедлайн блокировки низкого приоритета

    def note_udp(self):
        """Вызывается на КАЖДЫЙ UDP-пакет: продлевает эксклюзив диммера — счётчик
        не стартует, пока не будет тишины udp_quiet секунд."""
        self._udp_block_until = time.monotonic() + self._udp_quiet

    @asynccontextmanager
    async def high(self):
        """Высокий приоритет (диммер): не блокируется ни счётчиком, ни UDP-окном."""
        self._hp_waiters += 1
        try:
            async with self._lock:
                yield
        finally:
            self._hp_waiters -= 1

    @asynccontextmanager
    async def low(self):
        """Низкий приоритет (счётчик): уступает high-операциям и активной UDP-сессии."""
        while self._hp_waiters > 0 or time.monotonic() < self._udp_block_until:
            await asyncio.sleep(0.02)
        async with self._lock:
            yield
