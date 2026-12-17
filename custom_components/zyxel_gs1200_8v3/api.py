"""Local GS1200-8v3 web protocol. Serialize whole transactions in HA."""
import asyncio
import time
import errno
import logging
import hashlib
import socket
import re
import ssl
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlencode

import aiohttp
from yarl import URL

PORTS = range(1, 9)
SPEED = ["Auto", "1000 Full", "100 Auto", "100 Full", "10 Auto", "10 Full"]


class Error(Exception):
    """Invalid or unconfirmed operation."""


def check(ok, msg="Unsupported firmware response"):
    if not ok:
        raise Error(msg)


def explain(exc, stage):
    """Report only local labels, never raw response bodies, URLs or credentials."""
    if isinstance(exc, Error):
        reason = str(exc)
    elif isinstance(exc, (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError)):
        reason = "HTTPS certificate verification failed. Check the hostname and CA."
    elif isinstance(exc, (aiohttp.ClientSSLError, ssl.SSLError)):
        reason = "TLS handshake failed. Check HTTPS port and firmware TLS support."
    elif isinstance(exc, TimeoutError):
        reason = "Timeout. Check routing and firewall access from Home Assistant."
    elif isinstance(getattr(exc, "os_error", exc), socket.gaierror):
        reason = "DNS lookup failed in Home Assistant. Try the switch IP address."
    elif isinstance(exc, (aiohttp.ServerDisconnectedError, ConnectionResetError)):
        reason = "The switch closed the connection."
    elif isinstance(exc, (aiohttp.ClientConnectorError, OSError)):
        reason = "Cannot open the HTTPS connection from Home Assistant."
    elif isinstance(exc, (ValueError, KeyError)):
        reason = "Unexpected firmware data or invalid host/port."
    else:
        reason = type(exc).__name__
    return f"{stage}: {reason}"


def tls(verify):
    ctx = ssl.create_default_context()
    ctx.set_ciphers("DEFAULT:AES128-GCM-SHA256")
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def array(page, key):
    match = re.search(r"\b" + key + r"""\s*[:=]\s*\[([\d,'"\s]*)\]""", page)
    check(match, "Missing " + key)
    values = [int(x.strip(" '\"\n")) for x in match[1].split(",") if x.strip()]
    check(len(values) >= 8, "Short array " + key)
    return dict(zip(PORTS, values))


def table(payload):
    vlans = {}
    indices = set()
    for row in payload.strip().strip(";").split(";"):
        f = [x.strip() for x in row.split(",")]
        check(len(f) >= 6, "Unexpected VLAN record")
        idx, vid, tag, untag = map(int, (f[0], f[1], f[4], f[5]))
        check(1 <= vid <= 4094 and vid not in vlans and idx not in indices)
        check((tag | untag) & ~510 == 0, "Unknown VLAN port mask")
        indices.add(idx)
        vlans[vid] = (idx, f[2], tag, untag & ~tag)
    check(1 in vlans, "Missing default VLAN")
    return vlans


def members(data, port, field):
    return sorted(v for v, row in data["vlans"].items() if row[field] & (1 << port))


def vlan_request(data, vid, port, mode):
    vlans = data["vlans"]
    old = vlans.get(vid)
    if old:
        idx, name, t, u = old
    else:
        check(mode in ("tagged", "untagged"), "Unknown VLAN")
        used = {row[0] for row in vlans.values()}
        idx = next(i for i in range(1, 4096) if i not in used)
        name, t, u = str(vid), 0, 0
    before = t | u
    action = "mod" if old else "add"
    if mode == "delete":
        check(vid != 1 and vid != data["management"] and vid not in data["pvid"].values(),
              "Default, management or active PVID cannot be deleted")
        action = "del"
    else:
        bit = 1 << port
        t = (t & ~bit) | (bit if mode == "tagged" else 0)
        u = (u & ~bit) | (bit if mode == "untagged" else 0)
        if old and old[2:] == (t, u):
            return None, vlans
        check(re.fullmatch(r"[\w.-]{0,32}", name, re.ASCII), "Unsupported VLAN name")
    params = dict(action=action, vid=vid, vidx=idx)
    if not old:
        params["fid"] = 0
    params.update(untagMbrs=u, tagMbrs=t)
    if action == "mod":
        after = t | u
        params.update(addPbmp=after & ~before, delPbmp=before & ~after,
                      changePcnt=(before ^ after).bit_count())
    expected = vlans.copy()
    if action == "del":
        del expected[vid]
    else:
        params["name"] = name
        expected[vid] = (idx, name, t, u)
    params["trunkBitMap"] = data["trunk"]
    return params, expected


class Client:
    def __init__(self, cfg, context):
        self.stage = "HTTPS"
        self.base = "https://" + cfg["host"] + "/"
        self.context = context
        self.password = cfg["password"]
        self.allowed = set(map(int, cfg.get("ports", [])))
        self.system = cfg.get("system", False)

    def cookie_header(self, path):
        # The switch needs verbatim values. Restrict them to the current session and URL.
        jar = self.jar.filter_cookies(URL(self.base + path))
        return "; ".join(f"{key}={item.value}" for key, item in jar.items())

    async def request(self, path, body=None, plain=False):
        self.stage = path.split("?")[0]
        # Give the embedded HTTPS listener time to release the previous socket.
        start = time.monotonic()
        try:
            return await self._paced_request(path, body, plain)
        finally:
            elapsed = time.monotonic() - start
            logging.getLogger(__name__).log(
                logging.WARNING if elapsed >= 3 else logging.DEBUG,
                "Switch request %s took %.2fs", self.stage, elapsed,
            )

    async def _paced_request(self, path, body, plain):
        for delay in (0.12, 0.6, 1.5):
            await asyncio.sleep(delay)
            try:
                return await self._exchange(path, body, plain)
            except aiohttp.ClientConnectorError as exc:
                # A refused TCP connect cannot have delivered an HTTP request.
                # Never replay a disconnect, timeout, or ambiguous CGI response.
                if exc.os_error.errno != errno.ECONNREFUSED or delay == 1.5:
                    raise

    async def _exchange(self, path, body, plain):
        headers = {
            "Origin": self.base[:-1],
            "Accept-Encoding": "identity",
            "Accept": "text/html,application/xhtml+xml,*/*",
            "Connection": "close",
        }
        if path != "zlogin.html":
            ref = {"logon.cgi": "zlogin.html", "zindex.html": "logon.cgi"}
            headers["Referer"] = self.base + ref.get(path, "zindex.html")
        cookies = self.cookie_header(path)
        if cookies:
            headers["Cookie"] = cookies
        if plain:
            headers["Content-Type"] = "text/plain"
        async with self.http.request("GET" if body is None else "POST",
                self.base + path, data=body, headers=headers,
                allow_redirects=False, ssl=self.context) as response:
            check(response.status in (200, 302), f"HTTP {response.status}")
            self.status[self.stage] = response.status
            self.jar.update_cookies(response.cookies, response_url=response.url)
            for raw in response.headers.getall("Set-Cookie", []):
                self.cookie_count += 1
                # Some firmware emits a non-standard session token.
                if re.match(r"\s*Cookies=", raw) and "Cookies" not in response.cookies:
                    token = raw.split(";", 1)[0].split("=", 1)[1].strip().strip('"')
                    if re.fullmatch(r"[!-~]+", token):
                        self.jar.update_cookies({"Cookies": token}, response_url=response.url)
            return await response.text(errors="replace")

    @asynccontextmanager
    async def session(self):
        self.jar = aiohttp.CookieJar(unsafe=True)
        self.status = {}
        self.cookie_count = 0
        # Keep the login cookie, but never reuse the switch's TCP connection.
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(force_close=True),
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=12),
        ) as self.http:
            login = await self.request("zlogin.html")
            digest = hashlib.sha256(self.password.encode()).hexdigest()
            interrupted = False
            try:
                result = await self.request("logon.cgi", {"password": digest})
            except (aiohttp.ServerDisconnectedError, aiohttp.ClientPayloadError, ConnectionResetError):
                # Some firmware closes the POST early. Verify once, never replay a login.
                interrupted = True
                result = ""
            flag = re.search(r"""\ballow\s*=\s*['"]?([01])\b""", result)
            allowed = flag[1] if flag else "unknown"
            pattern = r"""\berrType\s*=\s*['"]?(\d+)"""
            code = re.search(pattern, result)
            if allowed == "0" or (allowed == "unknown" and code and code[1] in ("1", "2")):
                if not code or code[1] == "0":
                    code = re.search(pattern, await self.request("zlogin.html"))
                self.stage = "logon.cgi"
                if code and code[1] == "1":
                    raise Error("The switch rejected the password.")
                if code and code[1] == "2":
                    raise Error("Another session is active. Log out or wait for expiry.")
                raise Error("The switch denied login.")
            confirmed = False
            try:
                index = await self.request("zindex.html")
                has_cookie = bool(self.cookie_header("zindex.html"))
                menu = "zPort.html" in index and "zVLAN_1Q_List.html" in index
                summary = (f"POST={self.status.get('logon.cgi', 'no response')}, "
                           f"interrupted={interrupted}, allow={allowed}, "
                           f"Set-Cookie count={self.cookie_count}, cookie_available={has_cookie}, "
                           f"index={self.status.get('zindex.html')}, menu={menu}")
                if interrupted and not has_cookie:
                    self.stage = "logon.cgi"
                    raise Error("Connection interrupted during login. " + summary)
                check(not re.search(r"""\ballow\s*=\s*['"]?0\b""", index),
                      "Session rejected. " + summary)
                check(has_cookie,
                      "Session not confirmed. " + summary)
                model = r"\bGS1200-8\s*v3\b"
                check(re.search(model, index, re.I) or (menu and re.search(model, login, re.I)),
                      "Cannot confirm GS1200-8v3 model or authenticated index. " + summary)
                confirmed = True
                self.identity = dict(re.findall(r'(\w+Str)\s*:\s*\[\s*"([^"]*)"', login))
                yield self
            finally:
                stage = self.stage
                cookies = self.cookie_header("zlogout.cgi")
                if confirmed or (allowed == "1" and cookies):
                    try:
                        await self.request("zlogout.cgi", cookies + "\r\n", True)
                    except (Error, aiohttp.ClientError, TimeoutError, OSError) as exc:
                        logging.getLogger(__name__).warning(
                            "Logout after %s failed (%s). Session may remain active until expiry.",
                            stage, type(exc).__name__,
                        )
                self.jar.clear()
                self.stage = stage

    async def network(self):
        page = await self.request("zVLAN_1Q_List.html")
        pvid = array(page, "pvids")
        trunk = None
        with suppress(Error, ValueError):
            trunk = array(page, "_trunk_info")
        mgmt = re.search(r"""mgmt_vlan\s*:\s*\[\s*['"]?(\d+)""", page)
        return dict(vlans=table(await self.request("vlanEntry.xml")), pvid=pvid,
                    management=int(mgmt[1]) if mgmt else None,
                    trunk=sum(1 << (p-1) for p in PORTS if trunk[p]) if trunk else None,
                    vlan_enabled=not bool(re.search(r"\bvlanState\s*=\s*0\b", page)))

    async def read(self, key=None):
        """Read all pages for refresh, or just the live inputs for one change."""
        d = {"identity": self.identity}
        if key in (None, "profile", "create", "delete", "igmp", "drop", "router"):
            d.update(await self.network())
        if key in (None, "profile", "enabled", "speed", "flow", "storm", "loop", "pps"):
            d.update(await self.port_state())
        pages = {
            "portStatus.xml": (),
            "zadvenced_set_modify.html": ("ingress", "egress"),
            "zManagement.html": ("led", "eee"),
            "zIGMP_Snooping.html": ("igmp", "drop", "router"),
        }
        for path, keys in pages.items():
            if key is not None and key not in keys:
                continue
            if key is None:
                with suppress(Error, ValueError, aiohttp.ClientError, TimeoutError):
                    await self.read_page(path, d)
            else:
                await self.read_page(path, d)
                check(key in d, "Setting missing from firmware response")
        return d

    async def port_state(self):
        d = {}
        page = await self.request("zPort.html")
        check(re.search(r"""\bmax_port_num\s*=\s*['"]?8\b""", page),
              "Missing eight-port configuration. Check session and firmware.")
        d.update(enabled=array(page, "state"), flow=array(page, "fc_cfg"),
                 speed=array(page, "spd_cfg"), identity=self.identity)
        check(all(d["enabled"][p] in (0, 1) and d["flow"][p] in (0, 1)
                  and d["speed"][p] in range(6) for p in PORTS), "Unexpected port flags or speed codes")
        for key, pattern in [("loop", r"lpEn\s*=\s*\[\s*(\d+)"),
                             ("storm", r"sc_en\s*=\s*(\d+)"), ("pps", r"pps\s*=\s*(\d+)")]:
            if m := re.search(pattern, page):
                d[key] = int(m[1])
        return d

    async def read_page(self, path, d):
        page = await self.request(path)
        if path == "portStatus.xml":
            m = re.search(r'portStatus\s*=\s*"([^"]+)"', page)
            if m:
                link, rate = [array("a=["+x+"]", "a") for x in m[1].split("&")[:2]]
                d["link"] = {p: {1: 10, 2: 100, 3: 1000}.get(rate[p])
                             if link[p] else 0 for p in PORTS}
        elif path.startswith("zadv"):
            for k in ("ingress", "egress"):
                d[k] = {p: v*32 for p, v in array(page, k).items()}
        elif path.startswith("zMan"):
            for k, pat in [("led", r"led_eco\s*=\s*(\d+)"),
                           ("eee", r"eeeinfo_ds\s*=\s*\{[^}]*enable_bit\s*:\s*(0x[\da-fA-F]+|\d+)"),
                           ("snmp", r"snmpv2\s*:\s*(\d+)")]:
                if m := re.search(pat, page):
                    d[k] = int(bool(int(m[1], 0)))
        else:
            for k, field in [("igmp", "state"), ("drop", "umcdropState"), ("router", "rstic")]:
                if m := re.search(r"igmp_ds\s*=\s*\{[^}]*\b"+field+r"\s*:\s*(\d+)", page):
                    d[k] = int(m[1])

    async def ethernet(self, d, p, k, v):
        if d[k][p] == v:
            return
        values = {key: d[key].copy() for key in ("enabled", "flow", "speed")}
        values[k][p] = v
        def mask(key):
            return sum(values[key][i] << (i-1) for i in PORTS)
        body = {f"g_port_speed{i-1}": str(values["speed"][i]) for i in PORTS}
        body.update(g_port_map=str(1 << (p-1)), g_port_state=str(mask("enabled")),
                    g_port_flwcl=str(mask("flow")), g_port_map_poe="-1", g_port_poe="-1")
        await self.request("zport_setting.cgi", body)
        page = await self.request("zPort.html")
        for key, field in zip(values, ("state", "fc_cfg", "spd_cfg")):
            check(array(page, field) == values[key], "Port settings did not match readback")
        d.update(values)

    async def vlan(self, d, vid, p, mode):
        params, expected = vlan_request(d, vid, p, mode)
        if not params:
            return
        if d["management"] == vid:
            check(expected[vid][2] | expected[vid][3], "Last management port")
        await self.request("zqvlanSet.cgi?" + urlencode(params))
        actual = table(await self.request("vlanEntry.xml"))
        check(actual == expected, "VLAN table mismatch. Inspect switch before retrying")
        d["vlans"] = actual

    async def profile(self, d, p, native, tagged):
        check(p in self.allowed and d["vlan_enabled"], "Port protected or VLAN disabled")
        check(d["trunk"] is not None and not d["trunk"] & (1 << (p-1)),
              "LAG or unknown trunk map")
        check(d["management"] in d["vlans"], "Unknown management VLAN")
        check(native not in tagged and {native, *tagged} <= d["vlans"].keys(),
              "Create VLANs first. Native VLAN cannot also be tagged")
        mg = d["management"]
        if mg not in {native, *tagged}:
            check((d["vlans"][mg][2] | d["vlans"][mg][3]) & ~(1 << p),
                  "Last management port")
        if matches(d, p, native, tagged):
            return
        restore = d["enabled"][p]
        if restore:
            await self.ethernet(d, p, "enabled", 0)
        # Leave disabled on any mismatch. Never bring up a partial profile.
        await self.vlan(d, native, p, "untagged")
        if d["pvid"][p] != native:
            new = {**d["pvid"], p: native}
            params = {f"vid{i-1}": new[i] for i in PORTS}
            params.update(changePbmp=1 << p, changePcnt=1, trunkBitMap=d["trunk"])
            await self.request("zqvlanPvidSet.cgi?" + urlencode(params))
            d.update(await self.network())
            check(new == d["pvid"], "PVID readback mismatch")
        for vid in sorted(tagged):
            await self.vlan(d, vid, p, "tagged")
        for vid in sorted(set(members(d, p, 2) + members(d, p, 3)) - {native, *tagged}):
            await self.vlan(d, vid, p, "remove")
        d.update(await self.network())
        check(matches(d, p, native, tagged), "Profile mismatch. Port left disabled")
        if restore:
            await self.ethernet(d, p, "enabled", 1)

    async def change(self, d, key, value, p=None):
        if p is not None:
            check(p in self.allowed, "Protected port")
        else:
            check(self.system, "System writes disabled")
        if key == "profile":
            await self.profile(d, p, *value)
        elif key in ("create", "delete"):
            check(d["trunk"] == 0 and d["management"] in d["vlans"] and d["vlan_enabled"],
                  "Check VLAN and LAG configuration")
            if key == "create":
                check(value not in d["vlans"], "VLAN already exists")
                await self.vlan(d, value, p, "tagged")
            else:
                check(value in d["vlans"] and not any(value in d["vlans"] and
                      (d["vlans"][value][2] | d["vlans"][value][3]) & (1 << i)
                      for i in set(PORTS)-self.allowed), "Unknown VLAN or protected members")
                await self.vlan(d, value, None, "delete")
        elif key in ("flow", "enabled", "speed"):
            await self.ethernet(d, p, key, value)
        elif key in ("ingress", "egress"):
            check(value % 32 == 0 and 0 <= value <= 1000000, "Invalid rate")
            form = {"g_selMask": str(1 << (p-1))}
            for k in ("ingress", "egress"):
                rates = d[k].copy()
                if k == key:
                    rates[p] = value
                form[f"g_{k}Speed"] = "".join(f"{rates[i]//32}_" for i in PORTS)
            await self.request("zrate_limit_set.cgi", form)
        elif key in ("storm", "loop", "pps"):
            settings = {**d, key: value}
            await self.request("zloop_prevention_set.cgi", {
                field: str(settings[k]) for k, field in
                [("loop", "lpEn"), ("storm", "storm_ctrl_en"), ("pps", "storm_ctrl_pps")]})
        elif key == "led":
            await self.request("led_cfg.cgi", {"led_state_f": str(value)})
        elif key == "eee":
            await self.request(f"zeeeSet.cgi?state={value}&portBit=4294967295")
        elif key in ("igmp", "drop", "router"):
            check(d["trunk"] == 0, "Unsupported trunk")
            param = {"igmp": "igmp_mode", "drop": "MCstate", "router": "mrouter"}[key]
            await self.request(f"zigmpSnooping.cgi?{param}={value}&trunkBitMap=0")
        else:
            raise Error("Unsupported setting")
        # These helpers already verified the changed state on the switch.
        if key in ("profile", "create", "delete", "enabled", "flow", "speed"):
            return d
        after = await self.read(key)
        check((after[key][p] if p else after[key]) == value, "Write not confirmed")
        return after


def matches(d, p, native, tagged):
    return (d["pvid"][p] == native and members(d, p, 3) == [native]
            and members(d, p, 2) == sorted(tagged))
