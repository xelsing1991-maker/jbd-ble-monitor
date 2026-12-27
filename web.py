import argparse
import asyncio
import csv
import json
import re
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from diagnostics import MODEL, PROTECTIONS, LoadHistory, Session
from recording import LogReader, follow_log, history_file, recordings, running_monitor


def page_html(snapshot=None):
    root = Path(__file__).parent
    page = (root / "monitor.html").read_text(encoding="utf-8")
    page = page.replace("/*DASHBOARD_CSS*/", (root / "dashboard.css").read_text(encoding="utf-8"))
    page = page.replace("/*DASHBOARD_JS*/", (root / "dashboard.js").read_text(encoding="utf-8"))
    if snapshot is not None:
        payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        page = page.replace('type="application/json">null', 'type="application/json">' + payload)
    return page.encode("utf-8")


def complete_length(stream):
    """Freeze a download at the last complete CSV line, even if logging continues."""
    end = stream.seek(0, 2)
    while end:
        start = max(0, end - 8192)
        stream.seek(start)
        pos = stream.read(end - start).rfind(b"\n")
        if pos >= 0:
            return start + pos + 1
        end = start
    return 0


class Monitoring:
    def __init__(self, *, archive=False):
        self.lock = threading.Lock()
        self.archive = archive
        self.state = {"status": "Остановлено", "running": False, "model": MODEL,
                      "protocol": 2, "protections": PROTECTIONS}
        self.session = Session()
        self.loads = LoadHistory()
        self.samples = deque(maxlen=2400)
        self.trend = deque(maxlen=4321)
        self.last_at = None
        self.events = deque(maxlen=300)
        self.sequence = 0
        self.file = None
        self.cancel = threading.Event()

    def send(self, kind, value):
        with self.lock:
            if kind == "reading":
                sample, details, charge = value
                self.sequence += 1
                self.last_at = time.monotonic() - details.get("log_age", 0)
                self.samples.append((self.sequence, sample))
                if not self.trend or self.trend[-1][1] is None or sample[0] - self.trend[-1][1][0] >= 10:
                    self.trend.append((self.sequence, sample))
                self.state.update(sample=sample, details=details, charge=charge)
                self.loads.update(sample, details, self.sequence)
                self.state["stats"] = self.session.update(sample, details, capture=not self.archive)
            elif kind == "event":
                self.events.append(value)
            elif kind == "file":
                self.file = value
                self.state["csv"] = value.name
            elif kind in ("status", "gap"):
                if kind == "status":
                    self.state["status"] = value
                if kind == "gap" or not value.startswith("Подключено"):
                    if self.last_at is not None:
                        self.session.gap()
                        self.sequence += 1
                        self.loads.finish("stop" if self.cancel.is_set() else "gap", self.sequence)
                        self.samples.append((self.sequence, None))
                        self.trend.append((self.sequence, None))
                    if not self.archive:
                        self.state.pop("sample", None)
                        self.state.pop("details", None)
                    self.last_at = None
            else:
                self.state[kind] = value

    def start(self, address):
        with self.lock:
            if self.state["running"]:
                return False
            self.cancel.clear()
            self.state.update(running=True, stopping=False, status="Запуск поиска…")
            self.state.pop("csv", None)
            self.state.pop("device", None)
            self.state.pop("charge", None)
            self.state.pop("sample", None)
            self.state.pop("details", None)
            self.session = Session()
            self.loads = LoadHistory()
            self.state.pop("stats", None)
            self.last_at = None
            self.file = None
            self.samples.clear()
            self.trend.clear()
            self.sequence += 1
            self.samples.append((self.sequence, None))
            self.events.clear()
        self.thread = threading.Thread(target=self.run, args=(address,), daemon=True)
        self.thread.start()
        return True

    def stop(self):
        with self.lock:
            if self.state["running"]:
                self.state["stopping"] = True
                self.cancel.set()

    def run(self, address):
        async def watch():
            from jbd import monitor

            task = asyncio.create_task(monitor(self.send, address, extended=True))
            while not task.done() and not self.cancel.is_set():
                await asyncio.wait({task}, timeout=0.15)
            if self.cancel.is_set() and not task.done():
                task.cancel()
            await task

        try:
            asyncio.run(watch())
        except asyncio.CancelledError:
            self.send("status", "Остановлено")
            self.send("device", None)
        except Exception as exc:
            self.send("status", f"Ошибка мониторинга: {exc}")
        finally:
            with self.lock:
                self.state.update(running=False, stopping=False)

    def snapshot(self, after):
        with self.lock:
            elapsed = None if self.last_at is None else time.monotonic() - self.last_at
            data = {
                **self.state,
                "load_count": self.loads.count,
                "loads": [run.copy() for run in self.loads.recent if run["changed"] > after],
                "events": list(self.events),
                "points": [point for point in self.samples if point[0] > after],
                "trend": [point for point in self.trend if point[0] > after]
                         if self.trend and self.trend[-1][0] > after else [],
                "sequence": self.sequence,
                "age": round(elapsed, 1) if elapsed is not None else None,
            }
            if self.archive:
                data.update(stats=self.session.snapshot(), age=None)
            elif elapsed is not None and elapsed > 4:
                data.update(sample=None, details=None, status="Нет свежих данных BMS. Ожидание ответа…")
            return data


def archive_snapshot(name):
    """Rebuild the session from complete CSV rows without touching the live monitor."""
    path = history_file(name)
    m = Monitoring(archive=True)
    m.send("file", path)
    reader = LogReader()
    with path.open("rb") as stream:
        end = complete_length(stream)
        stream.seek(0)

        def lines():
            while stream.tell() < end:
                line = stream.readline(end - stream.tell())
                if not line:
                    break
                yield line.decode("utf-8-sig")

        rows = csv.reader(lines(), delimiter=";", strict=True)
        try:
            for row in rows:
                reader.consume(row, m.send)
        except (ValueError, KeyError, OverflowError, csv.Error) as exc:
            raise ValueError(f"Не удалось прочитать строку {rows.line_num}. Проверьте формат CSV.") from exc
    if not m.session.samples:
        raise ValueError("В записи пока нет завершённых замеров.")
    m.loads.finish("eof", m.sequence)
    return m.snapshot(0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def headers_for(self, size, kind, code=200, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()

    def respond(self, data, kind, code=200):
        self.headers_for(len(data), kind, code)
        self.wfile.write(data)

    def json_response(self, value, code=200):
        self.respond(json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

    def local_host(self):
        return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}",
                                            f"localhost:{self.server.server_port}"}

    def do_GET(self):
        if not self.local_host():
            self.send_error(403)
            return
        if self.path == "/":
            library = {"library": True} if self.server.monitoring.archive else None
            self.respond(page_html(library), "text/html; charset=utf-8")
        elif self.path == "/api/history":
            try:
                self.json_response(recordings())
            except OSError:
                self.json_response({"error": "Папка истории недоступна."}, 500)
        elif self.path.startswith("/archive/"):
            try:
                data = archive_snapshot(self.path.removeprefix("/archive/"))
            except OSError:
                data = {"library": True, "error": "Файл отсутствует или недоступен для чтения."}
            except ValueError as exc:
                data = {"library": True, "error": str(exc)}
            self.respond(page_html(data), "text/html; charset=utf-8")
        elif match := re.fullmatch(r"/api/state(?:\?after=(\d{1,18}))?", self.path):
            self.json_response(self.server.monitoring.snapshot(int(match[1] or 0)))
        elif self.path == "/history.csv":
            with self.server.monitoring.lock:
                file = self.server.monitoring.file
            try:
                if file is None:
                    raise FileNotFoundError
                with file.open("rb") as stream:
                    left = complete_length(stream)
                    stream.seek(0)
                    self.headers_for(left, "text/csv; charset=utf-8", filename=file.name)
                    while left:
                        chunk = stream.read(min(left, 65536))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except FileNotFoundError:
                self.send_error(404)
            except ConnectionError:
                pass
        else:
            self.send_error(404)

    def do_POST(self):
        if self.server.monitoring.archive:
            self.json_response({"error": "Открыт архив без подключения к BMS."}, 403)
            return
        if self.server.monitoring.state.get("mirror"):
            self.json_response({"error": "Управление доступно в основном окне JBD."}, 409)
            return
        if (not self.local_host() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}"
                or self.headers.get_content_type() != "application/json"):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 200:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            address = body.get("address", "").strip().upper().replace("-", ":")
            if address and not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
                raise ValueError
        except (ValueError, AttributeError):
            self.json_response({"error": "Введите BLE-адрес в формате AA:BB:CC:DD:EE:FF."}, 400)
            return
        if self.path == "/api/start":
            if not self.server.monitoring.start(address):
                self.json_response({"error": "Сначала остановите текущий мониторинг."}, 409)
                return
        elif self.path == "/api/stop":
            self.server.monitoring.stop()
        else:
            self.send_error(404)
            return
        self.json_response({"ok": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--archive", action="store_true", help="Открыть архив без Bluetooth")
    args = parser.parse_args()
    if args.port is None:
        args.port = 0 if args.archive else 8765
    # Check before binding: Windows can allow two SO_REUSEADDR listeners on a port.
    source = running_monitor(args.port) if args.port and not args.archive else None
    if source:
        if source.get("protocol") == 2 or not source["running"]:
            if args.open:
                webbrowser.open(f"http://127.0.0.1:{args.port}/")
            raise SystemExit(0)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    else:
        httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    with httpd as server:
        m = server.monitoring = Monitoring(archive=args.archive)
        if source:
            m.state.update(mirror=True, running=True, status="Чтение журнала активной BMS…",
                           device=source.get("device"))
            m.thread = threading.Thread(target=follow_log, args=(m, source), daemon=True)
            m.thread.start()
        elif not args.archive:
            m.start("")
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if not args.archive:
                m.stop()
                m.thread.join(timeout=5)
