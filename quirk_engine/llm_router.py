"""
quirk_engine â€” LiteLLM Router Adapter
======================================
Structured LLM completion and extraction using litellm.
Complies with AI Financial Analysis Universal Router definitions:
- Default Gemini: gemini/gemini-2.5-flash (with fallbacks: gemini-2.5-flash, gemini-1.5-flash, gemini-2.5-flash-lite)
- OpenAI, Anthropic, Groq, Hugging Face, OpenRouter support.
- Zero secret logging â€” transient BYOK API keys are passed purely in-memory.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel

# LiteLLM is lazy-loaded inside _get_litellm() so Django URL/worker startup
# never pays the synchronous litellm import cost or triggers network telemetry.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_LOG", "ERROR")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

_LITELLM_MOD = None


def _get_litellm():
    """Lazily import and configure litellm on first actual LLM invocation."""
    global _LITELLM_MOD
    if _LITELLM_MOD is None:
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        os.environ.setdefault("LITELLM_LOG", "ERROR")
        os.environ.setdefault("OTEL_SDK_DISABLED", "true")
        import litellm

        litellm.suppress_debug_info = True
        litellm.drop_params = True
        litellm.telemetry = False
        _LITELLM_MOD = litellm
    return _LITELLM_MOD

logger = logging.getLogger(__name__)

DEFAULT_MODEL: str = os.environ.get("GEMINI_MODEL", "gemini/gemini-3.5-flash-lite")
GEMINI_FALLBACK_MODELS: list[str] = [
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.1-flash-lite",
    "gemini/gemini-2.5-flash",
    "gemini/gemini-1.5-flash",
]

OPENAI_FALLBACK_MODELS: list[str] = [
    "gpt-4o",
    "gpt-4o-mini",
    "chatgpt-4o-latest",
]

ANTHROPIC_FALLBACK_MODELS: list[str] = [
    "anthropic/claude-3-5-sonnet-20241022",
    "anthropic/claude-3-5-haiku-20241022",
]

GROQ_FALLBACK_MODELS: list[str] = [
    "groq/llama-3.3-70b-versatile",
]

HUGGINGFACE_FALLBACK_MODELS: list[str] = [
    "huggingface/Qwen/Qwen2.5-72B-Instruct",
    "huggingface/meta-llama/Llama-3.3-70B-Instruct",
]

OPENROUTER_FALLBACK_MODELS: list[str] = [
    "openrouter/openrouter/free",
    "openrouter/deepseek/deepseek-chat",
    "openrouter/meta-llama/llama-3.3-70b-instruct",
]

REQUEST_TIMEOUT: int = 120
MAX_RETRIES: int = 1


class LLMRoutingError(Exception):
    """Raised when communication with the LLM API provider fails."""
    def __init__(self, message: str, status_code: int = 502):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class LLMParseError(Exception):
    """Raised when the LLM returns invalid JSON or fails Pydantic schema validation."""
    def __init__(self, message: str, raw_response: str = ""):
        self.message = message
        self.raw_response = raw_response
        super().__init__(message)


def _resolve_model(api_key: str, requested_model: Optional[str] = None, provider: Optional[str] = None) -> str:
    """Resolve model based on user request, provider, or key format."""
    if requested_model and requested_model.strip():
        m = requested_model.strip()
        if provider and "/" not in m and not m.startswith("gpt-"):
            return f"{provider.lower()}/{m}"
        return m

    key = (
        api_key
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("GROQ_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("HUGGINGFACE_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    ).strip()

    if provider:
        p = provider.lower().strip()
        if p in ("google", "gemini"):
            return "gemini/gemini-3.5-flash-lite"
        elif p == "openai":
            return "gpt-4o"
        elif p == "anthropic":
            return "anthropic/claude-3-5-sonnet-20241022"
        elif p == "groq":
            return "groq/llama-3.3-70b-versatile"
        elif p in ("huggingface", "hf"):
            return "huggingface/Qwen/Qwen2.5-72B-Instruct"
        elif p in ("openrouter", "or"):
            return "openrouter/meta-llama/llama-3.3-70b-instruct"

    if key.startswith("gsk_"):
        return "groq/llama-3.3-70b-versatile"
    if key.startswith("hf_"):
        return "huggingface/Qwen/Qwen2.5-72B-Instruct"
    if key.startswith("sk-or-"):
        return "openrouter/meta-llama/llama-3.3-70b-instruct:free"
    if key.startswith("sk-ant-"):
        return "anthropic/claude-3-5-sonnet-20241022"
    if key.startswith("sk-"):
        return "gpt-4o"
    return DEFAULT_MODEL


def _build_api_key_kwargs(model: str, api_key: str) -> dict[str, Any]:
    resolved_key = (
        api_key
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("GROQ_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("HUGGINGFACE_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    ).strip()
    if resolved_key:
        return {"api_key": resolved_key}
    return {}


def _extract_json_from_response(response: Any) -> str:
    if not response or not getattr(response, "choices", None):
        return ""
    choice = response.choices[0]
    msg = getattr(choice, "message", None)
    content = (getattr(msg, "content", None) or "").strip()
    if not content:
        return ""

    # Strip markdown code blocks
    if content.startswith("```"):
        lines = content.split("\n")
        content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    # Isolate outermost JSON object bounds
    first_brace = content.find("{")
    last_brace = content.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        content = content[first_brace : last_brace + 1]

    return content.strip()


def analyse_document(
    extracted_text: str,
    system_prompt: str,
    schema_class: Type[BaseModel],
    api_key: str,
    model: str | None = None,
    extra_instructions: str | None = None,
    temperature: float = 0.0,
    max_tokens: int = 4000,
    warnings_out: Optional[List[str]] = None,
    call_name: str | None = None,
    run_dir: Any = None,
    extra_body: Optional[dict] = None,
    provider: Optional[str] = None,
    return_meta: bool = False,
    reasoning_effort: Optional[str] = None,
) -> Any:
    call_tag = call_name or schema_class.__name__
    resolved_model = _resolve_model(api_key, requested_model=model, provider=provider)
    effective_api_key = (
        api_key
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("GROQ_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("HUGGINGFACE_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    ).strip()

    if not effective_api_key and not resolved_model.startswith("ollama/"):
        raise LLMRoutingError(
            f"Call '{call_tag}' failed: Missing API key. Please pass X-LLM-Key header or configure your API key in AI Settings.",
            status_code=401,
        )

    full_system_prompt = system_prompt
    if extra_instructions:
        full_system_prompt += f"\n\n### USER CUSTOM INSTRUCTIONS:\n{extra_instructions}"

    schema_json = json.dumps(schema_class.model_json_schema(), indent=2)
    full_system_prompt += f"\n\n### REQUIRED JSON OUTPUT SCHEMA:\n```json\n{schema_json}\n```"

    models_to_try = [resolved_model]
    if resolved_model.startswith("gemini"):
        for fallback in GEMINI_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)
    elif "gpt" in resolved_model:
        for fallback in OPENAI_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)
    elif "claude" in resolved_model or "anthropic" in resolved_model:
        for fallback in ANTHROPIC_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)
    elif "groq" in resolved_model:
        for fallback in GROQ_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)
    elif "huggingface" in resolved_model:
        for fallback in HUGGINGFACE_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)
    elif "openrouter" in resolved_model:
        for fallback in OPENROUTER_FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)

    validated: Any = None
    was_repaired = False
    last_error: Exception | None = None
    litellm_mod = _get_litellm()

    for candidate_model in models_to_try:
        api_key_kwargs = _build_api_key_kwargs(candidate_model, effective_api_key)
        try:
            call_kwargs = dict(
                model=candidate_model,
                messages=[
                    {"role": "system", "content": full_system_prompt},
                    {"role": "user", "content": extracted_text},
                ],
                response_format={"type": "json_object"},
                max_tokens=max_tokens,
                temperature=temperature,
                timeout=REQUEST_TIMEOUT,
                num_retries=MAX_RETRIES,
                **api_key_kwargs,
            )
            if extra_body:
                call_kwargs["extra_body"] = extra_body
            if reasoning_effort is not None:
                call_kwargs["reasoning_effort"] = reasoning_effort

            response = litellm_mod.completion(**call_kwargs)
            raw_json = _extract_json_from_response(response)
            if not raw_json or not raw_json.strip():
                raise LLMRoutingError(
                    f"Empty response returned by {candidate_model} for {call_tag}",
                    status_code=503,
                )

            candidate_repaired = False
            try:
                parsed_data = json.loads(raw_json)
            except Exception as exc:
                logger.warning("Standard json.loads failed for %s (%s): %s. Attempting repair with json_repair...", call_tag, candidate_model, exc)
                try:
                    import json_repair
                    parsed_data = json_repair.loads(raw_json)
                    candidate_repaired = True
                    logger.info("Successfully recovered JSON for %s using json_repair", call_tag)
                except Exception as repair_exc:
                    logger.error("json_repair also failed for %s: %s", call_tag, repair_exc)
                    raise LLMParseError(f"Call '{call_tag}' failed: Invalid JSON returned: {exc}", raw_response=raw_json) from repair_exc

            if isinstance(parsed_data, list) and len(parsed_data) == 1 and isinstance(parsed_data[0], dict):
                parsed_data = parsed_data[0]
            if not isinstance(parsed_data, dict) or not parsed_data:
                raise LLMRoutingError(
                    f"Expected non-empty JSON object from {candidate_model} for {call_tag}, got {type(parsed_data).__name__}",
                    status_code=503,
                )

            # Handle case where model wraps response in key matching schema name or data/result
            if hasattr(schema_class, "model_fields"):
                target_fields = set(schema_class.model_fields.keys())
                if not target_fields.intersection(parsed_data.keys()):
                    for wrapper_key in ["data", "result", "analysis", schema_class.__name__, schema_class.__name__.lower()]:
                        if wrapper_key in parsed_data and isinstance(parsed_data[wrapper_key], dict):
                            if target_fields.intersection(parsed_data[wrapper_key].keys()):
                                parsed_data = parsed_data[wrapper_key]
                                break

            validated = schema_class.model_validate(parsed_data)
            was_repaired = candidate_repaired
            break
        except litellm_mod.AuthenticationError as exc:
            raise LLMRoutingError(
                f"Call '{call_tag}' failed: Authentication failed for {candidate_model}. ({exc})",
                status_code=401,
            ) from exc
        except Exception as exc:
            logger.warning("LLM call attempt failed on %s for %s: %s", candidate_model, call_tag, exc)
            last_error = exc
            continue

    if validated is None:
        raise LLMRoutingError(
            f"Call '{call_tag}' failed: All candidate models failed. Last error: {last_error}",
            status_code=503,
        )

    try:
        object.__setattr__(validated, "_json_repaired", was_repaired)
    except Exception:
        pass

    if return_meta:
        return validated, {"json_repaired": was_repaired}
    return validated
