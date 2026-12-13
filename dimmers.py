import asyncio
from datetime import datetime
import logging
import random

from pymodbus.exceptions import ConnectionException, ModbusIOException, ModbusException

class WB_Dimmer():
    dimmer_types = ['WB_MRGBW_D', 'WB-MDM3']

    def __init__(self, d_type, address, client, gw_lock) -> None:
        if d_type not in self.dimmer_types:
            raise ValueError('Unsupported dimmer type.')
        self.client = client
        self.gw_lock = gw_lock          # общая приоритетная блокировка шлюза (высокий приоритет)
        self.address = int(address)
        self.log = logging.getLogger()
        self.type = d_type
        if d_type == 'WB_MRGBW_D':
            self.chanels = [None, None, None, None]
        else:  # WB-MDM3
            self.chanels = [None, None, None]

    def __str__(self) -> str:
        return self.type

    async def get_update(self, wd=0):
        count = 0
        while True:
            try:
                async with self.gw_lock.high():
                    response = await self.client.read_holding_registers(0, count=len(self.chanels), device_id=int(self.address))
                if response.isError():
                    raise ModbusException(f'isError при чтении {self.type} адрес {self.address}')
                for n, reg in enumerate(response.registers):
                    self.chanels[n] = int(reg)
                return 0
            except Exception as e:
                self.log.warning(f'Ошибка считывания данных modbus для {self.type} адрес {self.address} : {e}')
                if wd > 0:
                    count = count + 1
                if (wd - count) < 0:
                    return 1
                await asyncio.sleep(0)

    async def push_data(self, data, chanals, wd=0):
        count = 0
        self.log.info(f'Новые данные для {self.address} канал {chanals} : {data}')
        while not self.client.connected:
            self.log.info(f'Нет соединения  {self.client.connected}')
            if wd > 0:
                count = count + 1
            if (wd - count) < 0:
                return 1
            await asyncio.sleep(random.random()/5)
        count = 0
        while True:
            try:
                async with self.gw_lock.high():
                    # Копию каналов берём ПОД блокировкой, прямо перед записью: пишутся все каналы
                    # диммера разом, и две одновременные команды на разные каналы (движение включает
                    # прихожую и холл) иначе затирали друг друга — вторая писала старый 0 в канал первой.
                    tmp_ch = list(self.chanels)     # копия: при ошибке записи self.chanels не портится
                    for ch in chanals:
                        if (self.type == 'WB-MDM3') and (data > 100):
                            tmp_ch[ch] = 100
                        else:
                            tmp_ch[ch] = data
                    self.log.debug(f'Новые значения каналов {tmp_ch}')
                    result = await self.client.write_registers(0, tmp_ch, device_id=int(self.address))
                    if result.isError():
                        raise ModbusException(f'isError при записи {self.type} адрес {self.address}')
                    self.chanels = tmp_ch
                self.log.debug(f'Успешно записали в {self.type} адрес {self.address} значения: {tmp_ch}')
                return 0
            except Exception as e:
                self.log.warning(f'Ошибка записи данных modbus для {self.type} адрес {self.address} : {e}')
                if wd > 0:
                    count = count + 1
                if (wd - count) < 0:
                    return 1
                await asyncio.sleep(random.random()/2)