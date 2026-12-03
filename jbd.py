import asyncio
import csv
import os
import re
import statistics
import struct
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from bleak import BleakClient, BleakScanner
from bleak.uuids import normalize_uuid_str


MODEL = "SP14S004P14S30A"
EXPECTED_CELLS = 13
SERVICE, NOTIFY, REQUEST = map(normalize_uuid_str, ("ff00", "ff01", "ff02"))
READ = {
    3: bytes.fromhex("DD A5 03 00 FF FD 77"),
    4: bytes.fromhex("DD A5 04 00 FF FC 77"),
}
PROTECTIONS = (
    "перенапряжение группы", "низкое напряжение группы",
    "перенапряжение батареи", "низкое напряжение батареи",
    "перегрев при заряде", "переохлаждение при заряде",
    "перегрев при разряде", "переохлаждение при разряде",
    "сверхток заряда", "сверхток разряда", "короткое замыкание",
    "ошибка измерительного чипа", "блокировка MOSFET", "тайм-аут заряда",
    "бит защиты 14", "бит защиты 15",
)


def protection_text(mask):
    return ", ".join(name for bit, name in enumerate(PROTECTIONS) if mask & (1 << bit))


class Link:
    def __init__(self, client, tx):
        self.client = client
        self.tx = tx
        self.response = "write-without-response" not in tx.properties
        self.buffer = bytearray()
        self.pending = None
        self.register = None
        self.notifications = 0

    def receive(self, _, data):
        self.notifications += 1
        if self.pending is None or self.pending.done():
            return
        self.buffer.extend(data)
        while len(self.buffer) >= 4:
            start = self.buffer.find(b"\xdd")
            if start < 0:
                self.buffer.clear()
                return
            del self.buffer[:start]
            if len(self.buffer) < 4:
                return
            if self.buffer[1] != self.register:
                del self.buffer[0]
                continue
            size = self.buffer[3] + 7
            if len(self.buffer) < size:
                return
            frame = self.buffer[:size]
            checksum = (-sum(frame[2:-3])) & 0xFFFF
            if frame[-1] != 0x77 or checksum != int.from_bytes(frame[-3:-1], "big"):
                del self.buffer[0]
                continue
            if frame[2]:
                self.pending.set_exception(ValueError(f"Ответ BMS 0x{frame[2]:02X}"))
            else:
                self.pending.set_result(bytes(frame[4:-3]))
            return

    async def read(self, register):
        command = READ[register]
        self.buffer.clear()
        self.register = register
        incoming = self.notifications
        self.pending = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(2):
                await self.client.write_gatt_char(self.tx, command, response=self.response)
                return await self.pending
        except TimeoutError as exc:
            raise TimeoutError(f"Нет ответа BMS на запрос 0x{register:02X} "
                               f"(уведомлений: {self.notifications - incoming})") from exc
        finally:
            self.pending.cancel()
            self.pending = None


def basic_info(data):
    if len(data) < 23:
        raise ValueError("Неполный кадр параметров BMS")
    count, sensors = data[21:23]
    end = 23 + sensors * 2
    if not 1 <= count <= 32 or len(data) < end:
        raise ValueError("Некорректное число групп или термодатчиков")
    volts, current = struct.unpack_from(">Hh", data)
    protection = struct.unpack_from(">H", data, 16)[0]
    temperatures = tuple((raw - 2731) / 10 for (raw,) in struct.iter_unpack(">H", data[23:end])
                         if raw not in (0, 0xFFFF))
    divisor = 10 if len(data) > end and data[end] & 0x80 else 100
    return volts / 100, current / divisor, data[19], data[20], protection, count, temperatures


class LoadAnalysis:
    def __init__(self):
        self.idle = deque(maxlen=64)
        self.baseline = None
        self.active = False
        self.pack_peak = 0
        self.current_peak = 0
        self.samples = 0
        self.min_voltage = None
        self.max_spread = 0
        self.peak_group = None
        self.count = None

    def finish(self, reason):
        if not self.active:
            return ""
        self.active = False
        summary = (f"{reason}. Пиковый разряд {self.current_peak:.2f} А, минимум батареи "
                   f"{self.min_voltage:.2f} В, макс. разброс {self.max_spread} мВ. "
                   f"Замеров под нагрузкой: {self.samples}")
        if self.peak_group is None:
            return f"{summary}. Базы покоя нет"
        index, drop, excess = self.peak_group
        return (f"{summary}. Просадка батареи до {self.pack_peak / 1000:.2f} В. "
                f"Группа №{index}: {drop} мВ, {excess:+g} мВ к медиане в том же замере")

    def update(self, t, volts, current, cells):
        events = []
        if self.count != len(cells):
            self.__init__()
            self.count = len(cells)
        if not self.active:
            while self.idle and t - self.idle[0][0] > 5:
                self.idle.popleft()
            if current <= -3:
                self.active = True
                self.baseline = None
                self.pack_peak = 0
                self.current_peak = 0
                self.samples = 0
                self.min_voltage = volts
                self.max_spread = 0
                self.peak_group = None
                if len(self.idle) >= 3:
                    self.baseline = tuple(statistics.median(values) for values in
                                          zip(*(row[1] for row in self.idle)))
                self.idle.clear()
                events.append("Начало нагрузки" if self.baseline else "Начало нагрузки без базы покоя")
            elif abs(current) <= 1:
                self.idle.append((t, (volts * 1000, *cells)))
        elif current >= -1:
            events.append(self.finish("Конец нагрузки"))
            if abs(current) <= 1:
                self.idle.append((t, (volts * 1000, *cells)))
        if not self.active:
            return None, (), (), events
        self.current_peak = max(self.current_peak, -current)
        self.samples += 1
        self.min_voltage = min(self.min_voltage, volts)
        self.max_spread = max(self.max_spread, max(cells) - min(cells))
        if self.baseline is None:
            return None, (), (), events
        pack = round(self.baseline[0] - volts * 1000)
        drops = tuple(round(before - now) for before, now in zip(self.baseline[1:], cells))
        median = statistics.median(drops)
        suspects = tuple(i + 1 for i, drop in enumerate(drops) if drop >= 50 and drop - median >= 40)
        top = max(range(len(drops)), key=drops.__getitem__)
        if self.peak_group is None or drops[top] > self.peak_group[1]:
            self.peak_group = (top + 1, drops[top], drops[top] - median)
        self.pack_peak = max(self.pack_peak, pack)
        return pack, drops, suspects, events


async def monitor(send, address, *, extended=False):
    folder = Path(os.environ.get("LOCALAPPDATA", Path.cwd())) / "JBD-Diagnostics" / "history"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / datetime.now().strftime("JBD_%Y%m%d_%H%M%S_%f.csv")
    header = ["время", "адрес", "тип", "событие", "батарея_В", "ток_А", "заряд_проц",
              "маска_MOSFET", "маска_защит", "датчики_С", "групп", "разброс_мВ",
              "просадка_батареи_мВ", "группы_к_проверке"]
    header += [f"группа_{n}_мВ" for n in range(1, 33)]
    header += [f"просадка_{n}_мВ" for n in range(1, 33)]
    header += ["интервал_между_кадрами_мс", "частота_опроса_Гц"]
    origin = time.monotonic()
    selected = address
    previous = None
    with path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(header)
        file.flush()
        last_flush = origin
        send("file", path)

        def event(message, basic=(), stamp=None):
            stamp = stamp or datetime.now().astimezone()
            writer.writerow([stamp.isoformat(timespec="milliseconds"), selected, "событие", message,
                             *basic])
            file.flush()
            send("event", f"{stamp:%H:%M:%S.%f}"[:-3] + "  " + message)

        while True:
            analysis = LoadAnalysis()
            try:
                send("status", "Поиск BMS по Bluetooth…")
                found = await BleakScanner.discover(timeout=4, return_adv=True)
                candidates = []
                for dev, adv in found.values():
                    name = (adv.local_name or dev.name or "").upper()
                    if selected:
                        if dev.address.upper() != selected:
                            continue
                    elif SERVICE not in adv.service_uuids and not re.search(
                        r"SP14S004|JBD|XIAOXIANG|JIABAIDA", name
                    ):
                        continue
                    priority = 2 if MODEL in name else int("SP14S004" in name)
                    candidates.append((priority, adv.rssi, dev))
                if not candidates:
                    send("status", "BMS не найдена. Повторяю поиск…")
                    continue

                for _, rssi, dev in sorted(candidates, key=lambda row: row[:2], reverse=True):
                    validated = False
                    try:
                        send("status", f"Подключение к {dev.name or dev.address}…")
                        if extended:
                            send("device", {"name": dev.name, "address": dev.address, "rssi": rssi, "gatt": False})
                        async with BleakClient(dev, timeout=8) as client:
                            service = client.services.get_service(SERVICE)
                            if service is None:
                                raise ValueError("Отсутствует BLE-сервис JBD FF00")
                            rx, tx = service.get_characteristic(NOTIFY), service.get_characteristic(REQUEST)
                            if rx is None or tx is None:
                                raise ValueError("Отсутствуют характеристики JBD FF01/FF02")
                            link = Link(client, tx)
                            await client.start_notify(rx, link.receive)
                            if extended:
                                send("device", {"name": dev.name, "address": dev.address, "rssi": rssi,
                                                "gatt": True})
                                send("status", "BLE подключён. Читаю телеметрию BMS…")
                                await asyncio.sleep(0.25)
                            rate = deque(maxlen=21)
                            last_suspects = ()
                            while client.is_connected:
                                try:
                                    raw_info = await link.read(3)
                                except TimeoutError:
                                    if validated or not extended or link.response or "write" not in tx.properties:
                                        raise
                                    link.response = True
                                    raw_info = await link.read(3)
                                info = basic_info(raw_info)
                                stamp = datetime.now().astimezone()
                                basic_t = time.monotonic()
                                volts, current, soc, mos, mask, count, temperatures = info
                                fields = (volts, current, soc, hex(mos), f"0x{mask:04X}",
                                          "|".join(map(str, temperatures)), count)
                                if not validated:
                                    validated = True
                                    selected = dev.address.upper()
                                    send("status", f"Подключено · {dev.name or selected} · только чтение")
                                    event(f"Подключение к {selected}. BMS сообщает {count} групп")
                                old_mask, old_mos = previous if previous is not None else (0, mos)
                                if mask & ~old_mask:
                                    text = "Активна при первом чтении" if previous is None else "Обнаружена защита"
                                    event(f"{text}: {protection_text(mask & ~old_mask)}", fields, stamp)
                                if old_mask & ~mask:
                                    event(f"Защита больше не активна: {protection_text(old_mask & ~mask)}",
                                          fields, stamp)
                                if (old_mos ^ mos) & 2:
                                    event("Разрядный MOSFET " + ("включён" if mos & 2 else "выключен"),
                                          fields, stamp)
                                previous = mask, mos

                                raw_cells = await link.read(4)
                                if len(raw_cells) != count * 2:
                                    raise ValueError(f"Кадры 0x03/0x04 расходятся: {count} групп, "
                                                     f"{len(raw_cells)} байт напряжений")
                                cells = struct.unpack(f">{count}H", raw_cells)
                                t = time.monotonic()
                                frame_delay = (t - basic_t) * 1000
                                rate.append(t)
                                hz = (len(rate) - 1) / (t - rate[0]) if len(rate) > 1 else 0
                                spread = max(cells) - min(cells)
                                pack, drops, suspects, events = analysis.update(t, volts, current, cells)
                                if suspects and suspects != last_suspects:
                                    events.append("Проверить группы " + ", ".join(
                                        f"№{i} ({drops[i - 1]} мВ)" for i in suspects
                                    ))
                                last_suspects = suspects
                                for message in events:
                                    event(message, fields, stamp)
                                writer.writerow([
                                    stamp.isoformat(timespec="milliseconds"), selected, "замер", "",
                                    *fields, spread, pack, "|".join(map(str, suspects)),
                                    *cells, *[""] * (32 - count), *drops, *[""] * (32 - len(drops)),
                                    round(frame_delay, 1), round(hz, 2),
                                ])
                                if t - last_flush >= 1:
                                    file.flush()
                                    last_flush = t
                                if extended:
                                    remaining, capacity, cycles = struct.unpack_from(">HHH", raw_info, 4)
                                    scale_index = 23 + raw_info[22] * 2
                                    scale = 10 if len(raw_info) > scale_index and raw_info[scale_index] & 128 else 100
                                    balance_low, balance_high = struct.unpack_from(">HH", raw_info, 12)
                                    send("details", {
                                        "address": selected,
                                        "name": dev.name or selected,
                                        "remaining": remaining / scale,
                                        "capacity": capacity / scale,
                                        "cycles": cycles,
                                        "balance": balance_low | (balance_high << 16),
                                        "firmware": f"{raw_info[18] >> 4}.{raw_info[18] & 15}",
                                        "protection": protection_text(mask),
                                    })
                                send("sample", (t - origin, info, cells, spread, pack, drops, suspects,
                                                hz, frame_delay, analysis.active))
                            raise OSError("Соединение Bluetooth разорвано")
                    except asyncio.CancelledError:
                        summary = analysis.finish("Наблюдение завершено")
                        if summary:
                            event(summary)
                        raise
                    except Exception as exc:
                        if extended:
                            send("device", {"name": dev.name, "address": dev.address, "rssi": rssi,
                                            "gatt": False})
                        if isinstance(exc, OSError) and not validated and exc.errno in (13, 28):
                            raise
                        if validated:
                            summary = analysis.finish("Связь потеряна во время нагрузки")
                            if summary:
                                event(summary)
                            event(f"Пауза опроса: {exc}")
                            raise
                        send("status", f"{dev.name or dev.address}: {exc}. Повторяю поиск…")
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except OSError as exc:
                if exc.errno in (13, 28):
                    raise
                send("status", f"{exc}. Повторяю поиск…")
                await asyncio.sleep(2)
            except Exception as exc:
                send("status", f"{exc}. Повторяю поиск…")
                await asyncio.sleep(2)
