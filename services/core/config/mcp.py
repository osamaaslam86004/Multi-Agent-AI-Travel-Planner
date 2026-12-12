"""
MCP Integrations & Domain Provider Settings (Step 29).
Configures typed provider parameters with validated bounds, priority, enabled state, timeout, retry, cache TTL, and cost metadata.
"""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class ProviderDomainConfig(BaseDomainSettings):
    """Metadata and execution bounds for an individual domain provider."""

    enabled: bool = True
    priority: int = Field(default=10, ge=1, le=100)
    timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    max_retries: int = Field(default=2, ge=0, le=5)
    cache_ttl_seconds: int = Field(default=3600, ge=0, le=86400)
    cost_per_request_usd: float = Field(default=0.0, ge=0.0)


class MCPSettings(BaseDomainSettings):
    # Flight Agent MCP Settings
    flight_mcp_command: str | None = Field(default="aviationstack-mcp")
    aviationstack_api_key: str | None = None
    flight_timeout_seconds: float = Field(default=15.0, gt=0.0)
    flight_cache_ttl_seconds: int = Field(default=3600, ge=0)

    # Hotel Agent MCP Settings
    hotel_mcp_command: str | None = Field(
        default="npx -y @modelcontextprotocol/server-duckduckgo"
    )
    tavily_api_key: str | None = None
    tavily_mcp_command: str | None = Field(default="npx -y @tavily/mcp-server")
    hotel_timeout_seconds: float = Field(default=15.0, gt=0.0)

    # Weather Agent MCP Settings
    weather_mcp_command: str | None = Field(default="openweather-mcp")
    openweather_api_key: str | None = None
    openweather_base_url: str = "https://api.openweathermap.org/data/2.5"

    # Destination Research Agent MCP Settings
    wikivoyage_mcp_command: str | None = Field(default="wikivoyage-mcp")
    wikidata_mcp_command: str | None = Field(default="wikidata-mcp")
    unesco_mcp_command: str | None = Field(default="unesco-mcp")
    overpass_mcp_command: str | None = Field(default="overpass-mcp")

    # Activities & Attractions Agent MCP Settings
    viator_api_key: str | None = None
    viator_mcp_command: str | None = Field(default="viator-mcp")
    peek_api_key: str | None = None
    peek_mcp_command: str | None = Field(default="peek-mcp")
    ticketmaster_api_key: str | None = None
    ticketmaster_mcp_command: str | None = Field(default="ticketmaster-mcp")
    osm_mcp_command: str | None = Field(default="openstreetmap-mcp-server")
    tripadvisor_api_key: str | None = None
    tripadvisor_mcp_command: str | None = Field(default="tripadvisor-mcp")

    # Ground Transport Agent MCP Settings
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

    # Requirements & Destination Safety Agent MCP Settings
    sherpa_api_key: str | None = None
    sherpa_mcp_command: str | None = Field(default="sherpa-mcp")
    travelstate_mcp_command: str | None = Field(default="travelstate-mcp")
    cdc_mcp_command: str | None = Field(default="cdc-health-mcp")
    who_mcp_command: str | None = Field(default="who-health-mcp")
    embassy_mcp_command: str | None = Field(default="embassy-mcp")

    # Global MCP execution bounds
    mcp_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    mcp_max_retries: int = Field(default=2, ge=0, le=5)
    fake_provider_fallback_enabled: bool = Field(default=True)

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
            "sherpa_api_key": "SHERPA_API_KEY",
            "viator_api_key": "VIATOR_API_KEY",
            "peek_api_key": "PEEK_API_KEY",
            "ticketmaster_api_key": "TICKETMASTER_API_KEY",
            "mcp_timeout_seconds": "MCP_TIMEOUT_SECONDS",
            "fake_provider_fallback_enabled": "FAKE_PROVIDER_FALLBACK_ENABLED",
        }
        return cls.load_from_env(prefix="MCP", aliases=aliases)
