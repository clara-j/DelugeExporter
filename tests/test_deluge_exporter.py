import contextlib
import http.server
import io
import json
import os
import tempfile
import time
import sys
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deluge_exporter as de  # noqa: E402

_HEARTBEAT_DIR = tempfile.TemporaryDirectory()


def setUpModule():
    # Every test that runs the exporter would otherwise stamp the real /tmp heartbeat.
    de.HEARTBEAT_FILE = os.path.join(_HEARTBEAT_DIR.name, "heartbeat")


def tearDownModule():
    _HEARTBEAT_DIR.cleanup()

TS = 1791500000123  # 2026-10-08 UTC


def torrent(**overrides):
    """A torrent shaped like web.update_ui output."""
    t = {"name": "Some Linux ISO", "state": "Seeding", "progress": 100.0, "num_seeds": 0,
         "total_seeds": 12, "num_peers": 1, "total_peers": 40, "download_payload_rate": 0,
         "upload_payload_rate": 2048, "ratio": 1.5, "tracker_host": "example.org",
         "total_done": 734003200, "total_uploaded": 1101004800, "label": "linux",
         "seeding_time": 720000, "active_time": 730000, "distributed_copies": 3.25,
         "total_size": 734003200, "total_wanted": 734003200, "total_remaining": 0,
         "time_added": 1785735602, "completed_time": 1785740000, "time_since_upload": 120,
         "last_seen_complete": 1791490000, "eta": 0, "private": True,
         "tracker_status": "Announce OK", "message": "OK"}
    t.update(overrides)
    return t


STATS = {"upload_rate": 2100.5, "download_rate": 0.0, "upload_protocol_rate": 300.0,
         "download_protocol_rate": 120.0, "num_connections": 41, "dht_nodes": 260,
         "free_space": 5000000000000, "has_incoming_connections": 1, "max_download": -1.0,
         "max_upload": -1.0, "max_num_connections": 200, "external_ip": "203.0.113.7"}


SESSION = {"net.recv_bytes": 91921079362, "net.sent_bytes": 15428668130, "net.recv_failed_bytes": 2621440,
           "peer.num_peers_connected": 2, "peer.num_peers_half_open": 17,
           "peer.banned_for_hash_failure": 5, "peer.num_banned_peers": 25, "disk.queued_write_bytes": 0}

BLOCKLIST = {"state": "Idle", "up_to_date": False, "num_whited": 0, "num_blocked": 2938, "file_progress": 0.0,
             "file_url": "https://example.org/list.gz", "file_size": 8491012, "file_date": 1790083456.0,
             "file_type": "SafePeer (GZip)", "whitelisted": []}


def ui(torrents=None, stats=None):
    return {"torrents": {"aa11": torrent()} if torrents is None else torrents,
            "stats": dict(STATS) if stats is None else stats, "connected": True}


def result(torrents=None, stats=None, session=SESSION, blocklist=BLOCKLIST):
    return {"ui": ui(torrents, stats), "session": session, "blocklist": blocklist}


def peer(ip, **overrides):
    """A peer shaped like Deluge's Torrent.get_peers output."""
    p = {"client": "qBittorrent/5.1.4", "country": "NL", "down_speed": 0, "ip": ip,
         "progress": 0.998, "seed": 0, "up_speed": 670380}
    p.update(overrides)
    return p


# 1.1.0 output for result() at TS with YEAR_TAG: peer logging off must not change it.
GOLDEN_LINES = [
    "torrent,hex=aa11,label=linux,name=Some\\ Linux\\ ISO,tracker_host=example.org,year=2026 "
    "active_time=730000i,completed_time=1785740000i,distributed_copies=3.25,download_payload_rate=0i,eta=0i,"
    "last_seen_complete=1791490000i,message_ok=1i,num_peers=1i,num_seeds=0i,private=1i,progress=100.0,"
    "ratio=1.5,seeding_time=720000i,state=\"Seeding\",state_code=4i,time_added=1785735602i,"
    "time_since_upload=120i,total_done=734003200i,total_peers=40i,total_remaining=0i,total_seeds=12i,"
    "total_size=734003200i,total_uploaded=1101004800i,total_wanted=734003200i,tracker_ok=1i,"
    "upload_payload_rate=2048i 1791500000123",
    "stats,year=2026 dht_nodes=260i,disk_queued_write_bytes=0i,download_protocol_rate=120.0,"
    "download_rate=0.0,free_space=5000000000000i,has_incoming_connections=1i,max_download=-1.0,"
    "max_num_connections=200i,max_upload=-1.0,num_connections=41i,peers_banned=25i,"
    "peers_banned_for_hash_failure=5i,peers_connected=2i,peers_half_open=17i,recv_bytes=91921079362i,"
    "recv_failed_bytes=2621440i,sent_bytes=15428668130i,torrents_count=1i,upload_protocol_rate=300.0,"
    "upload_rate=2100.5 1791500000123",
    "blocklist,year=2026 file_date=1790083456i,num_blocked=2938i,num_whited=0i,up_to_date=0i 1791500000123",
]
GOLDEN_UPDATE_UI = (
    '{"id": 2, "method": "web.update_ui", "params": [["name", "state", "progress", "num_seeds", '
    '"total_seeds", "num_peers", "total_peers", "download_payload_rate", "upload_payload_rate", "ratio", '
    '"tracker_host", "total_done", "total_uploaded", "label", "seeding_time", "active_time", '
    '"distributed_copies", "total_size", "total_wanted", "total_remaining", "time_added", "completed_time", '
    '"time_since_upload", "last_seen_complete", "eta", "private", "tracker_status", "message"], {}]}')


def fields_of(line):
    _, fields, _ = line.rsplit(" ", 2)
    out = {}
    for part in fields.split(","):
        k, v = part.split("=", 1)
        out[k] = v
    return out


class LineProtocolTests(unittest.TestCase):
    def test_types(self):
        line = de.to_line("m", {}, {"i": 3, "f": 1.5, "b": True, "s": 'Se"ed\\ing', "n": None}, 7)
        self.assertEqual(line, r'm b=1i,f=1.5,i=3i,s="Se\"ed\\ing" 7')

    def test_empty_tags_left_out(self):
        line = de.to_line("torrent", {"label": "", "name": "A B,C=D", "x": None}, {"v": 1}, 1)
        self.assertEqual(line, r"torrent,name=A\ B\,C\=D v=1i 1")

    def test_float_fields_stay_float_when_deluge_sends_a_whole_number(self):
        self.assertEqual(fields_of(de.to_line("torrent", {}, {"progress": 100, "ratio": 0, "num_seeds": 3}, 1)),
                         {"num_seeds": "3i", "progress": "100.0", "ratio": "0.0"})
        self.assertEqual(fields_of(de.to_line("stats", {}, {"download_rate": 0, "dht_nodes": 5}, 1)),
                         {"dht_nodes": "5i", "download_rate": "0.0"})

    def test_no_fields_gives_no_line(self):
        self.assertIsNone(de.to_line("m", {"t": "x"}, {"v": None}, 1))

    def test_torrent_fields_forced_to_integer(self):
        self.assertEqual(fields_of(de.to_line("torrent", {}, {"eta": 3.0, "num_seeds": 2.7, "progress": 50}, 1)),
                         {"eta": "3i", "num_seeds": "2i", "progress": "50.0"})

    def test_stats_floats_from_deluge_kept(self):
        self.assertEqual(fields_of(de.to_line("stats", {}, {"something_new": 2.5}, 1)), {"something_new": "2.5"})


class PointTests(unittest.TestCase):
    def test_torrent_and_stats(self):
        points = de.build_points(result(), TS, False, de.StateCoder())
        (m, tags, fields), (sm, stags, sfields), _ = points
        self.assertEqual(m, "torrent")
        self.assertEqual(tags, {"hex": "aa11", "name": "Some Linux ISO", "label": "linux", "tracker_host": "example.org"})
        self.assertEqual(fields["state"], "Seeding")
        self.assertEqual(fields["state_code"], 4)
        self.assertNotIn("name", fields)
        for text in ("tracker_status", "message"):
            self.assertNotIn(text, fields)
        self.assertEqual((fields["tracker_ok"], fields["message_ok"]), (1, 1))
        self.assertEqual((fields["seeding_time"], fields["distributed_copies"], fields["private"]), (720000, 3.25, True))
        self.assertEqual((sm, stags), ("stats", {}))
        self.assertNotIn("external_ip", sfields)
        self.assertEqual(sfields["torrents_count"], 1)
        self.assertEqual(sfields["recv_bytes"], 91921079362)
        self.assertEqual(sfields["peers_banned_for_hash_failure"], 5)
        self.assertEqual(sfields["disk_queued_write_bytes"], 0)

    def test_blocklist_point(self):
        points = de.build_points(result(), TS, False, de.StateCoder())
        self.assertEqual(points[2], ("blocklist", {}, {"num_blocked": 2938, "num_whited": 0,
                                                        "up_to_date": False, "file_date": 1790083456}))
        self.assertEqual(de.to_line(*points[2], 1), "blocklist file_date=1790083456i,num_blocked=2938i,"
                                                    "num_whited=0i,up_to_date=0i 1")

    def test_optional_data_missing(self):
        points = de.build_points(result(session=None, blocklist=None), TS, False, de.StateCoder())
        self.assertEqual([p[0] for p in points], ["torrent", "stats"])
        self.assertNotIn("recv_bytes", points[1][2])

    def test_tracker_and_message_ok(self):
        for status, ok in (("Announce OK", 1), ("Announce Sent", 1), ("", 1), (None, 1),
                           ("Error: unregistered torrent", 0), ("Warning: tracker overloaded", 0)):
            self.assertEqual(de.tracker_ok(status), ok, status)
        for message, ok in (("OK", 1), ("", 1), (None, 1), ("Missing or invalid torrent data!", 0)):
            self.assertEqual(de.message_ok(message), ok, message)

    def test_year_tag(self):
        points = de.build_points(result(), TS, True, de.StateCoder())
        self.assertEqual(points[0][1]["year"], "2026")
        self.assertEqual(points[1][1], {"year": "2026"})
        self.assertEqual(points[2][1], {"year": "2026"})

    def test_year_is_utc(self):
        new_year_utc = 1798761600000  # 2027-01-01T00:00:00Z, still 2026 in the Americas
        self.assertEqual(de.build_points(result(), new_year_utc, True, de.StateCoder())[0][1]["year"], "2027")

    def test_missing_label_and_none_values(self):
        points = de.build_points(result({"bb22": torrent(label=None, ratio=None)}), TS, False, de.StateCoder())
        tags, fields = points[0][1], points[0][2]
        self.assertEqual(tags["label"], "")
        self.assertNotIn("ratio", fields)
        self.assertNotIn("label=", de.to_line(*points[0], TS))

    def test_no_torrents(self):
        points = de.build_points({"ui": {"torrents": None, "stats": STATS}}, TS, False, de.StateCoder())
        self.assertEqual([p[0] for p in points], ["stats"])
        self.assertEqual(points[0][2]["torrents_count"], 0)

    def test_state_codes_and_unknown_logged_once(self):
        coder = de.StateCoder()
        self.assertEqual([coder(s) for s in de.STATE_CODES], list(range(1, 9)))
        with self.assertLogs("deluge-exporter", level="WARNING") as logs:
            self.assertEqual(coder("Mystery"), -1)
            self.assertEqual(coder("Mystery"), -1)
        self.assertEqual(len(logs.output), 1)


class GoldenTests(unittest.TestCase):
    def test_line_protocol_identical_to_1_1_0(self):
        points = de.build_points(result(), TS, True, de.StateCoder())
        self.assertEqual([de.to_line(m, t, f, TS) for m, t, f in points], GOLDEN_LINES)


class FakeDeluge:
    def __init__(self, answer):
        self.answer = answer

    def fetch(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class FakeWriter:
    def __init__(self):
        self.lines = []

    def write(self, lines):
        self.lines.extend(lines)


def config(**env):
    base = {"DELUGE_URL": "http://deluge:8112", "INFLUXDB_URL": "http://influx:8086"}
    base.update(env)
    return de.Config(base)


class ExporterTests(unittest.TestCase):
    def test_once_success(self):
        writer = FakeWriter()
        code = de.Exporter(config(YEAR_TAG="true"), FakeDeluge(result()), writer).run(once=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(writer.lines), 3)
        self.assertTrue(writer.lines[0].startswith("torrent,hex=aa11,label=linux,name=Some\\ Linux\\ ISO,"
                                                   "tracker_host=example.org,year=2026 "))
        self.assertTrue(writer.lines[1].startswith("stats,year=2026 "))

    def test_once_failure_is_logged_not_raised(self):
        with self.assertLogs("deluge-exporter", level="WARNING") as logs:
            code = de.Exporter(config(), FakeDeluge(de.DelugeError("auth.login rejected the password")),
                               FakeWriter()).run(once=True)
        self.assertEqual(code, 1)
        self.assertIn("cycle failed: DelugeError", logs.output[0])


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        c = config()
        self.assertEqual(c.deluge_url, "http://deluge:8112/json")
        self.assertEqual(c.deluge_password, "deluge")
        self.assertEqual((c.influxdb_database, c.interval, c.year_tag), ("deluge", 30, False))

    def test_url_with_json_suffix_kept(self):
        self.assertEqual(config(DELUGE_URL="https://x/deluge/json/").deluge_url, "https://x/deluge/json")

    def test_invalid(self):
        for env in ({"DELUGE_URL": ""}, {"INFLUXDB_URL": ""}, {"YEAR_TAG": "maybe"}, {"INTERVAL": "0"}):
            with self.assertRaises(de.ConfigError):
                config(**env)

    def test_peers_log(self):
        c = config()
        self.assertEqual((c.peers_log_url, c.peers_log_app), ("", "deluge-exporter"))
        c = config(PEERS_LOG_URL=" http://vl:9428/ ", PEERS_LOG_APP="seedbox")
        self.assertEqual((c.peers_log_url, c.peers_log_app), ("http://vl:9428", "seedbox"))
        for bad in ("vl:9428", "ftp://vl"):
            with self.assertRaises(de.ConfigError):
                config(PEERS_LOG_URL=bad)
        self.assertEqual(de.main(["--once"], env={"DELUGE_URL": "http://d", "INFLUXDB_URL": "http://i",
                                                  "PEERS_LOG_URL": "vl:9428"}), 2)

    def test_main_exits_2_on_bad_config(self):
        self.assertEqual(de.main(["--once"], env={}), 2)

    def test_influxdb2(self):
        c = config(INFLUXDB_TOKEN="t0k", INFLUXDB_ORG="home")
        self.assertEqual((c.influxdb_org, c.influxdb_bucket), ("home", "deluge"))
        self.assertEqual(config(INFLUXDB_TOKEN="t", INFLUXDB_ORG="o", INFLUXDB_BUCKET="b").influxdb_bucket, "b")
        with self.assertRaises(de.ConfigError):
            config(INFLUXDB_TOKEN="t0k")


class HealthcheckTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(de.HEARTBEAT_FILE):
            os.remove(de.HEARTBEAT_FILE)

    def check(self, env=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = de.healthcheck(env or {})
        return code, out.getvalue()

    def stamp(self, seconds_ago):
        with open(de.HEARTBEAT_FILE, "w") as f:
            f.write(repr(time.time() - seconds_ago))

    def test_no_heartbeat_is_unhealthy(self):
        self.assertEqual(self.check()[0], 1)

    def test_fresh_and_stale(self):
        self.stamp(10)
        self.assertEqual(self.check(), (0, "healthy: last successful write 10s ago\n"))
        self.stamp(100)  # default INTERVAL 30: limit 90s
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertIn("limit 90s", text)
        self.assertEqual(self.check({"INTERVAL": "60"})[0], 0)  # limit 180s

    def test_bad_interval_or_file_is_unhealthy(self):
        self.stamp(1)
        self.assertEqual(self.check({"INTERVAL": "ten"})[0], 1)
        with open(de.HEARTBEAT_FILE, "w") as f:
            f.write("garbage")
        self.assertEqual(self.check()[0], 1)

    def test_main_healthcheck_needs_no_other_settings(self):
        self.stamp(1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(de.main(["--healthcheck"], env={}), 0)

    def test_success_writes_heartbeat_failure_does_not(self):
        de.Exporter(config(), FakeDeluge(result()), FakeWriter()).run(once=True)
        self.assertEqual(self.check()[0], 0)
        os.remove(de.HEARTBEAT_FILE)
        with self.assertLogs("deluge-exporter", level="WARNING"):
            de.Exporter(config(), FakeDeluge(de.DelugeError("down")), FakeWriter()).run(once=True)
        self.assertFalse(os.path.exists(de.HEARTBEAT_FILE))

    def test_unwritable_heartbeat_does_not_raise(self):
        saved = de.HEARTBEAT_FILE
        de.HEARTBEAT_FILE = os.path.join(_HEARTBEAT_DIR.name, "missing-dir", "heartbeat")
        try:
            de.write_heartbeat()
        finally:
            de.HEARTBEAT_FILE = saved


class StubHandler(http.server.BaseHTTPRequestHandler):
    """A Deluge Web UI: auth.login sets a session cookie that the other methods require."""
    password = "secret"
    calls = []
    bodies = []             # raw RPC request bodies, in order
    blocklist = True        # False: answer like Deluge without the plugin
    session_error = False   # True: core.get_session_status fails
    logs_status = 204       # status answered to /insert/jsonline

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path.startswith(("/write", "/api/v2/write")):
            StubHandler.calls.append(("write", self.path, body, self.headers.get("Authorization")))
            return self._send(204, "")
        if self.path.startswith("/insert/jsonline"):
            StubHandler.calls.append(("jsonline", self.path, body))
            return self._send(StubHandler.logs_status, "")
        StubHandler.bodies.append(body)
        rpc = json.loads(body)
        cookie = self.headers.get("Cookie", "")
        StubHandler.calls.append((rpc["method"], cookie))
        headers = {}
        if rpc["method"] == "auth.login":
            ok = rpc["params"] == [StubHandler.password]
            answer = {"id": rpc["id"], "result": ok, "error": None}
            if ok:
                headers["Set-Cookie"] = "_session_id=abc123; Path=/"
        elif "_session_id=abc123" not in cookie:
            answer = {"id": rpc["id"], "result": None, "error": {"message": "Not authenticated", "code": 1}}
        elif rpc["method"] == "web.update_ui":
            answer = {"id": rpc["id"], "result": ui(), "error": None}
            if "peers" in rpc["params"][0]:
                for params in answer["result"]["torrents"].values():
                    params["peers"] = [peer("203.0.113.5:51413")]
        elif rpc["method"] == "core.get_session_status":
            answer = ({"id": rpc["id"], "result": None, "error": {"message": "boom", "code": 2}}
                      if StubHandler.session_error else
                      {"id": rpc["id"], "result": {k: SESSION[k] for k in rpc["params"][0] if k in SESSION},
                       "error": None})
        elif rpc["method"] == "blocklist.get_status":
            answer = ({"id": rpc["id"], "result": BLOCKLIST, "error": None} if StubHandler.blocklist else
                      {"id": rpc["id"], "result": None, "error": {"message": "Unknown method", "code": 2}})
        else:
            answer = {"id": rpc["id"], "result": True, "error": None}
        self._send(200, json.dumps(answer), headers)

    def _send(self, code, body, headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body.encode())


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), StubHandler)
        cls.url = "http://127.0.0.1:{0}".format(cls.server.server_port)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        StubHandler.calls.clear()
        StubHandler.bodies.clear()
        StubHandler.blocklist = True
        StubHandler.session_error = False
        StubHandler.logs_status = 204

    def methods(self):
        return [c[0] for c in StubHandler.calls]

    def test_login_fetch_logout_with_session_cookie(self):
        data = de.DelugeClient(self.url + "/json", "secret").fetch()
        self.assertEqual(data["ui"]["torrents"]["aa11"]["state"], "Seeding")
        self.assertEqual(data["session"], SESSION)
        self.assertEqual(data["blocklist"]["num_blocked"], 2938)
        self.assertEqual(self.methods(), ["auth.login", "web.update_ui", "core.get_session_status",
                                          "blocklist.get_status", "auth.delete_session"])
        self.assertTrue(all("_session_id=abc123" in c[1] for c in StubHandler.calls[1:]))

    def test_peers_off_request_identical_to_1_1_0(self):
        data = de.DelugeClient(self.url + "/json", "secret").fetch()
        self.assertEqual(StubHandler.bodies[1], GOLDEN_UPDATE_UI)
        self.assertNotIn("peers", data)

    def test_peers_on_requested_and_taken_out_of_torrents(self):
        data = de.DelugeClient(self.url + "/json", "secret", peers=True).fetch()
        self.assertEqual(json.loads(StubHandler.bodies[1])["params"][0], de.TORRENT_PARAMS + ["peers"])
        self.assertNotIn("peers", data["ui"]["torrents"]["aa11"])
        self.assertEqual(data["peers"]["aa11"][0]["ip"], "203.0.113.5:51413")
        self.assertNotIn("peers", de.TORRENT_PARAMS)

    def test_blocklist_plugin_disabled_is_asked_once(self):
        StubHandler.blocklist = False
        client = de.DelugeClient(self.url + "/json", "secret")
        with self.assertLogs("deluge-exporter", level="INFO") as logs:
            self.assertIsNone(client.fetch()["blocklist"])
        self.assertIn("Blocklist plugin is not enabled", logs.output[0])
        client.fetch()
        self.assertEqual(self.methods().count("blocklist.get_status"), 1)

    def test_failing_session_status_does_not_fail_the_fetch_and_logs_once(self):
        StubHandler.session_error = True
        client = de.DelugeClient(self.url + "/json", "secret")
        with self.assertLogs("deluge-exporter", level="WARNING") as logs:
            first = client.fetch()
            client.fetch()
        self.assertIsNone(first["session"])
        self.assertEqual(first["ui"]["torrents"]["aa11"]["state"], "Seeding")
        self.assertEqual(len(logs.output), 1)
        StubHandler.session_error = False
        with self.assertLogs("deluge-exporter", level="INFO") as logs:
            self.assertEqual(client.fetch()["session"], SESSION)
        self.assertIn("working again", logs.output[0])

    def test_wrong_password(self):
        with self.assertRaises(de.DelugeError):
            de.DelugeClient(self.url + "/json", "wrong").fetch()
        self.assertEqual([c[0] for c in StubHandler.calls], ["auth.login"])

    def test_sessions_are_not_shared_between_fetches(self):
        client = de.DelugeClient(self.url + "/json", "secret")
        client.fetch()
        client.fetch()
        second_login = [c for c in StubHandler.calls if c[0] == "auth.login"][1]
        self.assertEqual(second_login, ("auth.login", ""))  # second login starts with no cookie

    def test_influx_write(self):
        de.InfluxWriter(self.url, "deluge", "u", "p").write(["m v=1i 1"])
        self.assertEqual(StubHandler.calls[0], ("write", "/write?db=deluge&precision=ms", "m v=1i 1", "Basic dTpw"))

    def test_influxdb2_write(self):
        de.InfluxWriter(self.url, "deluge", token="t0k", org="home", bucket="torrents").write(["m v=1i 1"])
        self.assertEqual(StubHandler.calls[0], ("write", "/api/v2/write?org=home&bucket=torrents&precision=ms",
                                                "m v=1i 1", "Token t0k"))


class PeerLogTests(unittest.TestCase):
    """PEERS_LOG_URL: records, the VictoriaLogs write and its failure handling."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), StubHandler)
        cls.url = "http://127.0.0.1:{0}".format(cls.server.server_port)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StubHandler.calls.clear()
        StubHandler.bodies.clear()
        StubHandler.blocklist = True
        StubHandler.session_error = False
        StubHandler.logs_status = 204
        if os.path.exists(de.HEARTBEAT_FILE):
            os.remove(de.HEARTBEAT_FILE)

    def jsonline_calls(self):
        return [c for c in StubHandler.calls if c[0] == "jsonline"]

    def two_by_three(self):
        torrents = {"aa11": torrent(), "bb22": torrent(name="Other ISO", label="")}
        peers = {
            "aa11": [peer("203.0.113.5:51413"), peer("203.0.113.6:6881", seed=1024, country="  "),
                     peer("2001:db8::1:6881")],
            "bb22": [peer("[2001:db8::2]:6882", client=""), peer("203.0.113.7:1", up_speed=0, down_speed=5),
                     peer("203.0.113.8:2")],
        }
        answer = result(torrents=torrents)
        answer["peers"] = peers
        return answer

    def test_six_records_with_fields_and_shared_time(self):
        records = de.PeerLogWriter(self.url, "deluge-exporter").records(
            self.two_by_three()["peers"], self.two_by_three()["ui"]["torrents"], TS)
        self.assertEqual(len(records), 6)
        self.assertEqual({r["_time"] for r in records}, {"2026-10-08T22:53:20.123Z"})
        first = records[0]
        self.assertEqual(first, {
            "_time": "2026-10-08T22:53:20.123Z", "app": "deluge-exporter",
            "peer_ip": "203.0.113.5", "peer_port": 51413, "client": "qBittorrent/5.1.4", "country": "NL",
            "up_speed": 670380, "down_speed": 0, "progress": 0.998, "seed": 0, "torrent_hash": "aa11",
            "torrent_name": "Some Linux ISO", "label": "linux",
            "_msg": "peer 203.0.113.5:51413 qBittorrent/5.1.4 up=670380 down=0"})
        self.assertEqual((records[1]["seed"], records[1]["country"]), (1, ""))
        self.assertEqual((records[2]["peer_ip"], records[2]["peer_port"]), ("2001:db8::1", 6881))
        self.assertEqual((records[3]["peer_ip"], records[3]["peer_port"]), ("2001:db8::2", 6882))
        self.assertEqual((records[3]["torrent_name"], records[3]["label"], records[3]["client"]),
                         ("Other ISO", "", ""))

    def run_once(self, answer, peer_writer, writer=None):
        writer = writer or FakeWriter()
        exporter = de.Exporter(config(PEERS_LOG_URL=self.url), FakeDeluge(answer), writer, peer_writer)
        return exporter.run(once=True), writer, exporter

    def test_write_is_one_request_with_app_as_only_stream_field(self):
        code, writer, exporter = self.run_once(self.two_by_three(), de.PeerLogWriter(self.url, "deluge-exporter"))
        self.assertEqual(code, 0)
        calls = self.jsonline_calls()
        self.assertEqual(len(calls), 1)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][1]).query)
        self.assertEqual(query, {"_stream_fields": ["app"], "_time_field": ["_time"], "_msg_field": ["_msg"]})
        lines = calls[0][2].splitlines()
        self.assertEqual(len(lines), 6)
        self.assertTrue(all(json.loads(line)["app"] == "deluge-exporter" for line in lines))
        self.assertEqual(exporter.peers, 6)
        self.assertEqual(len(writer.lines), 4)  # 2 torrents, stats, blocklist

    def test_no_peers_no_request(self):
        answer = result()
        answer["peers"] = {"aa11": []}
        self.assertEqual(self.run_once(answer, de.PeerLogWriter(self.url, "x"))[0], 0)
        self.assertEqual(self.jsonline_calls(), [])

    def test_peers_never_in_line_protocol(self):
        writer = FakeWriter()
        peer_writer = de.PeerLogWriter(self.url, "deluge-exporter")
        client = de.DelugeClient(self.url + "/json", "secret", peers=True)
        exporter = de.Exporter(config(PEERS_LOG_URL=self.url), client, writer, peer_writer)
        self.assertEqual(exporter.run(once=True), 0)
        self.assertIn('"peers"', StubHandler.bodies[1])
        self.assertEqual(len(self.jsonline_calls()), 1)
        self.assertTrue(writer.lines)
        for line in writer.lines:
            self.assertNotIn("peers=", line.replace("num_peers=", "").replace("total_peers=", ""))
            self.assertNotIn("203.0.113.5", line)

    def test_failing_write_does_not_fail_cycle_and_logs_once_then_recovers(self):
        refused = "http://127.0.0.1:{0}".format(_free_port())
        for target, status in ((self.url, 500), (refused, 204)):
            StubHandler.logs_status = status
            peer_writer = de.PeerLogWriter(target, "deluge-exporter")
            writer = FakeWriter()
            with self.assertLogs("deluge-exporter", level="INFO") as logs:
                for _ in range(3):
                    if os.path.exists(de.HEARTBEAT_FILE):
                        os.remove(de.HEARTBEAT_FILE)
                    code = self.run_once(self.two_by_three(), peer_writer, writer)[0]
                    self.assertEqual(code, 0)
                    self.assertTrue(os.path.exists(de.HEARTBEAT_FILE))
            self.assertEqual(len(writer.lines), 12)  # 3 cycles x 4 points: metrics all written
            warnings = [o for o in logs.output if o.startswith("WARNING")]
            self.assertEqual(len(warnings), 1, logs.output)
            self.assertIn("peer log write failed", warnings[0])
            self.assertNotIn("203.0.113", "\n".join(logs.output))
        StubHandler.logs_status = 204
        peer_writer.url = de.PeerLogWriter(self.url, "x").url
        with self.assertLogs("deluge-exporter", level="INFO") as logs:
            self.run_once(self.two_by_three(), peer_writer)
            self.run_once(self.two_by_three(), peer_writer)
        recovered = [o for o in logs.output if "peer log write working again" in o]
        self.assertEqual(len(recovered), 1)

    def test_metrics_write_failure_means_no_peer_write(self):
        class FailingWriter(FakeWriter):
            def write(self, lines):
                raise de.InfluxError("HTTP 500: down")
        with self.assertLogs("deluge-exporter", level="WARNING"):
            code = self.run_once(self.two_by_three(), de.PeerLogWriter(self.url, "x"), FailingWriter())[0]
        self.assertEqual(code, 1)
        self.assertEqual(self.jsonline_calls(), [])

    def test_malformed_peers_skipped_and_logged_once(self):
        peer_writer = de.PeerLogWriter(self.url, "deluge-exporter")
        with self.assertLogs("deluge-exporter", level="WARNING") as logs:
            for bad in ({"ip": "x"}, "203.0.113.5:1", None, ["not a dict"], [{"client": "no ip"}],
                        [peer("no-port")]):
                answer = self.two_by_three()
                answer["peers"]["aa11"] = bad
                self.assertEqual(self.run_once(answer, peer_writer)[0], 0)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("unexpected shape", logs.output[0])
        lines = self.jsonline_calls()[-1][2].splitlines()
        self.assertEqual(len(lines), 3)   # bb22's peers still written

    def test_summary_counts_peers(self):
        exporter = self.run_once(self.two_by_three(), de.PeerLogWriter(self.url, "x"))[2]
        self.assertEqual(exporter.peers, 6)


def _free_port():
    with contextlib.closing(__import__("socket").socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
