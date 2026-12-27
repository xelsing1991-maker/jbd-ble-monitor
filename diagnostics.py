"""JBD read-only extensions and statistics. No BLE dependencies."""
from collections import deque
from datetime import date
import os
from pathlib import Path
import statistics
import struct

from charge import MAX_STEP_S, START_A, WINDOW_S, window_average

MODEL = "SP14S004P14S30A"
PROTECTIONS = (
    "перенапряжение группы", "низкое напряжение группы",
    "перенапряжение батареи", "низкое напряжение батареи",
    "перегрев при заряде", "переохлаждение при заряде",
    "перегрев при разряде", "переохлаждение при разряде",
    "сверхток заряда", "сверхток разряда", "короткое замыкание",
    "ошибка измерительного чипа", "блокировка MOSFET", "бит защиты 13",
    "бит защиты 14", "бит защиты 15",
)


def protection_text(mask):
    return ", ".join(name for bit, name in enumerate(PROTECTIONS) if mask & (1 << bit))


def history_dir():
    return Path(os.environ.get("LOCALAPPDATA", Path.cwd())) / "JBD-Diagnostics" / "history"


# Historical counts in register 0xAA are NOT in the order of the active mask.
COUNTER_BITS = (10, 8, 9, 0, 1, 4, 5, 6, 7, 2, 3)
EXTRA = {0x05: "hardware", 0xAA: "counters", 0xA0: "manufacturer"}


def production_date(word):
    try:
        return date(2000 + (word >> 9), (word >> 5) & 15, word & 31).isoformat()
    except ValueError:
        return None


def decode_extra(register, payload):
    if register not in EXTRA:
        raise ValueError("Неизвестный регистр")
    if register == 0xAA:
        if len(payload) < 22 or len(payload) % 2:
            raise ValueError("Неизвестный формат счётчиков")
        values = struct.unpack_from(">11H", payload)
        if all(v == 65535 for v in values):
            raise ValueError("Счётчики недоступны")
        return {str(k): (v if v != 65535 else None) for k, v in zip(COUNTER_BITS, values)}
    if payload and payload[0] == len(payload) - 1 and (register == 0xA0 or payload[0] < 32):
        payload = payload[1:]
    payload = payload.rstrip(b"\x00\xff ")
    if not 1 <= len(payload) <= 64:
        raise ValueError("Нет строки")
    value = payload.decode("gb18030").strip()
    if not value or not value.isprintable():
        raise ValueError("Нет строки")
    return value


def new_channel(value):
    return {"start": value, "low": value, "high": value, "seen": 0}


def observe(channel, value):
    if value is None:
        return
    if not channel["seen"]:
        channel.update(start=value, low=value, high=value)
    channel["low"] = min(channel["low"], value)
    channel["high"] = max(channel["high"], value)
    channel["seen"] += 1


class LoadHistory:
    """Keep simultaneous measurements at key moments, even after the graph rolls over."""
    def __init__(self):
        self.recent = deque(maxlen=50)
        self.count = 0
        self.active = None

    def finish(self, reason, sequence):
        if self.active:
            self.active.update(end=reason, changed=sequence)
            self.active = None

    def update(self, sample, details, sequence):
        t, (v, a, _, mos, mask, n, _), cells, spread, pack, drops, *_ = sample
        run = self.active
        if run and (not 0 < t - run["last"] <= MAX_STEP_S or n != len(run["peak"]["cells"])):
            self.finish("gap", sequence)
            run = None
        if len(sample) < 10 or not sample[9]:
            self.finish("idle", sequence)
            return
        if not run:
            self.count += 1
            run = self.active = dict(number=self.count, start=t, time=details.get("timestamp"),
                                     samples=0, end=None, spread=0, mask=0, mos_off=False,
                                     marks={}, peak=None, minimum=None, deviation=None)
            self.recent.append(run)
        flags = sample[6]
        run.update(last=t, changed=sequence, samples=run["samples"] + 1,
                   spread=max(spread, run["spread"]), mask=run["mask"] | mask,
                   mos_off=run["mos_off"] or not (mos & 2))
        point = dict(time=details.get("timestamp"), v=v, a=a, cells=cells, pack=pack,
                     drops=drops, flags=flags, mask=mask, mos=mos)
        if not run["peak"] or a < run["peak"]["a"]:
            run["peak"] = point
        if not run["minimum"] or v < run["minimum"]["v"]:
            run["minimum"] = point
        if drops:
            mid = statistics.median(drops)
            point["excess"] = max(drops) - mid
            prev = run["deviation"]
            if not prev or point["excess"] > prev["excess"]:
                run["deviation"] = point
            if flags:
                # Replace, never mutate maps or points already handed to the HTTP thread.
                marks = run["marks"].copy()
                for i in flags:
                    old = marks.get(i)
                    excess = drops[i - 1] - mid
                    if not old or excess > old["excess"]:
                        marks[i] = dict(excess=excess, point=point)
                run["marks"] = marks


class Session:
    """Full-rate statistics. Samples on opposite sides of a gap are never integrated."""
    def __init__(self):
        self.previous = None
        self.groups = []
        self.sensors = []
        self.samples = 0
        self.seconds = self.ah_in = self.ah_out = self.wh_in = self.wh_out = 0.
        self.interruptions = 0
        self.protections = [0] * 16
        self.board_first = {}
        self.board_last = {}
        self.board_decreased = set()
        self.discharge = deque()
        self.extrema = {key: new_channel(None) for key in ("v", "a", "w", "spread", "soc")}
        self.balance_time = 0.

    def gap(self):
        if self.previous is not None:
            self.interruptions += 1
        self.previous = None
        self.discharge.clear()

    def update(self, sample, details, *, capture=True):
        t, (v, a, soc, mos, mask, _, temps), cells, spread, _, drops, *_ = sample
        balance = details.get("balance", 0)
        if len(cells) != len(self.groups):
            if self.groups:
                self.__init__()
            self.groups = [dict(new_channel(mv), total=0, balanced=0., switches=0, lowest=0, highest=0,
                                max_drop=None, worst_delta=0) for mv in cells]
        for key, value in (details.get("counters") or {}).items():
            if value is not None:
                self.board_first.setdefault(key, value)
                if value < self.board_last.get(key, value):
                    self.board_decreased.add(key)
                self.board_last[key] = value
        if len(self.sensors) != len(temps):
            self.sensors = [new_channel(x) for x in temps]
        for ntc, value in zip(self.sensors, temps):
            observe(ntc, value)
        for key, value in zip(("v", "a", "w", "spread", "soc"), (v, a, v*a, spread, soc)):
            observe(self.extrema[key], value)
        if self.previous and not 0 < t - self.previous[0] <= MAX_STEP_S:
            self.gap()
        last_balance = 0
        dt = 0
        if self.previous:
            ts, last_v, last_a, last_balance, last_mask, last_mos = self.previous
            dt = t - ts
            self.seconds += dt
            if max(last_a, a) <= -START_A and not (last_mask | mask) and (last_mos & mos & 2):
                self.discharge.append((ts, t, -(last_a + a) / 2))
                while self.discharge and self.discharge[0][1] <= t - WINDOW_S:
                    self.discharge.popleft()
            else:
                self.discharge.clear()
            if last_balance:
                self.balance_time += dt
            if last_a * a >= 0:
                delta = (last_a + a) * dt / 7200
                energy = (last_a * last_v + a * v) * dt / 7200
                self.ah_in += max(delta, 0.)
                self.ah_out += max(-delta, 0.)
                self.wh_in += max(energy, 0.)
                self.wh_out += max(-energy, 0.)
            for bit in range(16):
                if mask & ~last_mask & (1 << bit):
                    self.protections[bit] += 1
        self.previous = (t, v, a, balance, mask, mos)
        self.samples += 1
        median = statistics.median(cells)
        low, high = min(cells), max(cells)
        for i, (group, mv) in enumerate(zip(self.groups, cells)):
            observe(group, mv)
            group["total"] += mv
            group["lowest"] += int(mv == low and low != high)
            group["highest"] += int(mv == high and low != high)
            if last_balance & (1 << i):
                group["balanced"] += dt
            if dt and balance & ~last_balance & (1 << i):
                group["switches"] += 1
            if drops:
                group["max_drop"] = max(group["max_drop"] or 0, drops[i])
            if abs(mv - median) > abs(group["worst_delta"]):
                group["worst_delta"] = mv - median
        if capture:
            return self.snapshot()

    def snapshot(self):
        # Never pass live mutable lists to the HTTP thread.
        return {
            "samples": self.samples, "seconds": round(self.seconds, 1),
            "gaps": self.interruptions, "balance_time": round(self.balance_time, 2),
            "wh_in": round(self.wh_in, 4), "wh_out": round(self.wh_out, 4),
            "ah_in": round(self.ah_in, 5), "ah_out": round(self.ah_out, 5),
            "trips": self.protections.copy(),
            "board_first": self.board_first.copy(), "board_decreased": sorted(self.board_decreased),
            "discharge_a": window_average(self.discharge, self.previous[0]) if self.previous else None,
            "discharge_window": min(WINDOW_S, int(self.discharge[-1][1] - self.discharge[0][0])) if self.discharge else 0,
            "channels": {key: d.copy() for key, d in self.extrema.items()},
            "groups": [dict(g, balanced=round(g["balanced"], 2)) for g in self.groups],
            "sensors": [s.copy() for s in self.sensors],
        }
