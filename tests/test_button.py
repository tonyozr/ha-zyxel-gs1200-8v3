"""Offline button tests using stand-ins for the HA platform."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path("custom_components/zyxel_gs1200_8v3/button.py")
        spec = importlib.util.spec_from_file_location("mock_switch.button", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
            "mock_switch": SimpleNamespace(DOMAIN="zyxel_gs1200_8v3"),
            "homeassistant.components.button": SimpleNamespace(ButtonEntity=object),
            "homeassistant.exceptions": SimpleNamespace(HomeAssistantError=RuntimeError),
            "homeassistant.helpers.device_registry": SimpleNamespace(DeviceInfo=dict),
        }):
            spec.loader.exec_module(module)
        self.coordinator = SimpleNamespace(
            async_refresh=AsyncMock(), last_update_success=True, update_interval=None
        )
        entry = SimpleNamespace(entry_id="sample", runtime_data=self.coordinator)
        entities = []
        await module.async_setup_entry(None, entry, entities.extend)
        self.button, = entities

    async def test_one_refresh_without_polling(self):
        self.assertIn(("zyxel_gs1200_8v3", "sample"),
                      self.button._attr_device_info["identifiers"])
        self.assertFalse(self.button._attr_should_poll)
        self.coordinator.async_refresh.assert_not_awaited()
        await self.button.async_press()
        self.coordinator.async_refresh.assert_awaited_once_with()
        self.assertIsNone(self.coordinator.update_interval)

    async def test_error_and_retry(self):
        self.coordinator.last_update_success = False
        self.coordinator.last_exception = RuntimeError("session busy")
        with self.assertRaisesRegex(RuntimeError, "session busy"):
            await self.button.async_press()
        self.coordinator.last_update_success = True
        await self.button.async_press()
        self.assertEqual(self.coordinator.async_refresh.await_count, 2)
