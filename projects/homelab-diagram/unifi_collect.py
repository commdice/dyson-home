#!/usr/bin/env python3
"""Collect the facts for the diagram from a UniFi Network controller (read-only).

Talks to the official UniFi Network API on the console itself (Cloud Key, UDM, UDR, …)
with an API key and writes unifi-snapshot.yaml: VLANs, UniFi devices with their switch
ports (state, speed, PoE), SSIDs and the network each one is on, LAGs and connected
clients. The snapshot uses the vocabulary of inventory.yaml so it can be copied over,
but it does not change inventory.yaml itself.

Only GET requests are sent; nothing on the controller is changed.

Setup (once):
  1. UniFi Network → Settings → Control Plane → Integrations → create an API key.
     (Cloud key? The docs also allow keys from unifi.ui.com.)
  2. Look at the console's certificate fingerprint and pin it (Cloud Keys use a
     self-signed certificate, so normal verification fails):
       python3 unifi_collect.py --host 192.168.1.2 --show-cert
     Compare it with what your browser shows for https://192.168.1.2, then:

Usage:
  export UNIFI_API_KEY=...            # never put the key in a file in this repo
  python3 unifi_collect.py --host 192.168.1.2 --pin <SHA-256 fingerprint>
  python3 unifi_collect.py --host 192.168.1.2 --pin <fp> --raw unifi-raw   # also save raw API JSON

Options: --site NAME (when the controller has several), --out FILE (default
unifi-snapshot.yaml), --ca-cert FILE (verify against your own CA instead of a pin),
--insecure (no verification at all; prints the fingerprint, avoid it).
The snapshot and raw files hold real IPs, MACs and SSIDs: they are git-ignored.

API reference: https://developer.ui.com/network/ (written against v11.1.61).
"""
import argparse
import datetime
import hashlib
import http.client
import ipaddress
import json
import os
import pathlib
import ssl
import sys
import urllib.parse

import yaml

ROOT = pathlib.Path(__file__).resolve().parent
API = "/proxy/network/integration"
PAGE = 200                              # the API's maximum page size
# VLAN colours for the snapshot, in table order (the defaults of inventory.yaml)
PALETTE = ["#58a6ff", "#f0883e", "#bc8cff", "#3fb950", "#e3b341", "#39c5cf", "#f85149", "#ff7eb6", "#a5d6ff"]


class CollectError(Exception):
    pass


# ---------------------------------------------------------------- HTTP (GET only)
def fingerprint(der):
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def norm_fp(fp):
    return fp.replace(":", "").replace(" ", "").upper()


class Client:
    """Minimal GET-only client for the UniFi Network Integration API."""

    def __init__(self, host, key=None, pin=None, ca_cert=None, insecure=False, timeout=20):
        self.host, self.key, self.pin, self.timeout = host, key, pin, timeout
        if pin or insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE        # checked against the pin below instead
        else:
            ctx = ssl.create_default_context(cafile=ca_cert)
            if ca_cert:
                ctx.check_hostname = False         # consoles are reached by IP; the CA is still checked
        self.ctx, self.insecure = ctx, insecure
        self.conn = None

    def connect(self):
        """Open the TLS connection and check the pin before any request (and the key) is sent."""
        h, _, port = self.host.partition(":")
        self.conn = http.client.HTTPSConnection(h, int(port or 443), context=self.ctx, timeout=self.timeout)
        try:
            self.conn.connect()
        except ssl.SSLCertVerificationError as e:
            raise CollectError(
                f"certificate of {self.host} not trusted ({e.verify_message}). Cloud Keys use a self-signed "
                f"certificate: run with --show-cert, compare the fingerprint, then pass --pin <fingerprint>.")
        except OSError as e:
            raise CollectError(f"cannot connect to {self.host}: {e}")
        fp = fingerprint(self.conn.sock.getpeercert(binary_form=True))
        if self.pin and norm_fp(self.pin) != norm_fp(fp):
            self.conn.close()
            raise CollectError(f"certificate fingerprint of {self.host} is {fp}, not the pinned one. "
                               "Nothing was sent. If the console got a new certificate, check it and pin the new one.")
        if self.insecure:
            print(f"warning: certificate not verified (fingerprint {fp}); use --pin {fp} next time", file=sys.stderr)
        return fp

    def get(self, path, params=None, optional=False):
        if self.conn is None:
            self.connect()
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        try:
            self.conn.request("GET", url, headers={"X-API-KEY": self.key, "Accept": "application/json"})
            r = self.conn.getresponse()
            body = r.read()
        except (OSError, http.client.HTTPException):
            self.conn.close()                      # one reconnect (keep-alive may have been dropped)
            self.connect()
            self.conn.request("GET", url, headers={"X-API-KEY": self.key, "Accept": "application/json"})
            r = self.conn.getresponse()
            body = r.read()
        if r.status == 401:
            raise CollectError("the controller refused the API key (401). Check UNIFI_API_KEY.")
        if r.status == 403:
            raise CollectError(f"the API key may not read {path} (403).")
        if r.status == 404 and optional:
            return None                            # endpoint not in this Network version
        if r.status != 200:
            raise CollectError(f"GET {path} → HTTP {r.status}: {body[:300].decode(errors='replace')}")
        try:
            return json.loads(body)
        except ValueError:
            raise CollectError(f"GET {path} did not return JSON. Is {self.host} a UniFi OS console "
                               "with UniFi Network 9.0 or newer?")

    def pages(self, path, optional=False):
        """All items of a paged list endpoint."""
        out, offset = [], 0
        while True:
            page = self.get(path, {"offset": offset, "limit": PAGE}, optional=optional)
            if page is None:
                return None
            items = page.get("data", [])
            out += items
            offset += len(items)
            if not items or offset >= page.get("totalCount", 0):
                return out


# ---------------------------------------------------------------- collect raw data
def collect(c, site_name=None):
    raw = {"info": c.get("/v1/info")}
    sites = c.pages("/v1/sites")
    if not sites:
        raise CollectError("the controller lists no sites")
    if site_name:
        site = next((s for s in sites if site_name in (s.get("name"), s.get("internalReference"), s.get("id"))), None)
        if site is None:
            raise CollectError(f"no site '{site_name}'; sites: {', '.join(s.get('name', '?') for s in sites)}")
    elif len(sites) == 1:
        site = sites[0]
    else:
        site = next((s for s in sites if s.get("internalReference") == "default"), None)
        if site is None:
            raise CollectError(f"several sites, pick one with --site: {', '.join(s.get('name', '?') for s in sites)}")
    raw["site"] = site
    sp = f"/v1/sites/{site['id']}"
    raw["devices"] = [c.get(f"{sp}/devices/{d['id']}") for d in c.pages(f"{sp}/devices")]
    raw["networks"] = [c.get(f"{sp}/networks/{n['id']}") for n in (c.pages(f"{sp}/networks", optional=True) or [])]
    raw["wifi"] = c.pages(f"{sp}/wifi/broadcasts", optional=True) or []
    raw["clients"] = c.pages(f"{sp}/clients")
    raw["lags"] = c.pages(f"{sp}/switching/lags", optional=True) or []
    raw["wans"] = c.pages(f"{sp}/wans", optional=True) or []
    return raw


# ---------------------------------------------------------------- raw → snapshot (no network)
def speed(mbps):
    if not mbps:
        return None
    return f"{mbps // 1000}G" if mbps >= 1000 and mbps % 1000 == 0 else f"{mbps / 1000:g}G" if mbps >= 1000 else f"{mbps}M"


def subnet(net):
    v4 = net.get("ipv4Configuration") or {}
    host, plen = v4.get("hostIpAddress"), v4.get("prefixLength")
    if not host or plen is None:
        return None
    try:
        return str(ipaddress.ip_interface(f"{host}/{plen}").network)
    except ValueError:
        return None


def device_type(d):
    f = d.get("features") or {}
    f = set(f) if isinstance(f, (list, dict)) else set()
    return "gateway" if "gateway" in f else "switch" if "switching" in f else "access point" if "accessPoint" in f else "device"


def build_snapshot(raw):
    nets = sorted(raw.get("networks", []), key=lambda n: (n.get("vlanId") or 1))
    vkey = {}                                   # network id → VLAN key used in the snapshot
    vlans = []
    for i, n in enumerate(nets):
        vid = n.get("vlanId") or 1
        key = str(vid)
        vkey[n["id"]] = key
        vlans.append({"key": key, "tag": f"VLAN {vid}", "name": n.get("name", key), "subnet": subnet(n),
                      "color": PALETTE[i % len(PALETTE)],
                      "note": ("default network" if n.get("default") else "")
                              + ("" if n.get("enabled", True) else " · disabled"),
                      "management": n.get("management")})
    native = next((vkey[n["id"]] for n in nets if n.get("default")), None)

    devs = raw.get("devices", [])
    dname = {d["id"]: d.get("name") or d.get("model") or d["id"] for d in devs}
    clients = raw.get("clients", [])
    lag_ports = {}                              # (device id, port idx) → LAG name
    for lag in raw.get("lags", []):
        for m in lag.get("members", []):
            for idx in m.get("portIdxs", []):
                lag_ports[(m.get("deviceId"), idx)] = lag.get("id")

    out_devs = []
    for d in devs:
        ports = []
        for p in (d.get("interfaces") or {}).get("ports", []):
            idx = p.get("idx")
            sfp = p.get("connector", "RJ45") != "RJ45"
            e = {"name": f"{'sfpp' if sfp else 'port'}{idx}", "connector": p.get("connector"),
                 "state": p.get("state"), "speed": speed(p.get("speedMbps")) if p.get("state") == "UP" else None,
                 "max_speed": speed(p.get("maxSpeedMbps"))}
            if (p.get("poe") or {}).get("enabled"):
                e["poe"] = p["poe"].get("standard") or True
            if (d["id"], idx) in lag_ports:
                e["lag"] = lag_ports[(d["id"], idx)]
            ports.append({k: v for k, v in e.items() if v is not None})
        radios = [f"{r['frequencyGHz']:g} GHz · {r.get('wlanStandard', '?')} · ch {r.get('channel', '?')}"
                  for r in (d.get("interfaces") or {}).get("radios", []) if r.get("frequencyGHz")]
        up = (d.get("uplink") or {}).get("deviceId")
        e = {"name": dname[d["id"]], "type": device_type(d), "model": d.get("model"),
             "ip": d.get("ipAddress"), "mac": d.get("macAddress"),
             "os": f"UniFi {d['firmwareVersion']}" if d.get("firmwareVersion") else None,
             "state": d.get("state"), "uplink": dname.get(up, up) if up else None,
             "radios": radios or None, "ports": ports or None,
             "connected": sorted(cl.get("name") or cl.get("ipAddress") or cl.get("macAddress") or "?"
                                 for cl in clients if cl.get("uplinkDeviceId") == d["id"]) or None}
        out_devs.append({k: v for k, v in e.items() if v is not None})
    out_devs.sort(key=lambda x: ["gateway", "switch", "access point", "device"].index(x["type"]))

    ssids = []
    for w in raw.get("wifi", []):
        ref = w.get("network") or {}
        key = vkey.get(ref.get("networkId")) if ref.get("type") == "SPECIFIC" else native
        e = {"name": w.get("name"), "redacted": w.get("name"), "vlan": key,
             "bands": [f"{f:g} GHz" for f in w.get("broadcastingFrequenciesGHz", [])] or None,
             "kind": "IoT" if w.get("type") == "IOT_OPTIMIZED" else None,
             "enabled": False if w.get("enabled") is False else None}
        ssids.append({k: v for k, v in e.items() if v is not None})

    out_clients = []
    for cl in sorted(clients, key=lambda c: (c.get("type", ""), c.get("name") or "")):
        e = {"name": cl.get("name"), "type": cl.get("type"), "ip": cl.get("ipAddress"), "mac": cl.get("macAddress"),
             "via": dname.get(cl.get("uplinkDeviceId"), cl.get("uplinkDeviceId"))}
        out_clients.append({k: v for k, v in e.items() if v is not None})

    info, site = raw.get("info") or {}, raw.get("site") or {}
    return {
        "source": {"controller": f"UniFi Network {info.get('applicationVersion', '?')}",
                   "site": site.get("name"), "collected": datetime.date.today().isoformat(),
                   "note": "facts only; switch port VLANs and which client sits on which port are "
                           "not in the official API, fill those in by hand"},
        "vlans": vlans,
        "devices": out_devs,
        "ssids": ssids,
        "lags": [{"id": lg.get("id"), "type": lg.get("type"),
                  "members": [{"device": dname.get(m.get("deviceId"), m.get("deviceId")), "ports": m.get("portIdxs")}
                              for m in lg.get("members", [])]} for lg in raw.get("lags", [])] or None,
        "wans": [w.get("name") for w in raw.get("wans", [])] or None,
        "clients": out_clients,
    }


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only UniFi Network collector for the homelab diagram.")
    ap.add_argument("--host", default=os.environ.get("UNIFI_HOST"), help="console IP or name (or UNIFI_HOST)")
    ap.add_argument("--site", help="site name when the controller has several")
    ap.add_argument("--out", default=str(ROOT / "unifi-snapshot.yaml"))
    ap.add_argument("--raw", metavar="DIR", help="also save the raw API responses as JSON in DIR")
    tls = ap.add_mutually_exclusive_group()
    tls.add_argument("--pin", help="SHA-256 fingerprint of the console's certificate (recommended)")
    tls.add_argument("--ca-cert", metavar="FILE", help="verify against this CA certificate instead")
    tls.add_argument("--insecure", action="store_true", help="don't verify the certificate at all")
    tls.add_argument("--show-cert", action="store_true", help="print the certificate fingerprint and exit (sends no key)")
    a = ap.parse_args(argv)
    if not a.host:
        ap.error("--host (or UNIFI_HOST) is required")
    try:
        if a.show_cert:
            print(_show(a.host))
            return 0
        key = os.environ.get("UNIFI_API_KEY")
        if not key:
            ap.error("set UNIFI_API_KEY in the environment (not on the command line, where it lands in shell history)")
        c = Client(a.host, key, pin=a.pin, ca_cert=a.ca_cert, insecure=a.insecure)
        raw = collect(c, a.site)
    except CollectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.raw:
        d = pathlib.Path(a.raw)
        d.mkdir(parents=True, exist_ok=True)
        for k, v in raw.items():
            (d / f"{k}.json").write_text(json.dumps(v, indent=2))
    snap = build_snapshot(raw)
    pathlib.Path(a.out).write_text(
        "# UniFi snapshot for the homelab diagram (unifi_collect.py). Real IPs, MACs and SSIDs: keep it private.\n"
        + yaml.safe_dump(snap, sort_keys=False, allow_unicode=True, width=120))
    n = snap
    print(f"{a.out}: {len(n['vlans'])} VLANs, {len(n['devices'])} UniFi devices, "
          f"{len(n['ssids'])} SSIDs, {len(n['clients'])} clients")
    return 0


def _show(host):
    """Fingerprint of the console's certificate; connects without sending any request."""
    c = Client(host, pin="", insecure=False)   # unverified context, no pin to compare: just read the cert
    c.ctx.check_hostname, c.ctx.verify_mode = False, ssl.CERT_NONE
    fp = c.connect()
    c.conn.close()
    return f"SHA-256 fingerprint of {host}: {fp}"


if __name__ == "__main__":
    sys.exit(main())
