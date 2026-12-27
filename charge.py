"""Read-only charge measurements. Time values use the same monotonic clock as BLE."""

from collections import deque


START_A = 0.10
STOP_A = 0.05
CONFIRM_S = 3
END_S = 30
MAX_STEP_S = 3
MAX_BREAK_S = 120
MIN_AVERAGE_S = 20
WINDOW_S = 60


def window_average(window, t):
    """Time-weighted current in a contiguous period of charge or discharge."""
    if not window:
        return None
    start = max(t - WINDOW_S, window[0][0])
    if t - start < MIN_AVERAGE_S:
        return None
    return sum((b - max(a, start)) * amps for a, b, amps in window) / (t - start)


def target_minutes(target, soc, remaining, capacity, average):
    """Linear estimate only. A capacity counter inconsistent with SOC is not usable."""
    if not average or not 0 <= soc < target <= 100 or not 0 <= remaining <= capacity or capacity <= 0:
        return None
    if abs(100 * remaining / capacity - soc) > 3:
        return None
    missing = capacity * target / 100 - remaining
    if missing <= 0:
        return None
    return max(1, round(60 * missing / average))


class ChargeTracker:
    """One tracker per monitor run, scoped to the first validated BLE address."""

    def __init__(self):
        self.number = 0
        self.open = False
        self.confirmed = False
        self.last = None
        self.paused_at = None
        self.interrupted = False
        self.window = deque()
        self.result = None

    def _begin(self, soc, spread, count):
        self.open = True
        self.confirmed = False
        self.count = count
        self.last = self.paused_at = None
        self.window.clear()
        self.seconds = self.ah = self.wh = self.peak_a = self.peak_w = 0.0
        self.start_soc = soc
        self.start_spread = self.max_spread = spread
        self.gaps = 0

    def disconnect(self):
        """Keep totals for a short reconnect, never bridge the missing interval."""
        self.interrupted = True
        self.window.clear()

    def finish(self, reason):
        self.open = False
        self.last = None
        self.window.clear()
        if not self.confirmed:
            return ""
        self.confirmed = False
        self.result = dict(self.result, status="ended", eta={}, average=None)
        return (f"{reason}. Сеанс №{self.number}, по замерам {self.ah:.3f} А·ч, "
                f"{self.wh:.2f} Вт·ч за {int(self.seconds)} с, пик {self.peak_a:.2f} А, "
                f"макс. разброс {self.max_spread} мВ, пропусков {self.gaps}")

    def _integrate(self, t, current, power):
        prev_t, prev_a, prev_w = self.last
        dt = t - prev_t
        amps = (current + prev_a) / 2
        self.seconds += dt
        self.ah += amps * dt / 3600
        self.wh += (power + prev_w) * dt / 7200
        self.window.append((prev_t, t, amps))
        while self.window and self.window[0][1] <= t - WINDOW_S:
            self.window.popleft()

    def update(self, t, volts, current, soc, cells, remaining, capacity, *, blocked=False):
        events = []
        spread = max(cells) - min(cells)
        power = volts * current
        if self.open:
            dt = t - self.last[0]
            gap = self.interrupted or dt > MAX_STEP_S
            if dt < 0 or dt > MAX_BREAK_S or len(cells) != self.count or (gap and not self.confirmed):
                events.append(self.finish("Прервано наблюдение за зарядкой"))
            elif self.paused_at is not None and t - self.paused_at >= END_S:
                events.append(self.finish("Ток заряда прекратился"))
            elif gap:
                self.gaps += 1
                self.window.clear()
                self.last = None
                events.append(f"Пропуск {dt:.1f} с не учтён в энергии заряда")
        self.interrupted = False
        flowing = current >= (STOP_A if self.open and self.paused_at is None else START_A)
        if not self.open and flowing:
            self._begin(soc, spread, len(cells))
        if self.open:
            if flowing:
                if self.last is not None and self.paused_at is None:
                    self._integrate(t, current, power)
                self.paused_at = None
                self.peak_a = max(self.peak_a, current)
                self.peak_w = max(self.peak_w, power)
                self.max_spread = max(self.max_spread, spread)
                if not self.confirmed and self.seconds >= CONFIRM_S:
                    self.confirmed = True
                    self.number += 1
                    events.append(f"Обнаружен заряд №{self.number} · {current:.2f} А · {soc}%")
            elif not self.confirmed:
                self.finish("Короткий импульс")
            elif self.paused_at is None:
                self.window.clear()
                self.paused_at = t
            if self.open:
                self.last = (t, current, power)
        if self.confirmed:
            average = window_average(self.window, t)
            estimates = {} if blocked else {
                str(target): target_minutes(target, soc, remaining, capacity, average)
                for target in (80, 90, 100)
            }
            self.result = {
                "number": self.number, "status": "charging" if flowing else "paused",
                "start_soc": self.start_soc, "seconds": int(self.seconds),
                "ah": round(self.ah, 6), "wh": round(self.wh, 4),
                "peak_a": self.peak_a, "peak_w": round(self.peak_w, 2),
                "start_spread": self.start_spread, "max_spread": self.max_spread,
                "gaps": self.gaps, "average": round(average, 3) if average is not None else None,
                "eta": estimates,
            }
        return self.result, [event for event in events if event]
