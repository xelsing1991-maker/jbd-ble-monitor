"""Offline checks. No Bluetooth scan, device, server or history folder required."""
import asyncio
import csv
import io
import os
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import jbd
from charge import ChargeTracker, target_minutes
from jbd import LoadAnalysis, Link, READ, basic_info, battery_details, cell_voltages
from web import Monitoring, complete_length
from web import page_html
from diagnostics import Session, decode_extra, production_date, COUNTER_BITS
from recording import LogReader, running_monitor
import json


class Charging(unittest.TestCase):
    def setUp(self):
        self.tracker = ChargeTracker()

    def sample(self, t, a=2, v=50, **kw):
        return self.tracker.update(t, v, a, 60, [3850, 3840], 15, 25, **kw)[0]

    def test_constant_hour(self):
        for t in range(3601):
            c = self.sample(t)
        self.assertEqual((c["seconds"], c["ah"], c["wh"]), (3600, 2, 100))
        self.assertEqual(c["eta"], {"80": 150, "90": 225, "100": 300})

    def test_short_pulse(self):
        for i in range(10):
            self.assertIsNone(self.sample(i, 2 if i % 3 else 0))

    def test_irregular_period(self):
        self.sample(0, 1)
        self.sample(1, 3)
        c = self.sample(3, 5)
        self.assertAlmostEqual(c["ah"], 10 / 3600, places=6)
        self.assertAlmostEqual(c["wh"], 500 / 3600, places=4)
        self.assertIsNone(c["eta"]["90"])

    def test_pause_resume_and_end(self):
        for t in range(25):
            before = self.sample(t)
        for t in range(25, 28):
            paused = self.sample(t, -3)
            self.assertEqual(paused["status"], "paused")
            self.assertIsNone(paused["average"])
        c = self.sample(28)
        self.assertEqual(c["wh"], before["wh"])
        self.assertIsNone(c["eta"]["100"])
        for t in range(29, 61):
            c = self.sample(t, 0)
        self.assertEqual(c["status"], "ended")
        self.assertEqual(c["eta"], {})
        for t in range(61, 65):
            c = self.sample(t)
        self.assertEqual((c["number"], c["seconds"]), (2, 3))

    def test_reconnect(self):
        for t in range(31):
            c = self.sample(t)
        self.tracker.disconnect()
        later = self.sample(32)
        self.assertEqual(later["wh"], c["wh"])
        self.assertIsNone(later["average"])
        self.assertEqual(later["gaps"], 1)
        self.assertEqual(self.sample(45)["gaps"], 2)
        self.assertEqual(self.sample(46)["seconds"], 31)
        self.assertEqual(self.sample(200)["status"], "ended")
        for t in range(201, 204):
            c = self.sample(t)
        self.assertEqual((c["number"], c["seconds"]), (2, 3))

    def test_taper(self):
        for t in range(121):
            c = self.sample(t, a=3 if t < 60 else 1)
        self.assertEqual(c["average"], 1)
        self.assertEqual(c["eta"]["80"], 300)
        self.assertEqual(self.sample(121, blocked=True)["eta"], {})

    def test_no_guess(self):
        for args in [(80, 80, 20, 25, 2), (90, 50, 0, 0, 2),
                     (100, 40, 22, 25, 3), (100, 50, 12.5, 25, 0)]:
            self.assertIsNone(target_minutes(*args))


class Telemetry(unittest.TestCase):
    def test_jbd(self):
        data = bytearray(25)
        struct.pack_into(">HhHHH", data, 0, 5000, -315, 1500, 2500, 99)
        struct.pack_into(">HH", data, 12, 1, 1)
        data[19:23] = bytes([60, 3, 17, 1])
        struct.pack_into(">H", data, 23, 2981)
        self.assertEqual(basic_info(data), (50, -3.15, 60, 3, 0, 17, (25.0,)))
        self.assertEqual(battery_details(data)["balance"], 65537)
        self.assertEqual(battery_details(data)["capacity"], 25)
        data[19] = 255
        with self.assertRaises(ValueError):
            basic_info(data)
        with self.assertRaises(ValueError):
            cell_voltages(b"\x00\x00", 1)
        with self.assertRaises(ValueError):
            cell_voltages(b"\x0f\x00", 2)

    def test_fragment_and_invalid_checksum(self):
        self.assertEqual(set(READ), {3, 4, 5, 0xA0, 0xAA})
        for reg, cmd in READ.items():
            self.assertEqual(cmd, bytes((0xDD, 0xA5, reg, 0, 0xFF, 256-reg, 0x77)))
        link = Link(None, Mock(properties=["write"]))
        link.register = 4
        link.pending = Mock()
        link.pending.done.return_value = False
        frame = bytes.fromhex("dd 04 00 02 0f 00 ff ef 77")
        link.receive(None, b"noise" + frame[:-2] + b"\x00\x77" + frame[:4])
        link.pending.set_result.assert_not_called()
        link.receive(None, frame[4:])
        link.pending.set_result.assert_called_once_with(b"\x0f\x00")

    def test_charging_is_not_rest(self):
        load = LoadAnalysis()
        for i in range(4):
            load.update(i, 50, 0, [3800] * 13)
        load.update(4, 51, 0.6, [3900] * 13)
        self.assertIsNone(load.update(5, 49, -10, [3700] * 13)[0])

    def test_sag(self):
        load = LoadAnalysis()
        for i in range(4):
            load.update(i, 50, 0, [3800] * 13)
        pack, drops, suspects, _ = load.update(4, 49, -10, [3680] + [3740] * 12)
        self.assertEqual((pack, drops[0], suspects), (1000, 120, (1,)))

    def test_missing_and_stale(self):
        m = Monitoring()
        with patch("web.time.monotonic", return_value=10):
            for t in range(24):
                m.send("reading", ((t, (50, 2, 60, 3, 0, 2, ()), [3800, 3801], 1, None, ()), {}, None))
            self.assertEqual(len(m.snapshot(0)["trend"]), 3)
            self.assertEqual(len(m.snapshot(21)["points"]), 3)
        with patch("web.time.monotonic", return_value=15):
            self.assertIsNone(m.snapshot(0)["sample"])
        m.send("status", "Поиск")
        self.assertEqual(m.snapshot(24)["points"], [(25, None)])
        self.assertEqual(m.snapshot(24)["trend"], [(25, None)])

    def test_csv_snapshot(self):
        for raw, size in [(b"", 0), (b"a\r\nb", 3), (b"abc\n", 4), (b"abc\n" + b"x"*9000, 4)]:
            self.assertEqual(complete_length(io.BytesIO(raw)), size)

    def test_simulated_ble_to_csv(self):
        device = SimpleNamespace(name=jbd.MODEL, address="01:02:03:04:05:06")
        adv = SimpleNamespace(local_name=jbd.MODEL, rssi=-43, service_uuids=[jbd.SERVICE])
        m = Monitoring()

        async def discover(**options):
            return {device.address: (device, adv)}

        async def immediate(*args):
            pass

        async def unsupported(*args):
            return None, "нет ответа"

        class Client:
            is_connected = True

            async def __aenter__(self):
                self.services = self
                return self

            async def __aexit__(self, *args):
                pass

            def get_service(self, uuid):
                return self

            get_characteristic = get_service
            start_notify = immediate

        class FakeLink:
            receive = None

            async def read(self, register):
                if register == 4:
                    return struct.pack(">13H", *([3850] * 13))
                data = bytearray(23)
                struct.pack_into(">HhHHH", data, 0, 5005, 200, 1500, 2500, 120)
                data[19:23] = bytes([60, 3, 13, 0])
                return data

        def send(kind, value):
            m.send(kind, value)
            if kind == "reading" and m.sequence == 40:
                raise asyncio.CancelledError
            if kind == "status" and "Повторяю" in value:
                self.fail(value)

        clock = iter(i / 4 for i in range(500))
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder), \
                patch.multiple(jbd, BleakScanner=SimpleNamespace(discover=discover), probe=unsupported,
                               BleakClient=Mock(return_value=Client()), Link=Mock(return_value=FakeLink()),
                               time=SimpleNamespace(monotonic=clock.__next__)), \
                patch.object(jbd.asyncio, "sleep", immediate):
            # All simulated I/O completes inline, without opening Windows sockets.
            with self.assertRaises(asyncio.CancelledError):
                jbd.monitor(send, device.address, extended=True).send(None)
            with m.file.open(encoding="utf-8-sig") as src:
                rows = list(csv.reader(src, delimiter=";"))
            samples = [r for r in rows if r[2] == "замер"]
            self.assertEqual(len(samples), 40)
            self.assertTrue(all(len(r) == len(rows[0]) for r in samples))
            self.assertIn("остановлено", rows[-1][3])
            self.assertEqual(m.state["charge"]["eta"]["80"], 150)


class Extended(unittest.TestCase):
    def test_device_info(self):
        self.assertEqual(production_date((25 << 9) | (12 << 5) | 31), "2025-12-31")
        self.assertIsNone(production_date(0))
        self.assertIsNone(production_date((25 << 9) | (2 << 5) | 29))
        self.assertEqual(decode_extra(5, b"SP14S004\x00"), "SP14S004")
        self.assertEqual(decode_extra(0xA0, b"\x03JBD"), "JBD")
        with self.assertRaises(ValueError):
            decode_extra(0xAA, bytes(4))
        with self.assertRaises(ValueError):
            decode_extra(0xA0, b"\xff\xff")

    def test_counter_mapping(self):
        result = decode_extra(0xAA, struct.pack(">11H", *range(11)))
        self.assertEqual(len(result), 11)
        self.assertEqual((result["10"], result["8"], result["0"], result["3"]), (0, 1, 3, 10))
        self.assertEqual(sorted(COUNTER_BITS), list(range(11)))

    def test_ntc_index_and_scale(self):
        msg = bytearray(28)
        struct.pack_into(">HhHH", msg, 0, 5386, 374, 2488, 2500)
        msg[19:23] = bytes([100, 3, 13, 2])
        struct.pack_into(">HH", msg, 23, 0xFFFF, 3013)
        self.assertEqual(basic_info(msg)[6], (None, 28.2))
        self.assertEqual(battery_details(msg)["remaining"], 24.88)
        msg[-1] = 0xff
        self.assertEqual(basic_info(msg)[1], 3.74)
        msg[-1] = 0x88
        self.assertEqual(basic_info(msg)[1], 37.4)
        msg[-1] = 0
        msg[20] = 0x83
        self.assertEqual(basic_info(msg)[1], 37.4)

    def test_group_history(self):
        tracker = Session()
        def read(t, flags, mask=0):
            return tracker.update((t, (50, 2, 100, 3, mask, 2, (None, 29)),
                                   (3800+t, 3790), 10+t, None, (60, 10)), {"balance": flags})
        read(0, 0)
        read(1, 1, 16)
        read(2, 1, 16)
        stats = read(3, 0)
        self.assertEqual(stats["trips"][4], 1)
        self.assertEqual(stats["groups"][0]["max_drop"], 60)
        self.assertEqual(stats["groups"][0]["balanced"], 2)
        self.assertEqual(stats["groups"][0]["highest"], 4)
        self.assertEqual(stats["groups"][1]["lowest"], 4)
        self.assertEqual(stats["sensors"][0]["seen"], 0)
        self.assertEqual(stats["sensors"][1]["low"], 29)
        gap = read(70, 1)
        self.assertEqual(gap["gaps"], 1)
        self.assertEqual(gap["wh_in"], stats["wh_in"])
        self.assertEqual(gap["balance_time"], 2)

    def test_csv_compatibility(self):
        reader, m = LogReader(), Monitoring()
        reader.ingest("время;тип;адрес;батарея_В;ток_А;заряд_проц;маска_защит;маска_MOSFET;"
                      "групп;датчики_С;группа_1_мВ;группа_2_мВ;балансировка_групп", m.send)
        for i in range(5):
            reader.ingest(f"2026-12-13T14:10:0{i}.000+04:00;замер;JBD;8.2;3.5;100;0x0000;0x3;"
                          "2;|28.1;4102;4098;1", m.send)
        self.assertEqual(m.state["stats"]["groups"][0]["balanced"], 4)
        self.assertEqual(m.state["charge"]["status"], "charging")
        self.assertEqual(m.state["sample"][1][6], (None, 28.1))

    def test_only_local_history_files(self):
        with patch("recording.http.client.HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.headers.get_content_type.return_value = "application/json"
            for name, valid in (("JBD_20261213_140827_422168.csv", True),
                                ("../history.csv", False), ("..\\x.txt", False)):
                response.read.return_value = json.dumps(dict(model="JBD", running=True, events=[],
                                                            sequence=4, csv=name))
                self.assertEqual(bool(running_monitor(8765)), valid)

    def test_report_escaping(self):
        data = page_html({"events": ["</script><img src=x>"]})
        self.assertNotIn(b"<img src=x>", data)
        self.assertNotIn(b"/*DASHBOARD", data)
        self.assertIn(b"function renderBars", data)


if __name__ == "__main__":
    unittest.main()
