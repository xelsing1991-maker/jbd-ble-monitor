import argparse
import asyncio
import json
import re
import threading
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jbd import MODEL, monitor


class Monitoring:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "Остановлено", "running": False, "model": MODEL}
        self.samples = deque(maxlen=2400)
        self.events = deque(maxlen=120)
        self.sequence = 0
        self.file = None
        self.cancel = threading.Event()

    def send(self, kind, value):
        with self.lock:
            if kind == "sample":
                self.sequence += 1
                self.samples.append((self.sequence, value))
                self.state["sample"] = value
            elif kind == "event":
                self.events.append(value)
            elif kind == "file":
                self.file = value
                self.state["csv"] = value.name
            elif kind == "status":
                self.state["status"] = value
                if not value.startswith("Подключено"):
                    if self.state.pop("sample", None) is not None:
                        self.sequence += 1
                        self.samples.append((self.sequence, None))
                    self.state.pop("details", None)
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
            self.file = None
            self.samples.clear()
            self.sequence += 1
            self.samples.append((self.sequence, None))
            self.events.clear()
        threading.Thread(target=self.run, args=(address,), daemon=True).start()
        return True

    def stop(self):
        with self.lock:
            if self.state["running"]:
                self.state["stopping"] = True
                self.cancel.set()

    def run(self, address):
        async def watch():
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
            return {
                **self.state,
                "events": list(self.events),
                "points": [point for point in self.samples if point[0] > after],
                "sequence": self.sequence,
            }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, data, kind, code=200, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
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
            self.respond(self.server.page, "text/html; charset=utf-8")
        elif match := re.fullmatch(r"/api/state(?:\?after=(\d{1,18}))?", self.path):
            self.json_response(self.server.monitoring.snapshot(int(match[1] or 0)))
        elif self.path == "/history.csv":
            with self.server.monitoring.lock:
                file = self.server.monitoring.file
            try:
                if file is None:
                    raise FileNotFoundError
                data = file.read_bytes()
                complete_rows = data[:data.rfind(b"\n") + 1]
                self.respond(complete_rows, "text/csv; charset=utf-8", filename=file.name)
            except FileNotFoundError:
                self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self):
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
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.page = Path(__file__).with_name("monitor.html").read_bytes()
        server.monitoring = Monitoring()
        server.monitoring.start("")
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        server.serve_forever()
