"""
Unit tests for Weather Provider registry integration and MCP execution.
"""

import unittest
from unittest.mock import patch

from services.common.providers.registry import global_provider_registry
from services.weather_service.provider import WeatherProvider


class FakeMCPTool:
    def __init__(self, name: str, result_data: str):
        self.name = name
        self.result_data = result_data

    async def ainvoke(self, args: dict):
        return self.result_data


class FakeMCPClient:
    def __init__(self, tool_name: str, result_data: str):
        self.tool = FakeMCPTool(tool_name, result_data)

    async def get_tools(self):
        return [self.tool]


class TestWeatherProvider(unittest.IsolatedAsyncioTestCase):
    async def test_weather_mcp_adapter_registration_and_registry_selection(self):
        adapter = global_provider_registry.select_adapter("weather", "weather.search")
        self.assertIsNotNone(adapter)
        self.assertEqual(adapter.provider_id, "openweather_mcp")

    async def test_weather_mcp_live_execution_and_fallback(self):
        provider = WeatherProvider()
        fake_mcp = FakeMCPClient("get_weather", "Tokyo: 20C Clear sky")
        provider._mcp_client = fake_mcp

        with patch.object(provider, "_resolve_api_key", return_value="test-key"):
            res = await provider.get_weather(query="Tokyo Weather", destination="Tokyo")

        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "openweather_mcp")
        self.assertIn("Tokyo", res.text)
