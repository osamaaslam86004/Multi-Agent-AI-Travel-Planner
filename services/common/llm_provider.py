from services.core.config import get_settings

"""
Modular Multi-Provider LLM Abstraction with Token Tracking, Latency Measurement,
Structured Output Enforcement, and Fixed Local Tier Mechanics.
"""
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any

import httpx

try:
    from langchain_core.messages import (
        AIMessage,
        BaseMessage,
        HumanMessage,
        SystemMessage,
    )
except ImportError:

    class BaseMessage:  # type: ignore[no-redef]
        def __init__(self, content: str):
            self.content = content

    class AIMessage(BaseMessage):  # type: ignore[no-redef]
        pass

    class HumanMessage(BaseMessage):  # type: ignore[no-redef]
        pass

    class SystemMessage(BaseMessage):  # type: ignore[no-redef]
        pass


from services.common.schemas import LLMResult

logger = logging.getLogger("travelbrain.llm_provider")


class BaseLLMProvider(ABC):
    """Abstract Base Class defining the contract for all LLM providers."""

    def __init__(self, provider_name: str, model_name: str):
        self.provider_name = provider_name
        self.model_name = model_name

    @abstractmethod
    def is_available(self) -> bool:
        """Check if provider credentials or runtime dependencies are satisfied."""

    @abstractmethod
    async def generate(
        self,
        messages: list[BaseMessage],
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> LLMResult:
        """Asynchronously generate standard completion from input messages."""

    @abstractmethod
    async def generate_structured(
        self,
        messages: list[BaseMessage],
        response_format: Any,
        temperature: float = 0.1,
        **kwargs: Any,
    ) -> LLMResult:
        """Asynchronously generate structured output conforming to a JSON schema."""

    def _extract_json_from_text(self, text: str) -> dict[str, Any]:
        """Utility to safely extract and parse JSON object from markdown or freeform text."""
        cleaned = text.strip()
        if cleaned.startswith(""):
            cleaned = re.sub(r"^(?:json)?\n?", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\n?$", "", cleaned)
        try:
            return dict(json.loads(cleaned))
        except json.JSONDecodeError:
            match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
            if match:
                return dict(json.loads(match.group(1)))
            raise ValueError(f"Failed to parse structured JSON from text: {text[:200]}...")


# ============================================================================
# Tier 1: Groq Cloud Provider (Fast Llama-3-70B Inference)
# ============================================================================
class GroqLLMProvider(BaseLLMProvider):
    """High-throughput Groq LLM Provider."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
    ):
        self.api_key = api_key or get_settings().llm.groq_api_key or ""
        selected_model = model_name or get_settings().llm.groq_model or "llama-3.3-70b-versatile"
        super().__init__(provider_name="groq", model_name=selected_model)
        self._llm = None

    def is_available(self) -> bool:
        return bool(self.api_key and len(self.api_key.strip()) > 5)

    def _get_client(self, temperature: float = 0.3, **kwargs: Any) -> Any:
        from langchain_groq import ChatGroq

        ChatGroq_cls: Any = ChatGroq
        return ChatGroq_cls(
            groq_api_key=self.api_key,
            model_name=self.model_name,
            temperature=temperature,
            **kwargs,
        )

    async def generate(
        self,
        messages: list[BaseMessage],
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> LLMResult:
        if not self.is_available():
            raise RuntimeError("Groq API key not configured or invalid.")
        client = self._get_client(temperature=temperature, **kwargs)
        start_time = time.perf_counter()
        response = await client.ainvoke(messages)
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if hasattr(response, "response_metadata") and response.response_metadata:
            raw_usage = response.response_metadata.get("token_usage", {})
            token_usage["prompt_tokens"] = raw_usage.get("prompt_tokens", 0)
            token_usage["completion_tokens"] = raw_usage.get("completion_tokens", 0)
            token_usage["total_tokens"] = raw_usage.get("total_tokens", 0)
        elif hasattr(response, "usage_metadata") and response.usage_metadata:
            token_usage["prompt_tokens"] = response.usage_metadata.get("input_tokens", 0)
            token_usage["completion_tokens"] = response.usage_metadata.get("output_tokens", 0)
            token_usage["total_tokens"] = response.usage_metadata.get("total_tokens", 0)
        return LLMResult(
            content=str(response.content),
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=round(latency_ms, 2),
        )

    async def generate_structured(
        self,
        messages: list[BaseMessage],
        response_format: Any,
        temperature: float = 0.1,
        **kwargs: Any,
    ) -> LLMResult:
        if not self.is_available():
            raise RuntimeError("Groq API key not configured or invalid.")
        schema_str = json.dumps(response_format, indent=2)
        system_instruction = (
            f"You MUST respond ONLY with a valid JSON object matching this schema:\n{schema_str}\n"
            "Do NOT include markdown formatting or explanations."
        )
        augmented_messages = [SystemMessage(content=system_instruction)] + list(messages)
        client = self._get_client(
            temperature=temperature,
            model_kwargs={"response_format": {"type": "json_object"}},
            **kwargs,
        )
        start_time = time.perf_counter()
        response = await client.ainvoke(augmented_messages)
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        content = str(response.content)
        parsed_data = self._extract_json_from_text(content)
        token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if hasattr(response, "response_metadata") and response.response_metadata:
            raw_usage = response.response_metadata.get("token_usage", {})
            token_usage["prompt_tokens"] = raw_usage.get("prompt_tokens", 0)
            token_usage["completion_tokens"] = raw_usage.get("completion_tokens", 0)
            token_usage["total_tokens"] = raw_usage.get("total_tokens", 0)
        return LLMResult(
            content=content,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=round(latency_ms, 2),
            structured_data=parsed_data,
        )


# ============================================================================
# Tier 2: Google Gemini Provider (Primary Cloud Fallback)
# ============================================================================
class GeminiLLMProvider(BaseLLMProvider):
    """Google Gemini Cloud Fallback Provider using REST API."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
    ):
        self.api_key = api_key or get_settings().llm.gemini_api_key or ""
        selected_model = model_name or get_settings().llm.gemini_model or "gemini-2.5-flash"
        super().__init__(provider_name="gemini", model_name=selected_model)

    def is_available(self) -> bool:
        return bool(self.api_key and len(self.api_key.strip()) > 5)

    def _convert_messages(
        self, messages: list[BaseMessage]
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Convert LangChain messages into Gemini v1beta payload format."""
        system_instruction: str | None = None
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                system_instruction = str(msg.content) if msg.content else None
            elif isinstance(msg, HumanMessage):
                contents.append({"role": "user", "parts": [{"text": msg.content}]})
            elif isinstance(msg, AIMessage):
                contents.append({"role": "model", "parts": [{"text": msg.content}]})
            else:
                contents.append({"role": "user", "parts": [{"text": str(msg.content)}]})
        return system_instruction, contents

    async def generate(
        self,
        messages: list[BaseMessage],
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> LLMResult:
        if not self.is_available():
            raise RuntimeError("Gemini API key not configured or invalid.")
        system_instruction, contents = self._convert_messages(messages)
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        if "top_p" in kwargs:
            body["generationConfig"]["topP"] = kwargs.pop("top_p")
        if "max_tokens" in kwargs:
            body["generationConfig"]["maxOutputTokens"] = kwargs.pop("max_tokens")
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
        start_time = time.perf_counter()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(endpoint, json=body, headers={"x-goog-api-key": self.api_key})
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError(f"Gemini API returned no candidates: {data}")
        parts = candidates[0].get("content", {}).get("parts", [])
        content = "".join(part.get("text", "") for part in parts)
        usage = data.get("usageMetadata", {})
        token_usage = {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        }
        return LLMResult(
            content=content,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=round(latency_ms, 2),
        )

    async def generate_structured(
        self,
        messages: list[BaseMessage],
        response_format: dict[str, Any],
        temperature: float = 0.1,
        **kwargs: Any,
    ) -> LLMResult:
        if not self.is_available():
            raise RuntimeError("Gemini API key not configured or invalid.")
        system_instruction, contents = self._convert_messages(messages)
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        if "top_p" in kwargs:
            body["generationConfig"]["topP"] = kwargs.pop("top_p")
        if "max_tokens" in kwargs:
            body["generationConfig"]["maxOutputTokens"] = kwargs.pop("max_tokens")
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
        start_time = time.perf_counter()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(endpoint, json=body, headers={"x-goog-api-key": self.api_key})
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates", [])
        content = "".join(
            part.get("text", "") for part in candidates[0].get("content", {}).get("parts", [])
        )
        parsed_data = self._extract_json_from_text(content)
        usage = data.get("usageMetadata", {})
        token_usage = {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        }
        return LLMResult(
            content=content,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=round(latency_ms, 2),
            structured_data=parsed_data,
        )


# ============================================================================
# Tier 3: Local Hugging Face / Compact Quantized Model (<12GB VRAM Footprint)
# ============================================================================
class ExternalLocalRuntimeProvider(BaseLLMProvider):
    """OpenAI-compatible external local inference runtime; workers stay CPU-only."""

    def __init__(
        self,
        model_name: str | None = None,
        local_endpoint_url: str | None = None,
    ):
        settings = get_settings().llm
        selected_model = model_name or settings.local_llm_model
        super().__init__(provider_name="local_huggingface", model_name=selected_model)
        self.endpoint_url = (local_endpoint_url or settings.local_llm_url).rstrip("/")
        self.backend = settings.local_runtime_backend
        self.api_key = settings.local_llm_api_key
        self.structured_mode = settings.local_llm_structured_mode
        self._endpoint_available: bool | None = None

    def is_available(self) -> bool:
        if self._endpoint_available is True:
            return True
        if self.backend == "disabled" or not self.endpoint_url:
            return False
        try:
            resp = httpx.get(
                f"{self.endpoint_url}/models",
                timeout=1.0,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            self._endpoint_available = resp.status_code == 200
        except (httpx.HTTPError, OSError, ValueError) as exc:
            logger.debug("Local runtime endpoint check failed: %s", exc)
            self._endpoint_available = False
        return bool(self._endpoint_available)

    def _convert_messages_to_dict(self, messages: list[BaseMessage]) -> list[dict[str, Any]]:
        formatted = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                formatted.append({"role": "system", "content": msg.content})
            elif isinstance(msg, HumanMessage):
                formatted.append({"role": "user", "content": msg.content})
            elif isinstance(msg, AIMessage):
                formatted.append({"role": "assistant", "content": msg.content})
            else:
                formatted.append({"role": "user", "content": str(msg.content)})
        return formatted

    async def _request(
        self,
        messages: list[BaseMessage],
        temperature: float,
        response_format: Any = None,
        **kwargs: Any,
    ) -> tuple[str, dict[str, int], int]:
        if self.backend == "disabled":
            raise RuntimeError("Local inference runtime is disabled")
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._convert_messages_to_dict(messages),
            "temperature": temperature,
            "max_tokens": kwargs.pop("max_tokens", 1024),
        }
        body.update(kwargs)
        if response_format is not None:
            schema = (
                response_format.model_json_schema()
                if hasattr(response_format, "model_json_schema")
                else response_format
            )
            if self.backend == "vllm" and self.structured_mode == "guided_json":
                body["guided_json"] = schema
            elif self.structured_mode == "json_schema":
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "travel_schema",
                        "strict": True,
                        "schema": schema,
                    },
                }
            else:
                body["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=get_settings().llm.timeout_seconds) as client:
            response = await client.post(
                f"{self.endpoint_url}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            response.raise_for_status()
            data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Local runtime returned an invalid chat completion") from exc
        usage = data.get("usage", {})
        cached = int(usage.get("prompt_tokens_details", {}).get("cached_tokens", 0) or 0)
        tokens = {
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
        }
        self._endpoint_available = True
        return str(content), tokens, cached

    async def generate(
        self,
        messages: list[BaseMessage],
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> LLMResult:
        start_time = time.perf_counter()
        content, token_usage, cached = await self._request(messages, temperature, **kwargs)
        return LLMResult(
            content=content,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=round((time.perf_counter() - start_time) * 1000.0, 2),
            response_cached=cached > 0,
            prompt_cache_hit_tokens=cached,
            cache_status="prompt_prefix_hit" if cached > 0 else "miss",
            cache_scope="model_prompt_prefix" if cached > 0 else None,
        )

    async def generate_structured(
        self,
        messages: list[BaseMessage],
        response_format: dict[str, Any],
        temperature: float = 0.1,
        **kwargs: Any,
    ) -> LLMResult:
        started = time.perf_counter()
        content, tokens, cached = await self._request(
            messages, temperature, response_format, **kwargs
        )
        if hasattr(response_format, "model_validate_json"):
            model = response_format.model_validate_json(content)
            validated = model.model_dump(mode="json")
        else:
            validated = json.loads(content)
        if not isinstance(validated, dict):
            raise TypeError("Structured local runtime output must be a JSON object")
        return LLMResult(
            content=content,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=tokens,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            structured_data=validated,
            response_cached=cached > 0,
            prompt_cache_hit_tokens=cached,
            cache_status="prompt_prefix_hit" if cached > 0 else "miss",
            cache_scope="model_prompt_prefix" if cached > 0 else None,
        )


# Backwards-compatible import for existing application wiring.
LocalHuggingFaceProvider = ExternalLocalRuntimeProvider
