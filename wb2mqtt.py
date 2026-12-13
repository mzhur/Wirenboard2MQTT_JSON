import time
import asyncio, logging, signal, json, argparse, sys, os
from pymodbus.client import AsyncModbusTcpClient, AsyncModbusSerialClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from dimmers import WB_Dimmer
from HA_lights import WB_Light
from counter import WB_MAP6S
from msw import WB_MSW
from gateway_lock import ModbusGatewayLock
from datetime import datetime
from gmqtt import Client as MQTTClient
import uvloop
from socket import socket, AF_INET, SOCK_DGRAM, SOL_SOCKET, SO_REUSEADDR
#read settings from configuration file (json)

# Уровень логирования: по умолчанию ERROR (прод), переопределяется env WB_LOG_LEVEL=INFO/DEBUG
LOG_LEVEL = getattr(logging, os.environ.get('WB_LOG_LEVEL', 'ERROR').upper(), logging.ERROR)
exit_status = 0

def createParser ():
    parser = argparse.ArgumentParser()
    parser.add_argument ('-c', '--config', default='settings.conf')
    return parser
parser = createParser()

with open(parser.parse_args().config) as f:
        CONFIG = json.load(f)
# Валидация конфигурации (импорт клиентов pymodbus 3.x теперь безусловный, см. выше)
if not CONFIG.get('serial_port') and not CONFIG.get('modbus_tcp_server'):
    sys.exit("В конфигурационном файле не обнаружен протокол по которому будем общаться с устройствами")
if CONFIG.get('mqtt_host') is None:
    sys.exit("В конфигурационном файле не обнаружен адрес MQTT сервера")
if CONFIG.get('udp_server') is None:
    sys.exit("В конфигурационном файле не обнаружен адрес UDP сервера")
if CONFIG.get('udp_port') is None:
    sys.exit("В конфигурационном файле не обнаружен адрес UDP порта")




asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())

f_name = f"wb{CONFIG['udp_port']}.log"
try:
    logging.basicConfig(filename=f_name,filemode='a',level = LOG_LEVEL)
except:
    with open(f_name,'w') as f:
        f.write(f_name)
        logging.basicConfig(filename=f_name,filemode='a',level = LOG_LEVEL)

log = logging.getLogger()

STOP = asyncio.Event()

WB_DIMMERS = {}
WB_LIGHTS = {}
WB_METERS = {}
SENSORS = {}

mqtt = MQTTClient("wirenboardlight-"+str(CONFIG['udp_port']))


def publish_state(topic, payload):
    # Состояние светильников — всегда retained (2026-11-13): раньше после команд публиковалось без retain,
    # и в брокере оставалось стартовое значение → HA после рестарта получал устаревшее состояние.
    mqtt.publish(topic, payload, qos=1, retain=True)

async def on_message(client, topic, payload, qos, properties):
    global exit_status
    log.debug('[RECV MSG {}] TOPIC: {} PAYLOAD: {} QOS: {} PROPERTIES: {}'
                 .format(client._client_id, topic, payload, qos, properties))
    result = 0
    # 2026-11-13: HA шлёт команды в <topic>/cmd (cmd_t в discovery), выключатели LightRotarySensor — в <topic>/set.
    # Так мост знает источник: формат команд у них одинаковый ({"state":"OFF"}).
    for light in WB_LIGHTS:
        if topic in (f'{WB_LIGHTS[light].topic}/set', f'{WB_LIGHTS[light].topic}/cmd'):
            try:
                message = json.loads(str(payload, 'utf-8'))
                L = WB_LIGHTS[light]
                rule = L.switch_full is not None or bool(L.switch_full_secs)
                async with L.cmd_lock:
                    # Запоздавшая команда HA (шаг нарастания раз в 1 с, ушедший до того, как HA узнал о нажатии)
                    # не должна перебить нажатие выключателя (13.11: «выкл» совпал с шагом — свет остался гореть).
                    if rule and topic.endswith('/cmd') and time.monotonic() - L.switch_at < 1.0:
                        log.info(f'{light}: команда HA {message} < 1 с после нажатия выключателя — игнор')
                        L.publish_state()
                        continue
                    if rule and topic.endswith('/set'):
                        L.switch_at = time.monotonic()
                    if topic.endswith('/set') and (L.switch_full is not None or L.switch_full_secs) and 'state' in message:
                        # двойное нажатие/дребезг кнопки: «выкл» в течение 0,7 с после нашего подъёма до 255 — игнорируем
                        # (13.11 дважды: первое нажатие → 255, второе через ~10 мс → выкл)
                        if message['state'] != 'ON' and time.monotonic() - L.switch_full_at < 0.7:
                            log.info(f'Выключатель {light}: {message} через <0,7 с после подъёма до 255 — дребезг, игнор')
                            L.publish_state()
                            continue
                        # нажатие выключателя: включить → сразу 255; выключить при яркости ниже порога → 255 (без мигания)
                        young = bool(L.switch_full_secs) and time.monotonic() - L.on_at < L.switch_full_secs
                        dim = L.switch_full is not None and L.brightness < L.switch_full
                        if (message['state'] == 'ON' and not L.state) or \
                           (message['state'] != 'ON' and L.state and L.brightness < L.brightness_scale and (young or dim)):
                            log.info(f'Выключатель {light}: {message} при {"вкл" if L.state else "выкл"} {L.brightness} → 255')
                            message = {'state': 'ON', 'brightness': L.brightness_scale}
                            L.switch_full_at = time.monotonic()
                    if ('brightness' in message):
                        result = await WB_LIGHTS[light].set_brightness(message['brightness'])
                    if ('state' in message):
                        if message['state'] == 'ON':
                            result = await WB_LIGHTS[light].on()
                        else:
                            result = await WB_LIGHTS[light].off()
                    if result > 0:
                        exit_status = 1
                        log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Многократная ошибка записи в modbus, выходим для перезапуска\n")
                        STOP.set()                
                    WB_LIGHTS[light].publish_state()
            except:
                log.warning('ERROR JSON DECODE WITH [RECV MSG {}] TOPIC: {} PAYLOAD: {} QOS: {} PROPERTIES: {}'
                 .format(client._client_id, topic, payload, qos, properties))
    return 0                    

mqtt.on_message = on_message


def on_connect(client, flags, rc, properties):
    # gmqtt переподключается сам, но подписки сессии MQTT 5 (без session expiry) брокер
    # не хранит: после рестарта mosquitto (needrestart, 15.10) команды HA перестали доходить.
    # Поэтому подписываемся заново на каждом подключении; при первом WB_LIGHTS ещё пуст —
    # подписка делается в init_loop после создания светильников.
    for name in WB_LIGHTS:
        client.subscribe(WB_LIGHTS[name].topic + '/set', qos=2)
        client.subscribe(WB_LIGHTS[name].topic + '/cmd', qos=2)
        client.publish(f'{WB_LIGHTS[name].topic}/state', WB_LIGHTS[name].to_json(), retain=True)
    if WB_LIGHTS:
        log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - MQTT переподключение: подписались заново на {len(WB_LIGHTS)} светильников")

mqtt.on_connect = on_connect


def ask_exit(*args):
    log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Start exitin by user request\n")
    STOP.set()

class UDPWorker:
    def __init__(self, gw_lock):
        self.gw_lock = gw_lock

    def connection_made(self, transport):
        self.transport = transport
        log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Создали udp server")

    def connection_lost(self, exc):
        # uvloop при закрытии транспорта вызывает этот метод; без него — AttributeError в логах
        log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - UDP server закрыт")

    def datagram_received(self, data, addr):
        # эксклюзив диммера на время UDP-серии: откладываем опрос счётчика
        self.gw_lock.note_udp()
        log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - UDP packet from {addr} sensor {data[0]} light {(data[4] << 24) | (data[3] << 16) | (data[2] << 8) | data[1]} increment {int.from_bytes([data[6],data[5]], byteorder='big', signed=True)}")
        id_light = (data[4] << 24) | (data[3] << 16) | (data[2] << 8) | data[1]
        for light in WB_LIGHTS:
            log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Light number {WB_LIGHTS[light].unique_id()//10} for light {id_light}")
            if (WB_LIGHTS[light].unique_id()//10 == id_light):
                WB_LIGHTS[light].brightness_increment = WB_LIGHTS[light].brightness_increment + int.from_bytes([data[6],data[5]], byteorder='big', signed=True)
                log.info(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Для светильника {WB_LIGHTS[light].unique_id()//10} увеличить яркость на {WB_LIGHTS[light].brightness_increment}") 
           


def make_client():
    """Создаёт async modbus-клиент pymodbus 3.x по конфигу.
    ВАЖНО: вызывать только внутри запущенного event loop — конструктор клиента
    обращается к asyncio.get_running_loop()."""
    if CONFIG.get('serial_port'):
        log.warning('Запускаем соединение по протоколу Modbus RTU')
        return AsyncModbusSerialClient(CONFIG['serial_port'],
                                       baudrate=9600, bytesize=8, stopbits=2, parity='N')
    log.warning('Запускаем соединение по протоколу Modbus TCP')
    return AsyncModbusTcpClient(CONFIG['modbus_tcp_server'], port=CONFIG.get('modbus_tcp_port', 23))


async def init_loop(loop):
    # Обработчики сигналов регистрируем на УЖЕ запущенном loop (надёжнее под uvloop)
    loop.add_signal_handler(signal.SIGINT, ask_exit)
    loop.add_signal_handler(signal.SIGTERM, ask_exit)

    # Modbus-клиент pymodbus 3.x создаётся ВНУТРИ запущенного loop
    client = make_client()
    connected = await client.connect()
    log.warning(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - Modbus connect: {connected}")

    # Общая приоритетная блокировка шлюза: диммер (high) вытесняет счётчик (low);
    # UDP-серия диммирования откладывает опрос счётчика на udp_quiet секунд после
    # последнего пакета (по умолчанию 1с)
    gw_lock = ModbusGatewayLock(CONFIG.get('udp_quiet', 1.0))

    server_socket = socket(AF_INET, SOCK_DGRAM)
    server_socket.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
    server_socket.bind(('', CONFIG['udp_port']))
    transport, _ = await loop.create_datagram_endpoint(lambda: UDPWorker(gw_lock), sock=server_socket)
    await mqtt.connect(CONFIG['mqtt_host'])

    bg_tasks = []   # фоновые задачи (sync_brightness ламп + опрос счётчиков) — отменяем при остановке

    # Диммеры и светильники (если заданы в конфиге). Создаём ДО старта опроса
    # счётчиков, чтобы стартовое чтение состояния диммеров прошло первым.
    if CONFIG.get('lights'):
        for addr in CONFIG['devices']:
            WB_DIMMERS[int(addr)] = WB_Dimmer(CONFIG['devices'][addr], addr, client, gw_lock)
            if await WB_DIMMERS[int(addr)].get_update(wd=5):
                raise ValueError('Не смогли получить от диммера текущие состояния регистров')
            log.info(f"Создали объект диммера адрес: {addr}, тип: {CONFIG['devices'][addr]}")

        log.info(f"Диммеры: {WB_DIMMERS}")
        for name in CONFIG['lights']:
            WB_LIGHTS[name] = WB_Light(WB_DIMMERS[CONFIG['lights'][name]['address']], CONFIG['lights'][name]['chanels'], name, 'englishmile/light/', CONFIG['lights'][name]['name'], publish=publish_state)
            WB_LIGHTS[name].switch_full = CONFIG['lights'][name].get('switch_full')
            WB_LIGHTS[name].switch_full_secs = CONFIG['lights'][name].get('switch_full_secs')
            if WB_LIGHTS[name].state:
                await WB_LIGHTS[name].on()
            bg_tasks.append(asyncio.create_task(WB_LIGHTS[name].sync_brightness()))
            log.info(f"Создали объект светильника имя: {name}, адрес: {CONFIG['lights'][name]['address']}, каналы {CONFIG['lights'][name]['chanels']}")

        for name in WB_LIGHTS:
            log.info(f'Подписываемся: {WB_LIGHTS[name].topic}/set')
            mqtt.subscribe(WB_LIGHTS[name].topic + '/set', qos=2)
            mqtt.subscribe(WB_LIGHTS[name].topic + '/cmd', qos=2)
            mqtt.publish(f'homeassistant/light/{name}/config', WB_LIGHTS[name].to_json('init'), retain=True)
            mqtt.publish(f'{WB_LIGHTS[name].topic}/state', WB_LIGHTS[name].to_json(), retain=True)

    # Счётчики (WB-MAP6S и т.п.) — только чтение, низкий приоритет на общем шлюзе.
    # Конфиги без секции "meters" этот блок пропускают.
    for meter_id, mcfg in CONFIG.get('meters', {}).items():
        WB_METERS[meter_id] = WB_MAP6S(client, mcfg, meter_id, 'englishmile/', mqtt, gw_lock)
        WB_METERS[meter_id].publish_discovery()
        bg_tasks.append(asyncio.create_task(WB_METERS[meter_id].poll_loop(STOP)))
        log.info(f"Создали счётчик {meter_id}, адрес {mcfg.get('address')}")

    # Датчики WB-MSW (движение/климат) — плейнтекст-топики как у прежнего motion.service,
    # низкий приоритет на шлюзе. Конфиги без секции "sensors" этот блок пропускают.
    for sensor_id, scfg in CONFIG.get('sensors', {}).items():
        SENSORS[sensor_id] = WB_MSW(client, scfg, sensor_id, mqtt, gw_lock)
        bg_tasks.append(asyncio.create_task(SENSORS[sensor_id].poll_loop(STOP)))
        log.info(f"Создали датчик {sensor_id}, адрес {scfg.get('address')}")

    await STOP.wait()
    # Останавливаем фоновые задачи (опрос счётчиков, sync_brightness) до закрытия
    # modbus-клиента, чтобы не было исключений/«pending task» на полузакрытом соединении
    for t in bg_tasks:
        t.cancel()
    if bg_tasks:
        await asyncio.gather(*bg_tasks, return_exceptions=True)
    transport.close()
    await mqtt.disconnect()
    client.close()
    server_socket.close()
    if exit_status > 0:
        sys.exit(1)


if __name__ == '__main__':
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(init_loop(loop))
    finally:
        loop.close()