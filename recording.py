"""Read the running monitor's append-only CSV when the BLE device is already in use."""
import csv
import http.client
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from charge import ChargeTracker
from jbd import protection_text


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
        if re.fullmatch(r"JBD_\d{8}_\d{6}_\d{6}\.csv", state.get("csv") or ""):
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
        source = source or {}
        self.board = {k: v for k, v in (source.get("details") or {}).items() if k in ("name", "firmware")}

    def ingest(self, line, send, *, live=False):
        values = next(csv.reader([line], delimiter=";"), [])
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
                send("gap", None)
            send("event", stamp.strftime("%H:%M:%S") + "  " + row["событие"])
            return
        if row.get("тип") != "замер":
            return
        if self.origin is None:
            self.origin = ts
        if self.last is not None and not 0 < ts - self.last <= 3:
            send("gap", None)
        self.last = ts
        t = ts - self.origin
        n = int(row["групп"])
        if not 1 <= n <= 32:
            raise ValueError("Неверное число групп")
        v, a, soc = float(row["батарея_В"]), float(row["ток_А"]), int(row["заряд_проц"])
        mask, mos = int(row["маска_защит"], 0), int(row["маска_MOSFET"], 0)
        temps = tuple(float(x) if x else None for x in row["датчики_С"].split("|")) if row["датчики_С"] else ()
        cells = tuple(int(row[f"группа_{i}_мВ"]) for i in range(1, n + 1))
        drops = tuple(int(row[f"просадка_{i}_мВ"]) for i in range(1, n + 1)
                      if row.get(f"просадка_{i}_мВ"))
        pack = int(row["просадка_батареи_мВ"]) if row.get("просадка_батареи_мВ") else None
        suspects = [int(x) for x in row.get("группы_к_проверке", "").split("|") if x]
        balance = sum(1 << (int(x) - 1) for x in row.get("балансировка_групп", "").split("|")
                      if x and 1 <= int(x) <= n)
        capacity = float(row.get("ёмкость_Ач") or 0)
        remaining = float(row.get("остаток_Ач") or 0)
        charge, _ = self.charge.update(t, v, a, soc, cells, remaining, capacity,
                                       blocked=bool(mask) or not (mos & 1))
        data = dict(self.board, address=row["адрес"], capacity=capacity or None,
                    remaining=remaining if capacity else None, balance=balance,
                    cycles=int(row["циклы"]) if row.get("циклы") else None,
                    timestamp=stamp.isoformat(), production=row.get("дата_производства") or None,
                    protection=protection_text(mask), log_age=max(0, time.time()-ts) if live else 0)
        if row.get("прошивка"):
            data["firmware"] = row["прошивка"]
        info = (v, a, soc, mos, mask, n, temps)
        sample = (t, info, cells, max(cells)-min(cells), pack, drops, suspects,
                  float(row.get("частота_опроса_Гц") or 0), float(row.get("интервал_между_кадрами_мс") or 0),
                  bool(drops) or a <= -3)
        send("reading", (sample, data, charge))


def follow_log(monitor, source):
    folder = Path(os.environ["LOCALAPPDATA"]) / "JBD-Diagnostics" / "history"
    path = folder / source["csv"]
    reader = LogReader(source)
    try:
        if path.resolve().parent != folder.resolve():
            raise ValueError("Журнал вне рабочей папки")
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
