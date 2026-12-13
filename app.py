import asyncio
import os
import queue
import re
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import ttk, messagebox

from jbd import EXPECTED_CELLS, MODEL, monitor, protection_text


class App:
    def __init__(self, root):
        self.root = root
        self.thread = None
        self.cancel = threading.Event()
        self.messages = queue.SimpleQueue()
        self.history = deque(maxlen=2400)
        self.sample = None
        self.charge = None
        self.details = {}
        self.last_at = None
        self.path = None
        self.closing = False
        root.title(f"Диагностика JBD · {MODEL}")
        root.geometry("1210x820")
        root.minsize(970, 720)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", rowheight=22)
        style.configure("Summary.TLabel", font=("Segoe UI", 13, "bold"))
        panel = ttk.Frame(root, padding=14)
        panel.pack(fill="both", expand=True)
        bar = ttk.Frame(panel)
        bar.pack(fill="x")
        ttk.Label(bar, text="Адрес BLE (по желанию)").pack(side="left")
        self.address = ttk.Entry(bar, width=21)
        self.address.pack(side="left", padx=8)
        self.start_button = ttk.Button(bar, text="Подключить", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="Остановить", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        self.csv_button = ttk.Button(bar, text="Папка CSV", command=self.open_folder, state="disabled")
        self.csv_button.pack(side="right")
        self.status = ttk.Label(panel, text="Ожидание")
        self.status.pack(anchor="w", pady=(8, 2))
        self.summary = ttk.Label(panel, text="Ожидание данных BMS", style="Summary.TLabel")
        self.summary.pack(anchor="w")
        self.charging = ttk.Label(panel, font=("Segoe UI", 11, "bold"), foreground="#155c4a")
        self.charging.pack(anchor="w")
        self.detail = ttk.Label(panel)
        self.detail.pack(anchor="w", pady=(2, 8))
        body = ttk.Frame(panel)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", padx=(0, 12))
        table = ttk.Frame(left)
        table.pack(fill="x")
        self.cells = ttk.Treeview(table, columns=("group", "v", "drop", "mark"), show="headings", height=13)
        for key, label, width in (
            ("group", "Группа", 58), ("v", "В", 65), ("drop", "Просадка, мВ", 107), ("mark", "Оценка", 95)
        ):
            self.cells.heading(key, text=label)
            self.cells.column(key, width=width, anchor="center", stretch=False)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.cells.yview)
        self.cells.configure(yscrollcommand=scroll.set)
        self.cells.pack(side="left")
        scroll.pack(side="right", fill="y")
        self.cells.tag_configure("suspect", foreground="#9e311a", background="#ffe1d8")
        self.cells.tag_configure("low", foreground="#204d72", background="#e7f1fb")
        self.cells.bind("<<TreeviewSelect>>", lambda _: self.draw())
        self.load = ttk.Label(left, width=44, wraplength=325)
        self.load.pack(anchor="w", pady=8)
        ttk.Label(left, text="Нагрузка от 3 А разряда.\n"
                            "Оставьте несколько секунд покоя перед\n"
                            "стартом для расчёта просадок.").pack(anchor="w")
        self.chart = tk.Canvas(body, background="#101b2b", highlightthickness=0)
        self.chart.pack(side="left", fill="both", expand=True)
        ttk.Label(panel, text="События BMS и нагрузки").pack(anchor="w", pady=(8, 2))
        journal = ttk.Frame(panel)
        journal.pack(fill="x")
        self.log = tk.Listbox(journal, height=5, font=("Segoe UI", 10))
        self.log.pack(side="left", fill="x", expand=True)
        log_scroll = ttk.Scrollbar(journal, orient="vertical", command=self.log.yview)
        log_scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=log_scroll.set)
        root.after(150, self.refresh)
        root.after(200, self.start)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        address = self.address.get().strip().upper().replace("-", ":")
        if address and not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
            messagebox.showerror("Адрес BLE", "Введите адрес в формате AA:BB:CC:DD:EE:FF.")
            return
        self.history.clear()
        self.sample = None
        self.charge = None
        self.details = {}
        self.clear_sample("Ожидание данных BMS")
        self.log.delete(0, "end")
        self.cancel.clear()
        self.status.config(text="Запуск поиска…")
        self.address.config(state="disabled")
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.thread = threading.Thread(target=self.worker, args=(address,))
        self.thread.start()

    def worker(self, address):
        async def run():
            def send(kind, value):
                self.messages.put((kind, value))

            task = asyncio.create_task(monitor(send, address))
            try:
                while not task.done() and not self.cancel.is_set():
                    await asyncio.wait({task}, timeout=0.15)
                if self.cancel.is_set():
                    task.cancel()
                await task
            except asyncio.CancelledError:
                send("status", "Остановлено")
            except Exception as exc:
                send("status", f"Ошибка мониторинга: {exc}")
            finally:
                send("done", None)

        asyncio.run(run())

    def stop(self):
        self.cancel.set()
        self.stop_button.config(state="disabled")

    def close(self):
        self.closing = True
        self.stop()

    def open_folder(self):
        try:
            os.startfile(self.path.parent)
        except OSError as exc:
            messagebox.showerror("Папка CSV", str(exc))

    def clear_sample(self, text):
        self.summary.config(text=text)
        self.charging.config(text="")
        self.detail.config(text="")
        self.load.config(text="")
        rows = self.cells.get_children()
        if rows:
            self.cells.delete(*rows)

    def refresh(self):
        if self.closing and (self.thread is None or not self.thread.is_alive()):
            self.root.destroy()
            return
        for _ in range(2000):
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "reading":
                value, self.details, self.charge = value
                self.last_at = time.monotonic()
                self.sample = value
                self.history.append(value)
                while self.history and (self.history[0] is None or value[0] - self.history[0][0] > 60):
                    self.history.popleft()
            elif kind in ("status", "gap"):
                if kind == "status":
                    self.status.config(text=value)
                if kind == "gap" or not value.startswith("Подключено"):
                    if self.sample is not None:
                        self.history.append(None)
                        self.sample = None
                    self.clear_sample("Нет текущих данных BMS")
            elif kind == "file":
                self.path = value
                self.csv_button.config(state="normal")
            elif kind == "event":
                self.log.insert("end", value)
                if self.log.size() > 500:
                    self.log.delete(0)
                self.log.see("end")
            elif kind == "done":
                self.address.config(state="normal")
                self.start_button.config(state="normal")
                self.stop_button.config(state="disabled")
        if self.sample and time.monotonic() - self.last_at > 4:
            self.sample = None
            self.history.append(None)
            self.clear_sample("Нет свежих данных BMS")
        if self.sample:
            self.show_sample()
        self.draw()
        self.root.after(150, self.refresh)

    def show_sample(self):
        _, info, cells, spread, pack, drops, suspects, hz, delay, active = self.sample
        voltage, current, charge, mos, mask, count, temps = info
        temp = " / ".join("—" if value is None else f"{value:.1f}" for value in temps) + " °C" if temps else "—"
        self.summary.config(text=f"{voltage:.2f} В     {current:+.2f} А     {voltage * current:+.1f} Вт     {charge}%     "
                                 f"{temp}     Разброс {spread} мВ")
        stat = self.charge
        if stat:
            mode = {"charging": "Зарядка", "paused": "Пауза", "ended": "Прошлый заряд"}[stat["status"]]
            minutes = stat["eta"].get("100")
            eta = f" · до 100% ≈ {minutes // 60} ч {minutes % 60:02d} мин при текущем токе" if minutes else ""
            self.charging.config(text=f"{mode} №{stat['number']} · {stat['seconds'] // 60} мин · "
                                      f"+{stat['ah']:.3f} А·ч · {stat['wh']:.1f} Вт·ч · "
                                      f"пик {stat['peak_a']:.2f} А{eta}")
        else:
            self.charging.config(text="")
        state = "вкл." if mos & 2 else "выкл."
        mismatch = f" | BMS сообщает {count}S, ожидалось {EXPECTED_CELLS}S" if count != EXPECTED_CELLS else ""
        protection = protection_text(mask) or "активных защит нет"
        charge_mos = "вкл." if mos & 1 else "выкл."
        self.detail.config(text=f"{hz:.1f} зам./с · кадры +{delay:.0f} мс · Заряд {charge_mos} · Разряд {state} · "
                                f"{protection}{mismatch}", wraplength=max(900, self.root.winfo_width() - 40))
        if pack is not None:
            load = f"Под нагрузкой · просадка батареи {pack / 1000:+.2f} В"
        elif active:
            load = "Под нагрузкой · нет базы покоя"
        elif current >= 0.1:
            load = (f"Минимум №{cells.index(min(cells)) + 1} · максимум №{cells.index(max(cells)) + 1}"
                    if spread else "Напряжения групп одинаковы")
        else:
            load = "Ожидание нагрузки"
        self.load.config(text=load)
        lowest = min(cells)
        for index in range(1, max(EXPECTED_CELLS, count) + 1):
            key = str(index)
            if index <= count:
                mv = cells[index - 1]
                drop = f"{drops[index - 1]:+d}" if drops else "—"
                tag = "suspect" if index in suspects else "low" if spread and mv == lowest else ""
                label = {"suspect": "Проверить", "low": "Минимум", "": ""}[tag]
                if spread and not tag and mv == max(cells):
                    label = "Максимум"
                if self.details.get("balance", 0) & (1 << (index - 1)):
                    label = (label + " · Б" if label else "Баланс")
                values = (index, f"{mv / 1000:.3f}", drop, label)
            else:
                tag, values = "", (index, "—", "—", "")
            if self.cells.exists(key):
                self.cells.item(key, values=values, tags=(tag,) if tag else ())
            else:
                self.cells.insert("", "end", iid=key, values=values, tags=(tag,) if tag else ())
        for key in self.cells.get_children():
            if int(key) > max(EXPECTED_CELLS, count):
                self.cells.delete(key)

    def draw(self):
        canvas = self.chart
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 80 or height < 100:
            return
        data = list(self.history)
        valid = [row for row in data if row is not None]
        if not valid:
            canvas.create_text(width / 2, height / 2, text="Ожидание телеметрии",
                               fill="#b4c7db", font=("Segoe UI", 12))
            return
        last = valid[-1][0]
        x_min, x_max = 68, width - 17
        band = (height - 22) / 5
        selection = self.cells.selection()
        group = int(selection[0]) - 1 if selection else None
        group_label = f"Группа №{group + 1}, В" if group is not None else "Мин. / макс. по группам, В"
        colors = ("#75c7ff", "#f2b36d", "#77e0bf", "#f4a8d8", "#c2b3ff", "#6ad9b2")
        series = [
            ("Батарея, В", (lambda r: r[1][0],)),
            ("Ток, А", (lambda r: r[1][1],)),
            ("Температура, °C", tuple(lambda r, i=i: r[1][6][i] if i < len(r[1][6]) else None
                                      for i in range(max(len(r[1][6]) for r in valid)))),
            ("Разброс, мВ", (lambda r: r[3],)),
            (group_label, (lambda r: r[2][group] / 1000 if group < len(r[2]) else None,)
             if group is not None else (lambda r: min(r[2]) / 1000, lambda r: max(r[2]) / 1000)),
        ]
        for index, (label, extractors) in enumerate(series):
            top, bottom = index * band + 22, (index + 1) * band - 5
            canvas.create_text(x_min, top - 6, text=label, anchor="sw", fill="#d3deec")
            all_lines = [[None if row is None else (row[0], get(row)) for row in data]
                         for get in extractors]
            values = [point[1] for line in all_lines for point in line if point and point[1] is not None]
            low, high = (min(values), max(values)) if values else (0, 1)
            pad = max(0.004, (high - low) * 0.06)
            low, high = low - pad, high + pad
            for y, value in ((top, high), (bottom, low)):
                canvas.create_line(x_min, y, x_max, y, fill="#34465a")
                if values:
                    canvas.create_text(x_min - 6, y, text=f"{value:.3f}".rstrip("0").rstrip("."),
                                       anchor="e", fill="#a9bdd1")
            for num, line in enumerate(all_lines):
                points = []
                color = colors[(index + num) % len(colors)]
                for point in [*line, None]:
                    if point and point[1] is not None:
                        t, value = point
                        x = x_max - (last - t) / 60 * (x_max - x_min)
                        y = bottom - (value - low) / (high - low) * (bottom - top)
                        points.extend((x, y))
                    elif points:
                        if len(points) >= 4:
                            canvas.create_line(points, fill=color, width=2)
                        else:
                            x, y = points
                            canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")
                        points.clear()
        canvas.create_text(x_min, height - 9, text="−60 с", anchor="w", fill="#a9bdd1")
        canvas.create_text(x_max, height - 9, text="Последний замер", anchor="e", fill="#a9bdd1")


if __name__ == "__main__":
    window = tk.Tk()
    App(window)
    window.mainloop()
