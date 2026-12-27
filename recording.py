"""Read live and archived JBD recordings without opening a Bluetooth connection."""
import csv
import http.client
import json
import math
import re
import time
from datetime import datetime
from charge import ChargeTracker, MAX_STEP_S
from diagnostics import history_dir, protection_text

HISTORY_NAME = re.compile(r"JBD_[0-9]{8}_[0-9]{6}_[0-9]{6}\.csv")


def history_file(name):
    root = history_dir().resolve()
    if not HISTORY_NAME.fullmatch(name):
        raise FileNotFoundError
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise FileNotFoundError
    return path


def recordings():
    files = []
    for path in history_dir().glob("JBD_*.csv"):
        try:
            size = history_file(path.name).stat().st_size
        except OSError:
            continue
        files.append({"name": path.name, "size": size})
    return sorted(files, key=lambda item: item["name"], reverse=True)


def number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Некорректное значение в записи")
    return value


def running_monitor(port):
    """Match our existing loopback server without redirects or external network access."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/state?after=999999999999999")
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            return None
        state = json.loads(response.read(256 * 1024))
        if not isinstance(state, dict) or not {"model", "sequence", "events", "running"} <= state.keys():
            return None
        if state.get("protocol") == 2 or not state["running"]:
            return state
        if HISTORY_NAME.fullmatch(state.get("csv") or ""):
            return state
        return None
    except (ValueError, OSError, TypeError, http.client.HTTPException):
        return None
    finally:
        conn.close()


class LogReader:
    def __init__(self, source=None):
        self.origin = None
        self.last = None
        self.fields = None
        self.charge = ChargeTracker()
        self.loading = False
        source = source or {}
        self.board = {k: v for k, v in (source.get("details") or {}).items() if k in ("name", "firmware")}

    def ingest(self, line, send, *, live=False):
        values = next(csv.reader([line], delimiter=";"), [])
        self.consume(values, send, live=live)

    def consume(self, values, send, *, live=False):
        if not values:
            return
        if self.fields is None:
            self.fields = values
            if not {"время", "тип", "батарея_В", "групп", "группа_1_мВ"} <= set(values):
                raise ValueError("Неподдерживаемый CSV")
            return
        row = dict(zip(self.fields, values))
        stamp = datetime.fromisoformat(row["время"])
        ts = stamp.timestamp()
        if row.get("тип") == "событие":
            if "Пауза опроса" in row["событие"]:
                self.charge.disconnect()
                self.loading = False
                self.last = None
                send("gap", "phone" if row["событие"].startswith("Пауза опроса для телефона") else None)
            send("event", stamp.strftime("%H:%M:%S.%f")[:-3] + "  " + row["событие"])
            return
        if row.get("тип") != "замер":
            return
        if self.origin is None:
            self.origin = ts
        if self.last is not None and not 0 < ts - self.last <= MAX_STEP_S:
            self.charge.disconnect()
            self.loading = False
            send("gap", None)
        self.last = ts
        t = ts - self.origin
        n = int(row["групп"])
        if not 1 <= n <= 32:
            raise ValueError("Неверное число групп")
        v, a, soc = number(row["батарея_В"]), number(row["ток_А"]), int(row["заряд_проц"])
        mask, mos = int(row["маска_защит"], 0), int(row["маска_MOSFET"], 0)
        temps = tuple(number(x) if x and x != "-273.1" else None
                      for x in row["датчики_С"].split("|")) if row["датчики_С"] else ()
        cells = tuple(int(row[f"группа_{i}_мВ"]) for i in range(1, n + 1))
        if not (0 <= soc <= 100 and 0 < v < 655.35 and abs(a) <= 3276.8 and
                0 <= mask <= 65535 and 0 <= mos <= 255 and all(0 < mv < 65535 for mv in cells)):
            raise ValueError("Некорректный замер BMS")
        drops = tuple(int(row[f"просадка_{i}_мВ"]) for i in range(1, n + 1)
                      if row.get(f"просадка_{i}_мВ"))
        if drops and len(drops) != n:
            raise ValueError("Неполные данные просадки")
        pack = int(row["просадка_батареи_мВ"]) if row.get("просадка_батареи_мВ") else None
        suspects = [int(x) for x in row.get("группы_к_проверке", "").split("|") if x]
        if any(not 1 <= i <= n for i in suspects):
            raise ValueError("Неверный номер группы")
        balance = sum(1 << (int(x) - 1) for x in row.get("балансировка_групп", "").split("|")
                      if x and 1 <= int(x) <= n)
        capacity = number(row.get("ёмкость_Ач") or 0)
        remaining = number(row.get("остаток_Ач") or 0)
        charge, _ = self.charge.update(t, v, a, soc, cells, remaining, capacity,
                                       blocked=bool(mask) or not (mos & 1))
        data = dict(self.board, address=row["адрес"], capacity=capacity or None,
                    remaining=remaining if capacity else None, balance=balance,
                    balance_known="балансировка_групп" in row,
                    cycles=int(row["циклы"]) if row.get("циклы") else None,
                    timestamp=stamp.isoformat(), production=row.get("дата_производства") or None,
                    protection=protection_text(mask), log_age=max(0, time.time()-ts) if live else 0)
        if row.get("прошивка"):
            data["firmware"] = row["прошивка"]
        data["extra_hex"] = row.get("хвост_03_hex")
        if row.get("делитель_тока") in ("10", "100"):
            data["scale"] = int(row["делитель_тока"])
        if row.get("счётчики_AA"):
            counters = {}
            for entry in row["счётчики_AA"].split("|"):
                bit, count = entry.split(":")
                if not 0 <= int(bit) < 16 or not 0 <= int(count) < 65535:
                    raise ValueError("Неверное значение счётчика защиты")
                counters[bit] = int(count)
            data.update(counters=counters, counter_time=row.get("время_AA"))
        info = (v, a, soc, mos, mask, n, temps)
        self.loading = bool(drops) or a <= -3 or (self.loading and a < -1)
        sample = (t, info, cells, max(cells)-min(cells), pack, drops, suspects,
                  number(row["частота_опроса_Гц"]) if row.get("частота_опроса_Гц") else None,
                  number(row["интервал_между_кадрами_мс"]) if row.get("интервал_между_кадрами_мс") else None,
                  self.loading)
        send("reading", (sample, data, charge))


def follow_log(monitor, source):
    reader = LogReader(source)
    try:
        path = history_file(source["csv"])
        with path.open("rb") as file:
            monitor.send("file", path)
            monitor.send("status", "Подключено через текущий журнал")
            while not monitor.cancel.is_set():
                offset = file.tell()
                line = file.readline()
                if not line.endswith(b"\n"):
                    file.seek(offset)
                    monitor.cancel.wait(.4)
                    continue
                reader.ingest(line.decode("utf-8-sig"), monitor.send, live=True)
    except (OSError, KeyError, ValueError, csv.Error) as exc:
        monitor.send("status", f"Ошибка чтения журнала · {exc}")
