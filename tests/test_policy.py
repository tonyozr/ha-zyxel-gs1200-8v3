"""Coordinator contract tests with local stand-ins for Home Assistant."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class StubCoordinator:
    def __init__(self, *args, **kwargs):
        self.update_interval = kwargs["update_interval"]
        self.data = None

    def async_update_listeners(self):
        pass

    def async_set_updated_data(self, data):
        self.data = data


def load_integration():
    modules = {name: MagicMock() for name in (
        "voluptuous", "homeassistant", "homeassistant.config_entries",
        "homeassistant.helpers", "homeassistant.helpers.storage",
        "homeassistant.helpers.service", "homeassistant.helpers.update_coordinator",
        "homeassistant.exceptions",
    )}
    modules["homeassistant.helpers.update_coordinator"].DataUpdateCoordinator = StubCoordinator
    modules["homeassistant.exceptions"].HomeAssistantError = RuntimeError
    path = Path("custom_components/zyxel_gs1200_8v3/__init__.py")
    spec = importlib.util.spec_from_file_location("test_zyxel", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**modules, spec.name: module}):
        spec.loader.exec_module(module)
    return module


class Policy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ha = load_integration()
        self.entry = SimpleNamespace(entry_id="test", options={},
                                     data={"host":"example.invalid", "password":"test"})
        self.store = SimpleNamespace(async_load=AsyncMock(return_value=None),
                                     async_save=AsyncMock(), async_remove=AsyncMock())
        self.ha.Store.return_value = self.store

    def coordinator(self):
        c = self.ha.Coordinator(None, self.entry, None)
        c.client = MagicMock(stage="zPort.html")
        c.client.read = AsyncMock(return_value={"identity": {}})
        c.client.change = AsyncMock(return_value={"identity": {}, "pvid": {3: 20}})
        return c

    async def test_upgrade_refresh_write_restart(self):
        self.entry.options = {"ports": ["3"]}
        c = self.coordinator()
        self.assertIsNone(c.update_interval)
        c.data = await c._async_update_data()
        c.client.read.assert_awaited_once()
        c.client.session.assert_called_once()
        c.client.reset_mock()
        self.assertEqual(await c._async_update_data(), {"identity": {}})
        c.client.read.assert_awaited_once()
        c.client.reset_mock()
        await c.write("profile", (20, set()), 3)
        c.client.session.assert_called_once()
        c.client.read.assert_awaited_once()
        c.client.change.assert_awaited_once_with({"identity": {}}, "profile", (20, set()), 3)
        saved = self.store.async_save.await_args.args[0]
        self.store.async_load.return_value = json.loads(json.dumps(saved))
        after = self.coordinator()
        after.client.read.side_effect = TimeoutError()
        self.assertEqual((await after._async_update_data())["pvid"][3], 20)
        self.assertIsNotNone(after.observed_at)
        after.client.session.assert_called_once()

    async def test_partial_read_preserves_other_values_and_times(self):
        c = self.coordinator()
        c.data = {"identity": {}, "led": 1, "link": {3: 1000, 4: 100}}
        c.observations = {"led": "earlier"}
        c.client.change.return_value = {"enabled": {3: 0}}
        await c.write("enabled", 0, 3)
        c.client.read.assert_awaited_once_with("enabled")
        self.assertEqual(c.data["led"], 1)
        self.assertEqual(c.observations["led"], "earlier")
        self.assertEqual(c.data["link"], {3: 0, 4: 100})
        self.assertIsNotNone(c.observations["enabled"])

    async def test_failed_write_does_not_poll(self):
        c = self.coordinator()
        c.client.change.side_effect = TimeoutError()
        with self.assertRaises(RuntimeError):
            await c.write("enabled", 1, 3)
        self.assertFalse(c.operations)
        self.store.async_remove.assert_awaited_once()
        self.assertEqual(c.data, {"identity": {}})
        c.client.session.assert_called_once()

    async def test_opt_in_polling(self):
        self.entry.options = {"update_periodically": True}
        c = self.coordinator()
        self.assertEqual(c.update_interval.total_seconds(), 90)
        await c._async_update_data()
        c.client.read.assert_awaited_once()

    async def test_old_option_does_not_enable_a_timer(self):
        for options in ({}, {"write_only": True}, {"write_only": False},
                        {"update_periodically": False}):
            self.entry.options = options
            c = self.coordinator()
            self.assertIsNone(c.update_interval)
            await c._async_update_data()
            c.client.read.assert_awaited_once()
            self.store.async_load.assert_not_called()

    async def test_queue_and_cancellation(self):
        c = self.coordinator()
        events = []
        c.async_update_listeners = lambda: events.append(
            (c.progress("profile", 3), c.progress("enabled", 2)))
        async with c.operation("profile", 3, (20, {30})):
            queued = asyncio.create_task(c.write("enabled", 1, 2))
            await asyncio.sleep(0)
            self.assertEqual(events[-1], ("running", "queued"))
            queued.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await queued
            self.assertEqual(events[-1], ("running", None))
        self.assertEqual(events[-1], (None, None))
        c.client.session.assert_not_called()

    async def test_write_and_refresh_indication(self):
        c = self.coordinator()
        c.data = {"identity": {}, "enabled": {3: 1}}
        events = []
        c.async_update_listeners = lambda: events.append(
            (c.progress("enabled", 3), c.progress("refresh", None), c.data["enabled"][3]))
        c.client.change.return_value = {"enabled": {3: 0}}
        await c.write("enabled", 0, 3)
        await c._async_update_data()
        self.assertEqual(events, [("running", None, 1), (None, None, 0),
                                  (None, "running", 0), (None, None, 0)])
        self.assertEqual(c.client.session.call_count, 2)
