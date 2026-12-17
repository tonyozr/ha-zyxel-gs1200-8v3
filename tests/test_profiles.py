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
        self.rows = {1:[1, 0, 510], 20:[2, 2, 0], 30:[3, 2, 0]}
        self.pvid = [1]*8
        self.enabled = 255
        self.ignore = False
        self.identity = {}

    async def request(self, path, body=None, plain=False):
        name, _, query = path.partition("?")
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
