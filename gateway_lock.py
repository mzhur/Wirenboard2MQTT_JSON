import asyncio
from contextlib import asynccontextmanager


class ModbusGatewayLock:
    """Сериализует доступ к общему Modbus-шлюзу (один TCP/RTU-клиент на несколько
    устройств). Приоритетная блокировка: высокоприоритетные операции (диммер —
    интерактивный свет) вытесняют низкоприоритетные (опрос счётчика).

    Низкоприоритетная операция уступает — не начинает новую транзакцию, пока есть
    ожидающие высокоприоритетные. Каждая modbus-транзакция (одно чтение/запись)
    берёт блокировку отдельно, поэтому диммер ждёт в худшем случае одну транзакцию
    счётчика (~миллисекунды), а не весь цикл опроса.
    """

    def __init__(self):
        self._lock = asyncio.Lock()
        self._hp_waiters = 0

    @asynccontextmanager
    async def high(self):
        """Высокий приоритет (диммер)."""
        self._hp_waiters += 1
        try:
            async with self._lock:
                yield
        finally:
            self._hp_waiters -= 1

    @asynccontextmanager
    async def low(self):
        """Низкий приоритет (счётчик): уступает ожидающим высокоприоритетным."""
        while self._hp_waiters > 0:
            await asyncio.sleep(0)
        async with self._lock:
            yield
