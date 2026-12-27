import asyncio
import csv
import re
import statistics
import struct
import time
from collections import deque
from contextlib import ExitStack
from datetime import datetime

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakBluetoothNotAvailableError
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str

from charge import ChargeTracker, MAX_STEP_S, START_A
from diagnostics import EXTRA, MODEL, PROTECTIONS, decode_extra, history_dir, production_date, protection_text

EXPECTED_CELLS = 13
SERVICE, NOTIFY, REQUEST = map(normalize_uuid_str, ("ff00", "ff01", "ff02"))
READ = {
    3: bytes.fromhex("DD A5 03 00 FF FD 77"),
    4: bytes.fromhex("DD A5 04 00 FF FC 77"),
    5: bytes.fromhex("DD A5 05 00 FF FB 77"),
    0xAA: bytes.fromhex("DD A5 AA 00 FF 56 77"),
    0xA0: bytes.fromhex("DD A5 A0 00 FF 60 77"),
}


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


def scale_factor(data):
    offset = 23 + data[22] * 2
    return 10 if data[20] & 0x80 or (len(data) > offset and data[offset] == 0x88) else 100


def basic_info(data):
    if len(data) < 23:
        raise ValueError("Неполный кадр параметров BMS")
    count, sensors = data[21:23]
    end = 23 + sensors * 2
    if not 1 <= count <= 32 or len(data) < end:
        raise ValueError("Некорректное число групп или термодатчиков")
    volts, current = struct.unpack_from(">Hh", data)
    protection = struct.unpack_from(">H", data, 16)[0]
    temperatures = tuple(None if raw in (0, 0xFFFF) else (raw - 2731) / 10
                         for (raw,) in struct.iter_unpack(">H", data[23:end]))
    if volts in (0, 0xFFFF) or data[19] > 100:
        raise ValueError("Недостоверное напряжение или процент заряда BMS")
    return volts / 100, current / scale_factor(data), data[19], data[20], protection, count, temperatures


def battery_details(data):
    remaining, capacity, cycles = struct.unpack_from(">HHH", data, 4)
    scale = scale_factor(data)
    low, high = struct.unpack_from(">HH", data, 12)
    date_word = int.from_bytes(data[10:12], "big")
    tail = data[23 + data[22] * 2:]
    return {
        "remaining": remaining / scale, "capacity": capacity / scale, "cycles": cycles,
        "production": production_date(date_word), "ntc_count": data[22],
        "scale": scale, "extra_hex": tail.hex(" ").upper(),
        "alarm_word": tail[1:3].hex().upper() if len(tail) >= 3 else None,
        "cycle_word": f"{cycles:04X}",
        "balance": (low | (high << 16)) & ((1 << data[21]) - 1),
        "firmware": f"{data[18] >> 4}.{data[18] & 15}",
    }


async def probe(link, register):
    """One bounded read per register per run, never enters configuration mode."""
    try:
        async with asyncio.timeout(0.9):
            payload = await link.read(register)
        return decode_extra(register, payload), "получено"
    except TimeoutError:
        return None, "нет ответа"
    except (ValueError, BleakError, OSError):
        return None, "нет данных"


def cell_voltages(data, count):
    if len(data) != count * 2:
        raise ValueError(f"Кадры 0x03/0x04 расходятся: {count} групп, {len(data)} байт напряжений")
    cells = struct.unpack(f">{count}H", data)
    if any(v in (0, 0xFFFF) for v in cells):
        raise ValueError("Получено отсутствующее или нулевое напряжение группы. Проверьте показания BMS")
    return cells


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
            elif current >= START_A:
                self.idle.clear()
            elif -1 <= current < START_A:
                self.idle.append((t, (volts * 1000, *cells)))
        elif current >= -1:
            events.append(self.finish("Конец нагрузки"))
            if current < START_A:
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


async def discover_boards(selected=""):
    """Scan only. Keep the existing priority for automatic connections."""
    found = await BleakScanner.discover(timeout=4, return_adv=True)
    candidates = []
    for dev, adv in found.values():
        name = (adv.local_name or dev.name or "").upper()
        if selected:
            if dev.address.upper() != selected:
                continue
        elif SERVICE not in adv.service_uuids and not re.search(r"SP14S004|JBD|XIAOXIANG|JIABAIDA", name):
            continue
        priority = 2 if MODEL in name else int("SP14S004" in name)
        candidates.append((priority, adv.rssi, dev, adv.local_name or dev.name))
    return sorted(candidates, key=lambda row: row[:2], reverse=True)


def board_list(candidates):
    return [dict(address=dev.address, name=name, rssi=rssi) for _, rssi, dev, name in candidates]


async def monitor(send, address, *, extended=False, phone=None):
    folder = history_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / datetime.now().strftime("JBD_%Y%m%d_%H%M%S_%f.csv")
    header = ["время", "адрес", "тип", "событие", "батарея_В", "ток_А", "заряд_проц",
              "маска_MOSFET", "маска_защит", "датчики_С", "групп", "разброс_мВ",
              "просадка_батареи_мВ", "группы_к_проверке"]
    header += [f"группа_{n}_мВ" for n in range(1, 33)]
    header += [f"просадка_{n}_мВ" for n in range(1, 33)]
    header += ["интервал_между_кадрами_мс", "частота_опроса_Гц"]
    header += ["мощность_Вт", "остаток_Ач", "ёмкость_Ач", "циклы", "балансировка_групп",
               "сеанс_заряда", "режим_заряда", "заряд_с", "принято_Ач", "принято_Втч",
               "пик_заряда_А", "пик_заряда_Вт", "пропуски_заряда"]
    origin = time.monotonic()
    selected = address
    previous = None
    tracker = ChargeTracker()
    extra_queue = deque(EXTRA if extended else ())
    identity = {}
    probe_status = {f"{reg:02X}": "ожидание" for reg in extra_queue}
    next_probe = origin
    last_counter_read = None
    last_balance_log = -60.
    header += ["прошивка", "дата_производства", "сумма_групп_мВ", "разность_с_батареей_мВ",
               "мин_группы_мВ", "макс_группы_мВ", "медиана_мВ", "баланс_маска", "хвост_03_hex"]
    header += ["счётчики_AA", "время_AA", "делитель_тока"]
    counters_csv = ""
    with path.open("x", encoding="utf-8-sig", newline="") as file, ExitStack() as cleanup:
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

        def finish_charge():
            summary = tracker.finish("Наблюдение за зарядкой остановлено")
            if summary:
                event(summary)

        cleanup.callback(finish_charge)
        while True:
            # The BLE client context has exited before the phone is invited to connect.
            if phone is not None and phone.is_set():
                tracker.disconnect()
                previous = None
                event("Пауза опроса для телефона")
                send("gap", "phone")
                while phone.is_set():
                    await asyncio.sleep(.2)
                event("Возврат опроса на ПК")
                if extended:
                    identity.clear()
                    counters_csv = ""
                    last_counter_read = None
                    extra_queue = deque((0xAA, 0x05, 0xA0))
                    probe_status = {f"{reg:02X}": "ожидание" for reg in extra_queue}
                    next_probe = 0
            analysis = LoadAnalysis()
            try:
                send("status", "Поиск BMS по Bluetooth…")
                candidates = await discover_boards(selected)
                if extended and not selected:
                    send("nearby", board_list(candidates))
                if not candidates:
                    send("status", "BMS не найдена. Повторяю поиск…")
                    continue

                for _, rssi, dev, ble_name in candidates:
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
                            while client.is_connected and not (phone is not None and phone.is_set()):
                                try:
                                    raw_info = await link.read(3)
                                except TimeoutError:
                                    if validated or link.response or "write" not in tx.properties:
                                        raise
                                    link.response = True
                                    raw_info = await link.read(3)
                                info = basic_info(raw_info)
                                stamp = datetime.now().astimezone()
                                basic_t = time.monotonic()
                                volts, current, soc, mos, mask, count, temperatures = info
                                fields = (volts, current, soc, hex(mos), f"0x{mask:04X}",
                                          "|".join("" if temp is None else str(temp) for temp in temperatures), count)
                                if not validated:
                                    validated = True
                                    selected = dev.address.upper()
                                    send("status", f"Подключено · {dev.name or selected} · только чтение")
                                    event(f"Подключение к {selected}. BMS сообщает {count} групп")
                                details = battery_details(raw_info)
                                balance = details["balance"]
                                groups = "|".join(str(i + 1) for i in range(count) if balance & (1 << i))
                                old_mask, old_mos, old_balance = previous if previous is not None else (0, mos, 0)
                                if mask & ~old_mask:
                                    text = "Активна при первом чтении" if previous is None else "Обнаружена защита"
                                    event(f"{text}: {protection_text(mask & ~old_mask)}", fields, stamp)
                                if old_mask & ~mask:
                                    event(f"Защита больше не активна: {protection_text(old_mask & ~mask)}",
                                          fields, stamp)
                                if (old_mos ^ mos) & 2:
                                    event("Разрядный MOSFET " + ("включён" if mos & 2 else "выключен"),
                                          fields, stamp)
                                if (old_mos ^ mos) & 1:
                                    event("Зарядный MOSFET " + ("включён" if mos & 1 else "выключен"),
                                          fields, stamp)
                                if old_balance != balance and basic_t - last_balance_log >= 60:
                                    event("Балансировка групп " + groups.replace("|", ", ") if balance
                                          else "Балансировка выключена", fields, stamp)
                                    last_balance_log = basic_t
                                previous = mask, mos, balance

                                raw_cells = await link.read(4)
                                cells = cell_voltages(raw_cells, count)
                                t = time.monotonic()
                                frame_delay = (t - basic_t) * 1000
                                if rate and t - rate[-1] > MAX_STEP_S:
                                    summary = analysis.finish("Пауза в замерах под нагрузкой")
                                    if summary:
                                        event(summary)
                                    analysis = LoadAnalysis()
                                    rate.clear()
                                    send("gap", None)
                                rate.append(t)
                                hz = (len(rate) - 1) / (t - rate[0]) if len(rate) > 1 else 0
                                spread = max(cells) - min(cells)
                                pack, drops, suspects, events = analysis.update(t, volts, current, cells)
                                charge, changes = tracker.update(
                                    basic_t, volts, current, soc, cells, details["remaining"], details["capacity"],
                                    blocked=bool(mask) or not (mos & 1),
                                )
                                events.extend(changes)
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
                                    round(volts * current, 2), details["remaining"], details["capacity"],
                                    details["cycles"], groups,
                                    *((charge or {}).get(key) for key in
                                      ("number", "status", "seconds", "ah", "wh", "peak_a", "peak_w", "gaps")),
                                    details["firmware"], details["production"], sum(cells),
                                    sum(cells) - round(volts * 1000), min(cells), max(cells),
                                    statistics.median(cells), hex(balance), details["extra_hex"],
                                    counters_csv, identity.get("counter_time"), details["scale"],
                                ])
                                if t - last_flush >= 1:
                                    file.flush()
                                    last_flush = t
                                details.update(address=selected, name=ble_name or selected,
                                               protection=protection_text(mask), timestamp=stamp.isoformat(),
                                               probe_status=probe_status.copy(), **identity)
                                sample = (t - origin, info, cells, spread, pack, drops, suspects,
                                          hz, frame_delay, analysis.active)
                                send("reading", (sample, details, charge))
                                if phone is not None and phone.is_set():
                                    break
                                if last_counter_read is not None and t - last_counter_read >= 300:
                                    extra_queue.append(0xAA)
                                    last_counter_read = None
                                if extra_queue and current > -1 and t >= next_probe and not mask:
                                    register = extra_queue.popleft()
                                    name = EXTRA[register]
                                    result, status = await probe(link, register)
                                    probe_status[f"{register:02X}"] = status
                                    if result is not None:
                                        identity[name] = result
                                        if register == 0xAA:
                                            last_counter_read = t
                                            identity["counter_time"] = stamp.strftime("%H:%M:%S")
                                            counters_csv = "|".join(
                                                f"{bit}:{value}" for bit, value in result.items() if value is not None
                                            )
                                    else:
                                        identity.pop(name, None)
                                        if register == 0xAA:
                                            identity.pop("counter_time", None)
                                            counters_csv = ""
                                    next_probe = time.monotonic() + 2
                                    event(f"Чтение 0x{register:02X} · {status}")
                                if charge and charge["status"] == "charging":
                                    # Limit multi-hour CSV volume. Resume fast sampling at the first pause.
                                    await asyncio.sleep(max(0, 1 - (time.monotonic() - basic_t)))
                            if phone is None or not phone.is_set():
                                raise OSError("Соединение Bluetooth разорвано")
                            summary = analysis.finish("Пауза для телефона во время нагрузки")
                            if summary:
                                event(summary)
                        break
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
                            tracker.disconnect()
                            summary = analysis.finish("Связь потеряна во время нагрузки")
                            if summary:
                                event(summary)
                            event(f"Пауза опроса: {exc}")
                            raise
                        send("status", f"{dev.name or dev.address}: {exc}. Повторяю поиск…")
                if phone is None or not phone.is_set():
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except BleakBluetoothNotAvailableError as exc:
                send("status", f"Bluetooth недоступен ({exc.reason.name}). Проверьте адаптер и доступ BLE…")
                await asyncio.sleep(5)
            except OSError as exc:
                if exc.errno in (13, 28):
                    raise
                send("status", f"{exc}. Повторяю поиск…")
                await asyncio.sleep(2)
            except Exception as exc:
                send("status", f"{exc}. Повторяю поиск…")
                await asyncio.sleep(2)
