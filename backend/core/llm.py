"""Shared Google Gemini JSON generation client with validation, backoff retries, and fallback."""

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_PRIMARY_MODEL = "gemini-3.8-flash"
DEFAULT_FALLBACK_MODEL = ""
REQUEST_TIMEOUT_MS = 40_000
MAX_RETRIES_PER_MODEL = 3
MODEL_CACHE_TTL_SECS = 300

_VALIDATED_MODELS_CACHE: dict[str, tuple[float, set[str]]] = {}


def _normalize_model_name(model: str) -> str:
    return model.strip().removeprefix("models/")


def _redact_secret(text: str, api_key: str) -> str:
    if api_key and api_key in text:
        return text.replace(api_key, "***")
    return text


def _get_gemini_config() -> tuple[genai.Client, list[str], str]:
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=True)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    primary_model = _normalize_model_name(
        os.getenv("GEMINI_MODEL", DEFAULT_PRIMARY_MODEL)
    )
    fallback_model = _normalize_model_name(
        os.getenv("GEMINI_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL)
    )

    if not api_key or api_key == "your_gemini_api_key":
        raise RuntimeError("GEMINI_API_KEY is missing or unconfigured in .env.")

    if not primary_model:
        raise RuntimeError("GEMINI_MODEL is empty.")

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
    )

    models = [primary_model]
    if fallback_model and fallback_model != primary_model:
        models.append(fallback_model)

    return client, models, api_key


def _extract_status_code(exc: Exception) -> Optional[int]:
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    match = re.search(r"\b(400|401|403|404|422|429|500|502|503|504)\b", str(exc))
    return int(match.group(1)) if match else None


def _is_daily_quota_exhausted(exc: Exception) -> bool:
    message = str(exc).lower()
    return (
        "per day" in message
        or "generaterequestsperday" in message
        or "free_tier_requests" in message and "day" in message
    )


def _is_permanent_auth_or_request_error(exc: Exception) -> bool:
    code = _extract_status_code(exc)
    if code in {400, 401, 403, 422}:
        return True
    message = str(exc).lower()
    permanent_terms = (
        "api key not valid",
        "api_key_invalid",
        "invalid api key",
        "permission denied",
        "invalid argument",
    )
    return any(term in message for term in permanent_terms)


def _is_unavailable_model_error(exc: Exception) -> bool:
    code = _extract_status_code(exc)
    if code == 404:
        return True
    message = str(exc).lower()
    return (
        "not_found" in message
        or "no longer available" in message
        or "not supported for generatecontent" in message
    )


def _is_retryable_error(exc: Exception) -> bool:
    if _is_permanent_auth_or_request_error(exc) or _is_unavailable_model_error(exc):
        return False
    if _is_daily_quota_exhausted(exc):
        return False

    code = _extract_status_code(exc)
    if code in {429, 500, 502, 503, 504}:
        return True

    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True

    message = str(exc).lower()
    retryable_terms = (
        "429",
        "500",
        "502",
        "503",
        "504",
        "resource exhausted",
        "temporarily unavailable",
        "internal server error",
        "deadline exceeded",
        "service unavailable",
        "timed out",
        "timeout",
    )
    return any(term in message for term in retryable_terms)


def _should_try_fallback(exc: Exception) -> bool:
    if _is_permanent_auth_or_request_error(exc):
        return False
    if isinstance(exc, ValueError):
        return False
    return (
        _is_retryable_error(exc)
        or _is_daily_quota_exhausted(exc)
        or _is_unavailable_model_error(exc)
    )


def _get_available_generate_models(client: Any, api_key: str) -> Optional[set[str]]:
    cache_key = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    cached = _VALIDATED_MODELS_CACHE.get(cache_key)
    if cached and (now - cached[0] < MODEL_CACHE_TTL_SECS):
        return cached[1]

    list_fn = getattr(getattr(client, "models", None), "list", None)
    if list_fn is None:
        return None

    try:
        listed = list_fn()
        items = list(listed)
    except TypeError:
        # Unconfigured mock objects in unit tests are not iterable.
        return None
    except Exception as exc:
        if _is_permanent_auth_or_request_error(exc):
            raise RuntimeError(_redact_secret(str(exc), api_key)) from exc
        logger.warning(
            "Unable to validate Gemini models via list API; proceeding to direct call: %s",
            _redact_secret(str(exc), api_key),
        )
        return None

    available: set[str] = set()
    for item in items:
        name = getattr(item, "name", None)
        if not isinstance(name, str) or not name.strip():
            continue
        actions = getattr(item, "supported_actions", None)
        if isinstance(actions, (list, tuple, set)) and "generateContent" not in actions:
            continue
        available.add(_normalize_model_name(name))

    if available:
        _VALIDATED_MODELS_CACHE[cache_key] = (now, available)
        return available
    return None


def _parse_json_response(response: Any, model: str) -> dict[str, Any]:
    content = getattr(response, "text", None)
    finish_reason = None
    candidates = getattr(response, "candidates", None)
    if isinstance(candidates, (list, tuple)) and candidates:
        finish_reason = getattr(candidates[0], "finish_reason", None)

    if not isinstance(content, str) or not content.strip():
        reason_note = f" (finish_reason={finish_reason})" if finish_reason else ""
        raise ValueError(f"Gemini returned an empty response{reason_note}.")

    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        reason_note = f" (finish_reason={finish_reason})" if finish_reason else ""
        raise ValueError(
            f"Gemini returned malformed JSON from {model}{reason_note}: {exc.msg}"
        ) from exc

    if not isinstance(result, dict):
        raise ValueError("Gemini response must be a JSON object.")

    usage = getattr(response, "usage_metadata", None)
    if usage is not None:
        logger.info(
            "Gemini token usage | model=%s | prompt=%s | output=%s | thoughts=%s | total=%s",
            model,
            getattr(usage, "prompt_token_count", None),
            getattr(usage, "candidates_token_count", None),
            getattr(usage, "thoughts_token_count", None),
            getattr(usage, "total_token_count", None),
        )

    return result


def _generate_with_model(
    client: Any,
    model: str,
    prompt: str,
    config: types.GenerateContentConfig,
    api_key: str = "",
) -> dict[str, Any]:
    last_error: Optional[Exception] = None

    for attempt in range(MAX_RETRIES_PER_MODEL):
        try:
            logger.info(
                "Sending Gemini request | model=%s | attempt=%s/%s",
                model,
                attempt + 1,
                MAX_RETRIES_PER_MODEL,
            )

            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            result = _parse_json_response(response, model)

            logger.info("Gemini response generated successfully | model=%s", model)
            return result

        except Exception as exc:
            last_error = exc

            if not _is_retryable_error(exc) or attempt == MAX_RETRIES_PER_MODEL - 1:
                break

            delay = 2 ** attempt
            logger.warning(
                "Temporary Gemini failure | model=%s | retrying in %s seconds | error=%s",
                model,
                delay,
                _redact_secret(str(exc), api_key),
            )
            time.sleep(delay)

    assert last_error is not None
    raise last_error


def validate_configured_models(probe_generate: bool = False) -> dict[str, Any]:
    """Validate configured primary and fallback Gemini models and optionally test generateContent."""
    client, models, api_key = _get_gemini_config()
    available = _get_available_generate_models(client, api_key)
    status: dict[str, Any] = {
        "primary_model": models[0],
        "fallback_model": models[1] if len(models) > 1 else None,
        "models": {},
    }

    for model in models:
        in_listing = available is None or model in available
        entry: dict[str, Any] = {"listed_for_generate_content": in_listing}
        if probe_generate and in_listing:
            try:
                probe_config = types.GenerateContentConfig(
                    temperature=0,
                    max_output_tokens=256,
                    response_mime_type="application/json",
                )
                result = _generate_with_model(
                    client,
                    model,
                    'Return exactly this JSON object: {"status":"ok"}',
                    probe_config,
                    api_key=api_key,
                )
                entry["generate_ok"] = result == {"status": "ok"}
            except Exception as exc:
                entry["generate_ok"] = False
                entry["error"] = _redact_secret(str(exc), api_key)
        status["models"][model] = entry

    return status


def generate_json(
    prompt: str,
    response_schema: Optional[dict[str, Any]] = None,
    max_completion_tokens: int = 1024,
) -> dict[str, Any]:
    """Generate and parse a JSON object from Gemini with retry and fallback model support."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("The prompt must be a non-empty string.")

    if max_completion_tokens <= 0:
        raise ValueError("max_completion_tokens must be greater than zero.")

    client, models, api_key = _get_gemini_config()
    available_models = _get_available_generate_models(client, api_key)

    config_args: dict[str, Any] = {
        "temperature": 0,
        "max_output_tokens": max_completion_tokens,
        "response_mime_type": "application/json",
    }
    if response_schema is not None:
        config_args["response_json_schema"] = response_schema

    config = types.GenerateContentConfig(**config_args)

    errors: list[str] = []
    for index, model in enumerate(models):
        if available_models is not None and model not in available_models:
            msg = f"Model '{model}' is not listed as supporting generateContent."
            errors.append(f"{model}: {msg}")
            logger.error("Gemini model validation failed | model=%s | %s", model, msg)
            continue

        try:
            return _generate_with_model(
                client,
                model,
                prompt,
                config,
                api_key=api_key,
            )
        except Exception as exc:
            safe_err = _redact_secret(str(exc), api_key)
            errors.append(f"{model}: {safe_err}")
            logger.error("Gemini model failed | model=%s | error=%s", model, safe_err)

            if not _should_try_fallback(exc) or index == len(models) - 1:
                break

            logger.warning("Primary model unavailable. Trying next configured model.")

    raise RuntimeError("All configured Gemini models failed. " + " | ".join(errors))
