"""Offline checks with an independent firmware state and ordered CGI calls."""
import importlib.util
import unittest
from urllib.parse import parse_qs

spec = importlib.util.spec_from_file_location("api", "custom_components/zyxel_gs1200_8v3/api.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class Device(api.Client):
    def __init__(self):
        super().__init__({"host":"example.invalid", "password":"", "ports":["8"]}, None)
        self.calls = []
        self.pages = []
        self.rows = {1:[1, 0, 510], 20:[2, 2, 0], 30:[3, 2, 0]}
        self.pvid = [1]*8
        self.enabled = 255
        self.ignore = False
        self.identity = {}

    async def request(self, path, body=None, plain=False):
        name, _, query = path.partition("?")
        self.pages.append(name)
        if name == "zVLAN_1Q_List.html":
            return f"var pvids={self.pvid}; _trunk_info:[0,0,0,0,0,0,0,0]; mgmt_vlan:['1']; var vlanState=1;"
        if name == "vlanEntry.xml":
            return "".join(f"{i},{v},{v},0,{t},{u};" for v,(i,t,u) in self.rows.items())
        if name == "zPort.html":
            states = [self.enabled >> i & 1 for i in range(8)]
            return f"var max_port_num=8; state:{states},fc_cfg:{[0]*8},spd_cfg:{[0]*8}"
        if not name.endswith(".cgi"):
            return ""
        self.calls.append(name)
        args = {k:v[0] for k,v in parse_qs(query).items()}
        if name == "zport_setting.cgi":
            assert body["g_port_map"] == "128"
            self.enabled = int(body["g_port_state"])
        elif name == "zqvlanSet.cgi":
            if self.ignore:
                return ""
            v = int(args["vid"])
            if args["action"] == "del":
                del self.rows[v]
            else:
                self.rows[v] = [int(args[k]) for k in ("vidx","tagMbrs","untagMbrs")]
        elif name == "zqvlanPvidSet.cgi":
            assert args["changePbmp"] == "256"
            self.pvid = [int(args[f"vid{i}"]) for i in range(8)]
        else:
            raise AssertionError(name)
        return ""


class Profiles(unittest.IsolatedAsyncioTestCase):
    async def test_port_write_reads_only_port_page(self):
        c = Device()
        after = await c.change(await c.read("enabled"), "enabled", 0, 8)
        self.assertEqual(after["enabled"][8], 0)
        self.assertEqual(c.pages, ["zPort.html", "zport_setting.cgi", "zPort.html"])
        c.pages.clear()
        await c.change(await c.read("enabled"), "enabled", 0, 8)
        self.assertEqual(c.pages, ["zPort.html"])

    async def test_profile_skips_diagnostics_but_verifies_membership(self):
        c = Device()
        c.rows[20][1] |= 1 << 8
        after = await c.change(await c.read("profile"), "profile", (20, set()), 8)
        self.assertTrue(api.matches(after, 8, 20, set()))
        self.assertTrue(c.enabled & 128)
        self.assertEqual(len(c.pages), 16)
        self.assertFalse({"portStatus.xml", "zManagement.html", "zadvenced_set_modify.html",
                          "zIGMP_Snooping.html"}.intersection(c.pages))

    async def test_roundtrip(self):
        c = Device()
        for v, tags in [(1,{20,30}), (20,set()), (30,set()), (1,{20,30})]:
            d = await c.change(await c.read(), "profile", (v,tags), 8)
            self.assertTrue(api.matches(d,8,v,tags))
            self.assertEqual(c.enabled,255)
            self.assertTrue(api.matches(d,1,1,{20,30}))
            self.assertEqual(c.pvid[:7],[1]*7)
        c.calls.clear()
        await c.profile(d,8,1,{20,30})
        self.assertFalse(c.calls)

    async def test_protection(self):
        c = Device()
        for p,v,t in [(1,20,set()),(8,99,set()),(8,1,{1})]:
            with self.assertRaises(api.Error):
                await c.profile(await c.read(),p,v,t)
        self.assertFalse(c.calls)

    async def test_silent_failure(self):
        c = Device()
        c.ignore = True
        with self.assertRaises(api.Error):
            await c.profile(await c.read(),8,20,set())
        self.assertEqual(c.enabled,127)
        self.assertEqual(c.pvid,[1]*8)

    async def test_disabled_stays_disabled(self):
        c = Device()
        c.enabled = 127
        await c.profile(await c.read(),8,20,set())
        self.assertEqual(c.enabled,127)

    async def test_lifecycle(self):
        c = Device()
        c.system = True
        d = await c.change(await c.read(), "create", 33, 8)
        self.assertEqual(d["vlans"][33][2],256)
        await c.change(d,"delete",33)
        self.assertNotIn(33,c.rows)
        for v in (1,20):
            with self.assertRaises(api.Error):
                await c.change(await c.read(),"delete",v)

    def test_bad_mask(self):
        with self.assertRaises(api.Error):
            api.table("1,1,1,0,0,512;")


class Login(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        self.answer = 'var allow = 1;'
        self.paths = []
        self.transports = []

        async def handler(request):
            self.paths.append(request.path)
            self.transports.append(request.transport)
            if request.path == "/logon.cgi":
                self.assertTrue(request.headers["Referer"].endswith("/zlogin.html"))
                return web.Response(text=self.answer, headers={"Set-Cookie":"Cookies=test=; Path=/"})
            if request.path == "/zindex.html":
                self.assertEqual(request.headers.get("Cookie"), "Cookies=test=")
                return web.Response(text="GS1200-8 v3")
            if request.path == "/zlogout.cgi":
                self.assertEqual(await request.text(), "Cookies=test=\r\n")
            return web.Response(text="")

        app = web.Application()
        app.router.add_route("*", "/{path}", handler)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.client = api.Client({"host":"example.invalid", "password":"test"}, api.tls(True))
        self.client.base = str(server.make_url("/"))

    async def test_fresh_connections_preserve_session(self):
        async with self.client.session():
            await self.client.request("zPort.html")
        self.assertEqual(self.paths, [
            "/zlogin.html", "/logon.cgi", "/zindex.html", "/zPort.html", "/zlogout.cgi"
        ])
        self.assertEqual(len(set(self.transports)), len(self.paths))
        self.assertFalse(self.client.cookie_header("zPort.html"))

    async def test_stage_after_logout(self):
        with self.assertRaisesRegex(api.Error, "Missing pvids"):
            async with self.client.session():
                await self.client.network()
        self.assertEqual(self.paths[-1], "/zlogout.cgi")
        self.assertEqual(self.client.stage, "zVLAN_1Q_List.html")

    async def test_denial_reasons(self):
        for code, msg in [(1, "password"), (2, "Another session")]:
            self.answer = f'var allow=0; var errType="{code}";'
            with self.assertRaisesRegex(api.Error, msg):
                async with self.client.session():
                    self.fail("Denied session accepted")
        self.assertNotIn("/zlogout.cgi", self.paths)

    def test_sanitized_errors(self):
        import socket
        import ssl
        for err, hint in [(socket.gaierror, "DNS"), (ssl.SSLError, "TLS"),
                          (TimeoutError, "Timeout"), (ValueError, "firmware")]:
            msg = api.explain(err("secret"), "zlogin.html")
            self.assertIn(hint, msg)
            self.assertNotIn("secret", msg)


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_only_retry_refused_connections(self):
        import errno
        from unittest.mock import AsyncMock, patch
        client = api.Client({"host": "example.invalid", "password": ""}, None)
        refused = api.aiohttp.ClientConnectorError(None, OSError(errno.ECONNREFUSED, "refused"))
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock):
            client._exchange = AsyncMock(side_effect=[refused, "ok"])
            self.assertEqual(await client.request("zlogout.cgi", "test", True), "ok")
            self.assertEqual(client._exchange.await_count, 2)
            client._exchange = AsyncMock(side_effect=refused)
            with self.assertRaises(api.aiohttp.ClientConnectorError):
                await client.request("zPort.html")
            self.assertEqual(client._exchange.await_count, 3)
            for error in (TimeoutError(), api.aiohttp.ServerDisconnectedError(),
                          ConnectionResetError()):
                client._exchange = AsyncMock(side_effect=error)
                with self.assertRaises(type(error)):
                    await client.request("zqvlanSet.cgi?action=mod")
                self.assertEqual(client._exchange.await_count, 1)
                self.assertEqual(client.stage, "zqvlanSet.cgi")
