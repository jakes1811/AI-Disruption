"""Shared Ollama JSON generation client with response validation and retries."""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_OLLAMA_API_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "deepseek-r1:1.5b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 120.0
MAX_RETRIES = 3


def _get_ollama_config() -> tuple[str, str, float]:
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=True)

    api_url = os.getenv("OLLAMA_API_URL", DEFAULT_OLLAMA_API_URL).strip().rstrip("/")
    model = os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL).strip()
    timeout_value = os.getenv(
        "OLLAMA_TIMEOUT_SECONDS",
        str(DEFAULT_OLLAMA_TIMEOUT_SECONDS),
    ).strip()

    parsed_url = urlsplit(api_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise RuntimeError("OLLAMA_API_URL must be an absolute HTTP or HTTPS URL.")
    if not model:
        raise RuntimeError("OLLAMA_MODEL is empty.")

    try:
        timeout = float(timeout_value)
    except ValueError as exc:
        raise RuntimeError("OLLAMA_TIMEOUT_SECONDS must be a positive number.") from exc
    if timeout <= 0:
        raise RuntimeError("OLLAMA_TIMEOUT_SECONDS must be a positive number.")

    return api_url, model, timeout


def _parse_response(payload: Any, model: str) -> dict[str, Any]:
    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"Ollama returned an empty response for model '{model}'.")

    try:
        result = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Ollama returned malformed JSON for model '{model}': {exc.msg}"
        ) from exc

    if not isinstance(result, dict):
        raise RuntimeError("Ollama response must be a JSON object.")

    logger.info(
        "Ollama token usage | model=%s | prompt=%s | output=%s",
        model,
        payload.get("prompt_eval_count"),
        payload.get("eval_count"),
    )
    return result


def generate_json(
    prompt: str,
    response_schema: Optional[dict[str, Any]] = None,
    max_completion_tokens: int = 1024,
) -> dict[str, Any]:
    """Generate and parse a JSON object from Ollama."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("The prompt must be a non-empty string.")
    if max_completion_tokens <= 0:
        raise ValueError("max_completion_tokens must be greater than zero.")

    api_url, model, timeout = _get_ollama_config()
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "format": response_schema if response_schema is not None else "json",
        "options": {
            "temperature": 0,
            "num_predict": max_completion_tokens,
        },
    }

    last_error: Optional[Exception] = None
    for attempt in range(MAX_RETRIES):
        try:
            logger.info(
                "Sending Ollama request | model=%s | attempt=%s/%s",
                model,
                attempt + 1,
                MAX_RETRIES,
            )
            response = httpx.post(
                f"{api_url}/api/chat",
                json=payload,
                timeout=timeout,
            )
            if response.status_code >= 400:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = {}
                detail = (
                    error_payload.get("error")
                    if isinstance(error_payload, dict)
                    else None
                )
                if not detail:
                    detail = response.text or response.reason_phrase
                error = RuntimeError(
                    f"Ollama returned HTTP {response.status_code}: {detail}"
                )
                if response.status_code not in {429, 500, 502, 503, 504}:
                    raise error
                raise _RetryableOllamaError(str(error), response.status_code)

            try:
                response_payload = response.json()
            except ValueError as exc:
                raise RuntimeError("Ollama returned an invalid response body.") from exc
            result = _parse_response(response_payload, model)
            logger.info("Ollama response generated successfully | model=%s", model)
            return result

        except _RetryableOllamaError as exc:
            last_error = exc
        except httpx.TransportError as exc:
            last_error = exc
        except Exception:
            raise

        if attempt == MAX_RETRIES - 1:
            break

        delay = 2 ** attempt
        logger.warning(
            "Temporary Ollama failure | model=%s | retrying in %s seconds | error=%s",
            model,
            delay,
            last_error,
        )
        time.sleep(delay)

    raise RuntimeError(
        f"Ollama request failed using model '{model}' after "
        f"{MAX_RETRIES} attempts: {last_error}"
    ) from last_error


class _RetryableOllamaError(RuntimeError):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code
