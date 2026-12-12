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

    # Ground Transport MCP Settings (Phase 5.5)
    google_maps_api_key: str | None = None
    google_routes_mcp_command: str | None = Field(
        default="npx -y @googlemaps/mcp-server"
    )
    mapbox_access_token: str | None = None
    mapbox_mcp_command: str | None = Field(default="npx -y @mapbox/mcp-server")
    valhalla_mcp_command: str | None = Field(default="valhalla-mcp")
    tripgo_api_key: str | None = None
    tripgo_mcp_command: str | None = Field(default="tripgo-mcp-server")
    otp_mcp_command: str | None = Field(default="opentripplanner-mcp")
    ns_api_key: str | None = None
    regional_rail_mcp_command: str | None = Field(default="ns-mcp-server")
    variflight_api_key: str | None = None
    variflight_mcp_command: str | None = Field(default="variflight-mcp")
    uber_client_id: str | None = None
    uber_client_secret: str | None = None
    uber_mcp_command: str | None = Field(default="mcp-uber")
    expedia_api_key: str | None = None
    expedia_recs_mcp_command: str | None = Field(default="expedia-recs-mcp")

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
            "google_maps_api_key": "GOOGLE_MAPS_API_KEY",
            "mapbox_access_token": "MAPBOX_ACCESS_TOKEN",
            "tripgo_api_key": "TRIPGO_API_KEY",
            "ns_api_key": "NS_API_KEY",
            "variflight_api_key": "VARIFLIGHT_API_KEY",
            "uber_client_id": "UBER_CLIENT_ID",
            "uber_client_secret": "UBER_CLIENT_SECRET",
            "expedia_api_key": "EXPEDIA_API_KEY",
            "mcp_timeout_seconds": "MCP_TIMEOUT_SECONDS",
        }
        return cls.load_from_env(prefix="MCP", aliases=aliases)
