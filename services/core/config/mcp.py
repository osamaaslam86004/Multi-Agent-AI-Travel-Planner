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
    tavily_mcp_command: str | None = Field(default="tavily-mcp")
    tavily_api_key: str | None = None
    duckduckgo_mcp_command: str | None = Field(default="duckduckgo-mcp")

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
            "tavily_mcp_command": "TAVILY_MCP_COMMAND",
            "tavily_api_key": "TAVILY_API_KEY",
            "duckduckgo_mcp_command": "DUCKDUCKGO_MCP_COMMAND",
            "weather_mcp_command": "OPENWEATHER_MCP_COMMAND",
            "openweather_api_key": "OPENWEATHER_API_KEY",
            "openweather_base_url": "OPENWEATHER_BASE_URL",
        }
        return cls.load_from_env(prefix="MCP", aliases=aliases)
