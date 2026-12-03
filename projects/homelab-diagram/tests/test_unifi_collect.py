"""Tests for unifi_collect.py against a fake UniFi controller (local HTTPS, self-signed).

Run: python3 -m unittest discover -s tests -v
The sample data follows the UniFi Network API v11.1.61 OpenAPI schemas; all values are made up.
"""
import http.server
import json
import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import unifi_collect as uc  # noqa: E402

KEY = "test-key-123"
SITE = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
CK, SW, AP = "dev-ckey", "dev-switch", "dev-ap"
NET_LAN, NET_IOT, NET_GUEST = "net-lan", "net-iot", "net-guest"

NETWORKS = {
    NET_LAN: {"id": NET_LAN, "name": "Default", "management": "GATEWAY", "enabled": True, "default": True, "vlanId": 1,
              "ipv4Configuration": {"hostIpAddress": "192.168.1.1", "prefixLength": 24}},
    NET_IOT: {"id": NET_IOT, "name": "IoT", "management": "GATEWAY", "enabled": True, "default": False, "vlanId": 40,
              "ipv4Configuration": {"hostIpAddress": "10.0.40.1", "prefixLength": 24}},
    NET_GUEST: {"id": NET_GUEST, "name": "Guest", "management": "SWITCH", "enabled": False, "default": False, "vlanId": 30},
}
DEVICES = {
    CK: {"id": CK, "name": "Cloud Key", "model": "UCK G2 Plus", "macAddress": "aa:00:00:00:00:01",
         "ipAddress": "192.168.1.2", "state": "ONLINE", "firmwareVersion": "4.1.13", "features": {},
         "interfaces": {"ports": [{"idx": 1, "state": "UP", "connector": "RJ45", "maxSpeedMbps": 1000, "speedMbps": 1000}]},
         "uplink": {"deviceId": SW}},
    SW: {"id": SW, "name": "Core Switch", "model": "USW Pro 24 PoE", "macAddress": "aa:00:00:00:00:02",
         "ipAddress": "192.168.1.3", "state": "ONLINE", "firmwareVersion": "7.1.26",
         "features": {"switching": {"lags": []}},
         "interfaces": {"ports": [
             {"idx": 1, "state": "UP", "connector": "RJ45", "maxSpeedMbps": 1000, "speedMbps": 1000,
              "poe": {"enabled": True, "standard": "802.3at", "state": "UP", "type": 2}},
             {"idx": 2, "state": "UP", "connector": "RJ45", "maxSpeedMbps": 2500, "speedMbps": 2500},
             {"idx": 3, "state": "DOWN", "connector": "RJ45", "maxSpeedMbps": 1000, "speedMbps": 0},
             {"idx": 25, "state": "UP", "connector": "SFPPLUS", "maxSpeedMbps": 10000, "speedMbps": 10000},
             {"idx": 26, "state": "UP", "connector": "SFPPLUS", "maxSpeedMbps": 10000, "speedMbps": 10000}]}},
    AP: {"id": AP, "name": "Office AP", "model": "U7 Pro", "macAddress": "aa:00:00:00:00:03", "ipAddress": "192.168.1.4",
         "state": "ONLINE", "firmwareVersion": "8.0.3", "features": {"accessPoint": {}},
         "interfaces": {"radios": [{"frequencyGHz": 5, "wlanStandard": "802.11be", "channel": 36, "channelWidthMHz": 160},
                                   {"frequencyGHz": 2.4, "wlanStandard": "802.11ax", "channel": 6, "channelWidthMHz": 20}]},
         "uplink": {"deviceId": SW}},
}
WIFI = [
    {"id": "w1", "type": "STANDARD", "name": "Shop WiFi", "enabled": True, "network": {"type": "NATIVE"},
     "broadcastingFrequenciesGHz": [2.4, 5]},
    {"id": "w2", "type": "IOT_OPTIMIZED", "name": "Gadgets", "enabled": True,
     "network": {"type": "SPECIFIC", "networkId": NET_IOT}},
]
CLIENTS = [{"type": "WIRED", "id": f"c{i}", "name": f"host-{i:02d}", "ipAddress": f"192.168.1.{100 + i}",
            "macAddress": f"bb:00:00:00:00:{i:02x}", "uplinkDeviceId": SW, "connectedAt": "2026-12-01T10:00:00Z",
            "access": {"type": "DEFAULT"}} for i in range(230)]        # more than one page (limit 200)
CLIENTS.append({"type": "WIRELESS", "id": "cw", "name": "Phone", "ipAddress": "192.168.1.50",
                "macAddress": "bb:00:00:00:01:00", "uplinkDeviceId": AP, "connectedAt": "2026-12-01T10:00:00Z",
                "access": {"type": "DEFAULT"}})
LAGS = [{"id": "lag-1", "type": "LOCAL", "members": [{"deviceId": SW, "portIdxs": [25, 26]}]}]


def page(items, q):
    off, lim = int(q.get("offset", ["0"])[0]), int(q.get("limit", ["25"])[0])
    return {"offset": off, "limit": lim, "count": len(items[off:off + lim]), "totalCount": len(items),
            "data": items[off:off + lim]}


class FakeController(http.server.BaseHTTPRequestHandler):
    log = []          # (method, path, key header) for every request

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        import urllib.parse as up
        u = up.urlparse(self.path)
        q = up.parse_qs(u.query)
        FakeController.log.append(("GET", u.path, self.headers.get("X-API-KEY")))
        if self.headers.get("X-API-KEY") != KEY:
            return self._send(401, {"statusCode": 401, "statusName": "UNAUTHORIZED"})
        p = u.path.removeprefix("/proxy/network/integration")
        s = f"/v1/sites/{SITE}"
        routes = {
            "/v1/info": lambda: {"applicationVersion": "10.0.160"},
            "/v1/sites": lambda: page([{"id": SITE, "internalReference": "default", "name": "Default"}], q),
            f"{s}/devices": lambda: page([{k: d[k] for k in ("id", "name", "model", "macAddress", "ipAddress", "state")}
                                          for d in DEVICES.values()], q),
            f"{s}/networks": lambda: page([{k: n[k] for k in ("id", "name", "management", "enabled", "default", "vlanId")}
                                           for n in NETWORKS.values()], q),
            f"{s}/wifi/broadcasts": lambda: page(WIFI, q),
            f"{s}/clients": lambda: page(CLIENTS, q),
            f"{s}/switching/lags": lambda: page(LAGS, q),
        }
        if p in routes:
            return self._send(200, routes[p]())
        for prefix, table in ((f"{s}/devices/", DEVICES), (f"{s}/networks/", NETWORKS)):
            if p.startswith(prefix) and p[len(prefix):] in table:
                return self._send(200, table[p[len(prefix):]])
        self._send(404, {"statusCode": 404, "statusName": "NOT_FOUND"})   # e.g. /wans on this "version"

    def do_POST(self):          # the collector must never write
        FakeController.log.append(("POST", self.path, self.headers.get("X-API-KEY")))
        self._send(405, {})

    do_PUT = do_PATCH = do_DELETE = do_POST


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a test certificate")
class CollectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = pathlib.Path(tempfile.mkdtemp())
        crt, key = cls.tmp / "c.pem", cls.tmp / "k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=unifi.local",
                        "-keyout", str(key), "-out", str(crt)], check=True, capture_output=True)
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeController)
        cls.srv.handle_error = lambda *a: None      # the collector hanging up on a wrong pin is expected
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        cls.srv.socket = ctx.wrap_socket(cls.srv.socket, server_side=True)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.host = f"127.0.0.1:{cls.srv.server_address[1]}"
        cls.fp = uc._show(cls.host).rsplit(" ", 1)[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(cls.tmp)

    def setUp(self):
        FakeController.log.clear()

    def test_wrong_pin_sends_nothing(self):
        c = uc.Client(self.host, KEY, pin="00" * 32)
        with self.assertRaises(uc.CollectError):
            c.get("/v1/info")
        self.assertEqual(FakeController.log, [], "no request (and no key) may reach a console with the wrong cert")

    def test_self_signed_refused_without_pin(self):
        with self.assertRaises(uc.CollectError) as e:
            uc.Client(self.host, KEY).get("/v1/info")
        self.assertIn("--show-cert", str(e.exception))
        self.assertEqual(FakeController.log, [])

    def test_bad_key(self):
        with self.assertRaises(uc.CollectError) as e:
            uc.Client(self.host, "wrong", pin=self.fp).get("/v1/info")
        self.assertIn("401", str(e.exception))

    def test_end_to_end(self):
        out, raw = self.tmp / "snap.yaml", self.tmp / "raw"
        env_key = uc.os.environ.get("UNIFI_API_KEY")
        uc.os.environ["UNIFI_API_KEY"] = KEY
        try:
            rc = uc.main(["--host", self.host, "--pin", self.fp.lower(), "--out", str(out), "--raw", str(raw)])
        finally:
            if env_key is None:
                del uc.os.environ["UNIFI_API_KEY"]
            else:
                uc.os.environ["UNIFI_API_KEY"] = env_key
        self.assertEqual(rc, 0)
        self.assertEqual({m for m, _, _ in FakeController.log}, {"GET"}, "read-only: GET requests only")
        self.assertTrue(all(k == KEY for _, _, k in FakeController.log))
        self.assertTrue((raw / "devices.json").exists())

        snap = uc.yaml.safe_load(out.read_text())
        self.assertEqual(snap["source"]["controller"], "UniFi Network 10.0.160")
        self.assertEqual([v["key"] for v in snap["vlans"]], ["1", "30", "40"])
        self.assertEqual(snap["vlans"][0]["subnet"], "192.168.1.0/24")
        self.assertIsNone(snap["vlans"][1].get("subnet"))
        self.assertIn("disabled", snap["vlans"][1]["note"])

        devs = {d["name"]: d for d in snap["devices"]}
        self.assertEqual(snap["devices"][0]["type"], "switch")          # switches before APs and the rest
        sw = devs["Core Switch"]
        ports = {p["name"]: p for p in sw["ports"]}
        self.assertEqual(ports["port1"]["speed"], "1G")
        self.assertEqual(ports["port1"]["poe"], "802.3at")
        self.assertEqual(ports["port2"]["speed"], "2.5G")
        self.assertNotIn("speed", ports["port3"])                     # down port: no speed
        self.assertEqual(ports["sfpp25"]["speed"], "10G")
        self.assertEqual(ports["sfpp25"]["lag"], "lag-1")
        self.assertEqual(len(sw["connected"]), 230)                   # all pages were read
        self.assertEqual(devs["Office AP"]["type"], "access point")
        self.assertEqual(devs["Office AP"]["uplink"], "Core Switch")
        self.assertEqual(devs["Office AP"]["connected"], ["Phone"])
        self.assertIn("5 GHz · 802.11be · ch 36", devs["Office AP"]["radios"])
        self.assertEqual(devs["Cloud Key"]["os"], "UniFi 4.1.13")

        ssids = {s["name"]: s for s in snap["ssids"]}
        self.assertEqual(ssids["Shop WiFi"]["vlan"], "1")               # NATIVE → default network
        self.assertEqual(ssids["Gadgets"]["vlan"], "40")
        self.assertEqual(ssids["Gadgets"]["kind"], "IoT")
        self.assertEqual(len(snap["clients"]), 231)
        self.assertIsNone(snap["wans"])                                 # 404 → optional endpoint skipped


class SpeedTest(unittest.TestCase):
    def test_speed(self):
        self.assertEqual([uc.speed(x) for x in (10, 100, 1000, 2500, 5000, 10000, 0, None)],
                         ["10M", "100M", "1G", "2.5G", "5G", "10G", None, None])


if __name__ == "__main__":
    unittest.main()
