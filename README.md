<h1 align="center">TravelBrain AI</h1>

<p align="center">
  <img src="https://img.shields.io/badge/architecture-microservices-blue.svg" alt="Architecture">
  <img src="https://img.shields.io/badge/status-production--ready-success.svg" alt="Status">
  <a href="https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner/issues"><img src="https://img.shields.io/github/issues/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.svg" alt="GitHub Issues"></a>
  <a href="https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner/pulls"><img src="https://img.shields.io/github/issues-pr/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.svg" alt="GitHub Pull Requests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue.svg" alt="License"></a>
</p>

---

<p align="center"> An enterprise-grade, distributed multi-agent AI travel planning platform. Describe the trip you want in
    plain English and get back flights, hotels, weather, and a synthesized day-by-day itinerary — researched concurrently across independent microservices in seconds.
    <br>
</p>

#### 📝 Table of Contents
*  [About](#about)
*  [Enterprise Architecture](#architecture)
    *  [High-Level Topology](#high-level-topology)
    *  [Core Architectural Pillars](#core-architectural-pillars)
*  [Implementation Status & Development Roadmap](#roadmap)
    *  [Completed Implementation (Phases 1–3)](#completed-phases)
    *  [Remaining Roadmap (Phases 4–14)](#remaining-phases)
    *  [Testing Scope & Strategy](#testing-scope)
*  [Getting Started](#getting_started)
    *  [Prerequisites](#prerequisites)
    *  [Option 1: Microservices Deployment (Docker Compose)](#option-1-microservices-deployment-docker-compose)
    *  [Option 2: Kubernetes Deployment (Production)](#option-2-kubernetes-deployment-production)
    *  [Option 3: Local Monolith Development](#option-3-local-monolith-development)
*  [Usage](#usage)
*  [Troubleshooting](#troubleshooting)
*  [Contributing](#contributing)
*  [Acknowledgements](#acknowledgement)

--------------------------------------------------------------------------------

#### 🧐 About <a name = "about"></a>
Planning a trip usually means juggling half a dozen browser tabs — one for flights, another for hotels, a third for weather, and a notes app where you try to fit it all into a sensible order.  **TravelBrain AI**  collapses that into a single conversation. You describe the trip you want in your own words —  *"Plan a 10 day Europe trip from India in April, mid-range budget"*  — and an armada of AI domain specialists researches it in parallel.
| Specialist | Domain Intelligence | Upstream Provider |
| ------ | ------ | ------ |
| ✈️  **Flight Agent** | Route analysis, departure/arrival airports, airlines, fare estimates | AviationStack MCP |
| 🏨  **Hotel Agent** | Accommodation options matched to destination, budget, and neighborhood | Tavily MCP / DuckDuckGo MCP |
| 🌤️  **Weather Agent** | Geocoding, real-time conditions, and 5-day predictive forecasts | OpenWeather MCP  |
| 🧭  **Destination Agent** | Geographic overview, attractions, cultural etiquette, transit, local events, safety advisories | BrightData MCP / OSM Overpass MCP / Google Places MCP / PredictHQ MCP / Tavily MCP |
| 🗺️  **Synthesis Agent** | Day-by-day scheduling, budget breakdown, and executive travel plan | Groq (Llama 3.3) -> Gemini 2.5/1.5 -> Local Hugging Face (<12GB VRAM) |


--------------------------------------------------------------------------------

#### 🏛️ Enterprise Architecture <a name = "architecture"></a>
TravelBrain AI operates as a production-ready, highly available  **Event-Driven Microservices Architecture**  operating under the  **Scatter-Gather Saga Pattern**  with durable state orchestration, PostgreSQL RLS tenant isolation, and multi-tier LLM fallbacks.
##### High-Level Topology


### 🧭 Phase 5.3 — Destination Research Agent

The Destination Research Agent () provides structured intelligence covering geographic overviews, POI attractions, cultural guidance, transit networks, date-bounded local events, and strict government safety advisories.

#### Tiered Provider Matrix & Configuration

| Operation | Primary Provider Tier | Fallback Provider Tier | Configuration Envs |
| --- | --- | --- | --- |
|  |  +  +  |  ->  | ,  |
|  |  ->  ->  |  (enrichment) ->  | ,  |
|  |  ->  |  ->  | ,  |
|  |  +  |  ->  | Open-Source /  |
|  |  +  (**OFFICIAL ONLY**) | **Strict Fail-Closed** () | ,  |

#### Local Worker Startup & Testing Commands

Run the unit test suite covering Phase 5.3 contracts, attraction deduplication (<=150m & >=0.88 similarity), source-authority isolation, and worker handlers:


