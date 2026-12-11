"""
MCP Integrations Domain Settings.
"""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class MCPSettings(BaseDomainSettings):
    flight_mcp_command: str | None = Field(default="aviationstack-mcp")
    aviationstack_api_key: str | None = None
    hotel_mcp_command: str | None = Field(
        default="npx -y @modelcontextprotocol/server-duckduckgo"
    )
    weather_mcp_command: str | None = Field(default="openweather-mcp")
    openweather_api_key: str | None = None
    openweather_base_url: str = "https://api.openweathermap.org/data/2.5"
    mcp_timeout_seconds: float = 15.0

    @classmethod
    def load(cls) -> "MCPSettings":
        aliases = {
            "flight_mcp_command": "AVIATIONSTACK_MCP_COMMAND",
            "aviationstack_api_key": "AVIATIONSTACK_API_KEY",
            "hotel_mcp_command": "DUCKDUCKGO_MCP_COMMAND",
            "weather_mcp_command": "OPENWEATHER_MCP_COMMAND",
            "openweather_api_key": "OPENWEATHER_API_KEY",
            "openweather_base_url": "OPENWEATHER_BASE_URL",
            "mcp_timeout_seconds": "MCP_TIMEOUT_SECONDS",
        }
        return cls.load_from_env(prefix="MCP", aliases=aliases)
