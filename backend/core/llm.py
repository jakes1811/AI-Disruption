"""Shared AI client: Groq when a key is set, otherwise the local Ollama model."""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from langchain_core.prompts import ChatPromptTemplate
from langchain_ollama import ChatOllama

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_OLLAMA_API_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "deepseek-r1:1.5b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 300.0
MAX_RETRIES = 3
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"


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


def _parse_response(
    content: Any,
    model: str,
    metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"Ollama returned an empty response for model '{model}'.")

    try:
        result = json.loads(content)
    except json.JSONDecodeError as exc:
        logger.warning(
            "Ollama returned malformed JSON | model=%s | done_reason=%s | "
            "prompt=%s | output=%s",
            model,
            metadata.get("done_reason") if metadata else None,
            metadata.get("prompt_eval_count") if metadata else None,
            metadata.get("eval_count") if metadata else None,
        )
        raise RuntimeError(
            f"Ollama returned malformed JSON for model '{model}': {exc.msg}"
        ) from exc

    if not isinstance(result, dict):
        raise RuntimeError("Ollama response must be a JSON object.")

    logger.info(
        "Ollama token usage | model=%s | prompt=%s | output=%s",
        model,
        metadata.get("prompt_eval_count") if metadata else None,
        metadata.get("eval_count") if metadata else None,
    )
    return result


def _groq_keys() -> list[str]:
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=True)
    names = ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_FALLBACK_2")
    return [key for key in (os.getenv(name, "").strip() for name in names) if key]


def _groq_chat(prompt: str, max_completion_tokens: int, as_json: bool = False) -> str:
    """Call Groq, trying each configured key in order until one works."""
    model = os.getenv("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_completion_tokens": max_completion_tokens,
        "reasoning_effort": "low",
    }
    if as_json:
        payload["response_format"] = {"type": "json_object"}
    keys = _groq_keys()
    for position, key in enumerate(keys, start=1):
        try:
            response = httpx.post(
                GROQ_API_URL,
                headers={"Authorization": f"Bearer {key}"},
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # Rate limits, a revoked key, or an outage: try the next key if there is one.
            if position == len(keys):
                raise
            logger.warning("Groq key %s failed (%s); trying the next key.", position, exc)
            continue
        body = response.json()
        logger.info(
            "Groq token usage | model=%s | key=%s | output=%s",
            model,
            position,
            body.get("usage", {}).get("completion_tokens"),
        )
        return body["choices"][0]["message"].get("content") or ""
    raise RuntimeError("No Groq API key is configured.")


def generate_json(
    prompt: str,
    response_schema: Optional[dict[str, Any]] = None,
    max_completion_tokens: int = 1024,
) -> dict[str, Any]:
    """Generate and parse a JSON object, using Groq when a key is set and Ollama otherwise."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("The prompt must be a non-empty string.")
    if max_completion_tokens <= 0:
        raise ValueError("max_completion_tokens must be greater than zero.")

    if _groq_keys():
        schema = f"\nReturn JSON matching: {json.dumps(response_schema)}" if response_schema else ""
        return _parse_response(
            _groq_chat(f"{prompt}{schema}\nReply with JSON only.", max_completion_tokens, True),
            "groq",
        )

    api_url, model, timeout = _get_ollama_config()
    prompt_template = ChatPromptTemplate.from_messages([("human", "{prompt}")])
    chat_model = ChatOllama(
        model=model,
        base_url=api_url,
        temperature=0,
        num_predict=max_completion_tokens,
        format=response_schema if response_schema is not None else "json",
        reasoning=True,
        client_kwargs={"timeout": timeout},
    )
    chain = prompt_template | chat_model

    last_error: Optional[Exception] = None
    for attempt in range(MAX_RETRIES):
        try:
            logger.info(
                "Sending Ollama request | model=%s | attempt=%s/%s",
                model,
                attempt + 1,
                MAX_RETRIES,
            )
            request_started = time.perf_counter()
            response = chain.invoke({"prompt": prompt})
            result = _parse_response(
                response.content,
                model,
                response.response_metadata,
            )
            logger.info(
                "Ollama response generated successfully | model=%s | attempt=%s/%s | duration=%.2fs",
                model,
                attempt + 1,
                MAX_RETRIES,
                time.perf_counter() - request_started,
            )
            return result

        except httpx.TransportError as exc:
            last_error = exc
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code not in {429, 500, 502, 503, 504}:
                raise
            last_error = exc

        if attempt == MAX_RETRIES - 1:
            break

        delay = 2 ** attempt
        logger.warning(
            "Temporary Ollama failure | model=%s | attempt=%s/%s | duration=%.2fs | "
            "retrying in %s seconds | error=%s",
            model,
            attempt + 1,
            MAX_RETRIES,
            time.perf_counter() - request_started,
            delay,
            last_error,
        )
        time.sleep(delay)

    raise RuntimeError(
        f"Ollama request failed using model '{model}' after "
        f"{MAX_RETRIES} attempts: {last_error}"
    ) from last_error


def generate_text(prompt: str, max_completion_tokens: int = 512) -> str:
    """Generate plain text in one attempt; a reply cut off by the token limit is returned as is.

    Uses Groq when GROQ_API_KEY is set, otherwise the local Ollama model.
    """
    if _groq_keys():
        return _groq_chat(prompt, max_completion_tokens)

    api_url, model, timeout = _get_ollama_config()
    response = ChatOllama(
        model=model,
        base_url=api_url,
        temperature=0,
        num_predict=max_completion_tokens,
        reasoning=True,
        client_kwargs={"timeout": timeout},
    ).invoke(prompt)
    logger.info(
        "Ollama token usage | model=%s | output=%s",
        model,
        response.response_metadata.get("eval_count"),
    )
    return response.content if isinstance(response.content, str) else ""
