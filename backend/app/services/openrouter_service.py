import email.utils
import logging
import os
import random
import re
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

try:
    from openai import OpenAI, OpenAIError
except ImportError:
    OpenAI = None
    OPENAI_ERROR_TYPES = ()
else:
    OPENAI_ERROR_TYPES = (OpenAIError,)


logger = logging.getLogger("codeforge.ai")
last_successful_provider = ContextVar("last_successful_provider", default=None)
load_dotenv()

DEFAULT_AI_PROVIDER = "openrouter"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_OPENROUTER_MODEL = "baidu/ernie-5.5-flash-preview:free"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
MAX_AI_OUTPUT_TOKENS = 24_000
MAX_RATE_LIMIT_RETRIES = 2
RATE_LIMIT_BASE_DELAY_SECONDS = 1.0
RATE_LIMIT_MAX_DELAY_SECONDS = 30.0


def resolve_provider_selection(environ=None):
    source = os.environ if environ is None else environ
    provider = str(source.get("AI_PROVIDER", DEFAULT_AI_PROVIDER)).strip().lower()
    if not provider:
        provider = DEFAULT_AI_PROVIDER
    if provider == "groq":
        model = str(source.get("GROQ_MODEL", DEFAULT_GROQ_MODEL)).strip()
        return provider, model, GROQ_BASE_URL
    if provider == "openrouter":
        model = str(source.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL)).strip()
        return provider, model, OPENROUTER_BASE_URL
    return provider, "", None


AI_PROVIDER, MODEL_NAME, _PRIMARY_BASE_URL = resolve_provider_selection()
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
API_KEY = OPENROUTER_API_KEY
GROQ_MODEL = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip()
OPENROUTER_MODEL = os.getenv(
    "OPENROUTER_MODEL",
    DEFAULT_OPENROUTER_MODEL,
).strip()


def configured_token_budget(environment_name: str, default: int) -> int:
    raw_value = os.getenv(environment_name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{environment_name} must be an integer.") from error
    if not 1 <= value <= MAX_AI_OUTPUT_TOKENS:
        raise ValueError(
            f"{environment_name} must be between 1 and {MAX_AI_OUTPUT_TOKENS}."
        )
    return value


CANDIDATE_MAX_TOKENS = configured_token_budget(
    "CODEFORGE_AI_CANDIDATE_MAX_TOKENS",
    18_000,
)
TASK_PACKAGE_MAX_TOKENS = configured_token_budget(
    "CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS",
    18_000,
)


class AIProviderError(RuntimeError):
    status_code = 502

    def __init__(self, message: str, error_code: str):
        super().__init__(message)
        self.error_code = error_code


class AIProviderConfigurationError(AIProviderError):
    status_code = 503


class OpenRouterError(AIProviderError):
    pass


class OpenRouterConfigurationError(OpenRouterError):
    status_code = 503


class OpenRouterResponseError(OpenRouterError):
    pass


class OpenRouterProviderError(OpenRouterError):
    pass


class GroqConfigurationError(AIProviderConfigurationError):
    pass


class GroqProviderError(AIProviderError):
    pass


def _create_client(api_key, base_url):
    if not api_key or OpenAI is None:
        return None
    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=60.0,
        max_retries=0,
    )


groq_client = _create_client(GROQ_API_KEY, GROQ_BASE_URL)
openrouter_client = _create_client(OPENROUTER_API_KEY, OPENROUTER_BASE_URL)
client = {
    "groq": groq_client,
    "openrouter": openrouter_client,
}.get(AI_PROVIDER)


def require_ai_provider_client(provider=None):
    provider = AI_PROVIDER if provider is None else provider
    if provider not in {"groq", "openrouter"}:
        raise AIProviderConfigurationError(
            "AI_PROVIDER must be either 'groq' or 'openrouter'.",
            "ai_provider_invalid",
        )
    if OpenAI is None:
        raise AIProviderConfigurationError(
            "The OpenAI-compatible SDK is missing from this backend environment. "
            "Install backend\\requirements.txt with the backend virtual environment.",
            "openai_sdk_missing",
        )

    if provider == "groq":
        if not GROQ_API_KEY or not GROQ_API_KEY.strip():
            raise GroqConfigurationError(
                "GROQ_API_KEY is not configured in the backend environment.",
                "groq_key_missing",
            )
        if not GROQ_MODEL:
            raise GroqConfigurationError(
                "GROQ_MODEL must contain a model identifier.",
                "groq_model_missing",
            )
        if provider == AI_PROVIDER and client is not None:
            return client
        if groq_client is None:
            raise GroqConfigurationError(
                "The Groq client could not be initialized. Check the backend "
                "environment configuration and restart the API.",
                "groq_client_unavailable",
            )
        return groq_client

    if not API_KEY or not API_KEY.strip():
        raise OpenRouterConfigurationError(
            "OPENROUTER_API_KEY is not configured in the backend environment.",
            "openrouter_key_missing",
        )
    if not OPENROUTER_MODEL:
        raise OpenRouterConfigurationError(
            "OPENROUTER_MODEL must contain a model identifier.",
            "openrouter_model_missing",
        )
    return require_openrouter_client(
        client if provider == AI_PROVIDER and client is not None else None
    )


def require_openrouter_client(client_override=None):
    if client_override is not None:
        return client_override
    if OpenAI is None:
        raise OpenRouterConfigurationError(
            "The OpenAI SDK is missing from this backend environment. "
            "Activate the backend virtual environment and install "
            "backend\\requirements.txt with that environment's Python.",
            "openai_sdk_missing",
        )
    if not API_KEY or not API_KEY.strip():
        raise OpenRouterConfigurationError(
            "OPENROUTER_API_KEY is not configured in the backend environment.",
            "openrouter_key_missing",
        )
    if openrouter_client is None:
        raise OpenRouterConfigurationError(
            "The OpenRouter client could not be initialized. Check the backend "
            "environment configuration and restart the API.",
            "openrouter_client_unavailable",
        )
    if not OPENROUTER_MODEL:
        raise OpenRouterConfigurationError(
            "OPENROUTER_MODEL must contain a model identifier.",
            "openrouter_model_missing",
        )
    return openrouter_client


def _usage_value(usage, name):
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


def _provider_error_metadata(error):
    body = getattr(error, "body", None)
    if not isinstance(body, dict):
        return {}
    error_body = body.get("error", body)
    if not isinstance(error_body, dict):
        return {}
    metadata = error_body.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _response_headers(error):
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    return headers if hasattr(headers, "get") else {}


def _header_value(headers, name):
    value = headers.get(name)
    if value is not None:
        return value
    try:
        return next(
            value
            for key, value in headers.items()
            if str(key).lower() == name
        )
    except (AttributeError, StopIteration):
        return None


def _retry_after_seconds(error):
    headers = _response_headers(error)
    retry_after = _header_value(headers, "retry-after")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except (TypeError, ValueError):
            try:
                retry_time = email.utils.parsedate_to_datetime(str(retry_after))
                if retry_time.tzinfo is None:
                    retry_time = retry_time.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_time - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass

    reset_at = _header_value(headers, "x-ratelimit-reset")
    if reset_at is None:
        return None
    try:
        numeric_reset = float(reset_at)
    except (TypeError, ValueError):
        try:
            reset_time = datetime.fromisoformat(
                str(reset_at).replace("Z", "+00:00"),
            )
            if reset_time.tzinfo is None:
                reset_time = reset_time.replace(tzinfo=timezone.utc)
            return max(0.0, (reset_time - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None

    if numeric_reset >= 1_000_000_000_000:
        numeric_reset /= 1000
    if numeric_reset >= 1_000_000_000:
        return max(0.0, numeric_reset - time.time())
    return max(0.0, numeric_reset)


def _transient_inflight_budget(error, status_code):
    return (
        status_code == 402
        and _provider_error_metadata(error).get("limit_source")
        == "openrouter_in_flight_budget"
    )


def _provider_failure(error, status_code, *, provider="openrouter", retry_after=None):
    metadata = _provider_error_metadata(error)
    limit_source = metadata.get("limit_source")
    reason = metadata.get("reason")
    upstream_code = metadata.get("provider_code")
    if not isinstance(upstream_code, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,64}",
        upstream_code,
    ):
        upstream_code = None
    timeout_error = (
        isinstance(error, TimeoutError)
        or type(error).__name__ in {"APITimeoutError", "TimeoutException"}
    )

    if timeout_error:
        message = f"The {provider.title()} request timed out."
        error_code = f"{provider}_timeout"
    elif status_code in {401, 403} and limit_source not in {
        "openrouter_guardrail_budget",
        "openrouter_workspace_budget",
        "openrouter_key_limit",
    }:
        message = (
            f"{provider.title()} rejected the configured credentials or model "
            "access. Check the backend key and provider access without sharing "
            "the key."
        )
        error_code = f"{provider}_authentication_failed"
    elif status_code == 403 or limit_source in {
        "openrouter_guardrail_budget",
        "openrouter_workspace_budget",
        "openrouter_key_limit",
    }:
        message = f"An {provider.title()} account or workspace budget has been reached."
        reset_at = metadata.get("resets_at")
        if isinstance(reset_at, str) and reset_at:
            message += f" The reported reset is {reset_at}."
        error_code = f"{provider}_budget_exhausted"
    elif status_code == 402 and reason == "weight_exceeds_budget":
        message = (
            "The OpenRouter request is larger than the available spending budget. "
            "Reduce the prompt or output limit, or review the account budget."
        )
        error_code = "openrouter_request_exceeds_budget"
    elif status_code == 402 and (
        reason == "in_flight_budget_exhausted"
        or limit_source == "openrouter_in_flight_budget"
    ):
        message = "OpenRouter's in-flight request budget is temporarily full."
        error_code = "openrouter_inflight_budget"
    elif status_code == 402:
        message = (
            f"{provider.title()} reports insufficient credits or an exhausted "
            "account limit."
        )
        error_code = f"{provider}_insufficient_credits"
    elif status_code == 429 and upstream_code:
        message = (
            f"{provider.title()} upstream rate-limited the request "
            f"({upstream_code})."
        )
        if retry_after is None:
            message += _rate_limit_reset_note(provider)
        error_code = f"{provider}_upstream_rate_limited"
    elif status_code == 429:
        message = f"{provider.title()} rate limit reached."
        if retry_after is None:
            message += _rate_limit_reset_note(provider)
        error_code = f"{provider}_rate_limited"
    elif status_code == 404:
        message = f"{provider.title()} could not find the configured model."
        error_code = (
            "groq_model_unavailable"
            if provider == "groq"
            else "openrouter_model_not_found"
        )
    elif status_code == 413:
        message = (
            f"{provider.title()} rejected the request because it exceeded the "
            "provider's input or request-size limit. Reduce the source context."
        )
        error_code = f"{provider}_request_too_large"
    elif isinstance(status_code, int) and status_code >= 500:
        message = f"The {provider.title()} service is temporarily unavailable."
        error_code = f"{provider}_provider_unavailable"
    elif type(error).__name__ in {
        "APIConnectionError",
        "ConnectError",
        "NetworkError",
        "RemoteProtocolError",
    }:
        message = f"The {provider.title()} network request failed."
        error_code = f"{provider}_network_error"
    else:
        message = (
            f"The {provider.title()} request failed. Check provider connectivity "
            "and model configuration."
        )
        error_code = f"{provider}_request_failed"

    if retry_after is not None and (
        status_code == 429
        or _transient_inflight_budget(error, status_code)
    ):
        message += f" Provider reset guidance: wait at least {retry_after:.1f} seconds."
    return message, error_code


def _rate_limit_reset_note(provider):
    if provider == "openrouter":
        return (
            " The provider supplied no usable reset header; the bounded "
            "retry budget has been exhausted and no further request was made."
        )
    return " No usable provider reset guidance was supplied."


def _is_transient_provider_failure(error, status_code):
    return (
        status_code == 429
        or (isinstance(status_code, int) and status_code >= 500)
        or isinstance(error, TimeoutError)
        or type(error).__name__ in {
            "APIConnectionError",
            "APITimeoutError",
            "ConnectError",
            "NetworkError",
            "ReadError",
            "RemoteProtocolError",
            "TimeoutException",
            "WriteError",
        }
    )


def _rate_limit_delay(error, retry_number):
    provider_delay = _retry_after_seconds(error)
    if provider_delay is not None:
        if provider_delay > RATE_LIMIT_MAX_DELAY_SECONDS:
            return None, provider_delay
        jitter_window = min(0.5, RATE_LIMIT_MAX_DELAY_SECONDS - provider_delay)
        jitter = random.uniform(0.0, jitter_window) if jitter_window else 0.0
        return provider_delay + jitter, provider_delay

    upper_bound = min(
        RATE_LIMIT_BASE_DELAY_SECONDS * (2 ** retry_number),
        RATE_LIMIT_MAX_DELAY_SECONDS,
    )
    return random.uniform(upper_bound / 2, upper_bound), None


def response_metadata(response):
    choices = getattr(response, "choices", None) or []
    choice = choices[0] if choices else None
    message = getattr(choice, "message", None)
    usage = getattr(response, "usage", None)
    completion_details = _usage_value(
        usage,
        "completion_tokens_details",
    )
    return {
        "finish_reason": getattr(choice, "finish_reason", None),
        "prompt_tokens": _usage_value(usage, "prompt_tokens"),
        "completion_tokens": _usage_value(usage, "completion_tokens"),
        "reasoning_tokens": _usage_value(
            completion_details,
            "reasoning_tokens",
        ),
        "content_length": (
            len(message.content)
            if isinstance(getattr(message, "content", None), str)
            else None
        ),
        "content_present": bool(getattr(message, "content", None)),
    }


def _log_provider_response(
    response,
    *,
    provider,
    model,
    operation,
    fallback=False,
):
    last_successful_provider.set(provider)
    metadata = response_metadata(response)
    logger.info(
        "ai_provider_response",
        extra={
            "event": (
                "openrouter_response"
                if provider == "openrouter"
                else "ai_provider_response"
            ),
            "operation": operation,
            "provider": provider,
            "model": model,
            "fallback": fallback,
            **metadata,
        },
    )


def _request_openrouter_with_retries(
    active_client,
    request,
    *,
    operation,
    fallback=False,
):
    model = str(request.get("model", OPENROUTER_MODEL))[:120]
    for retry_number in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            response = active_client.chat.completions.create(**request)
            _log_provider_response(
                response,
                provider="openrouter",
                model=model,
                operation=operation,
                fallback=fallback,
            )
            return response
        except OPENAI_ERROR_TYPES as error:
            status_code = getattr(error, "status_code", None)
            transient_budget = _transient_inflight_budget(error, status_code)
            is_transient_limit = status_code == 429 or transient_budget
            provider_delay = None

            if is_transient_limit and retry_number < MAX_RATE_LIMIT_RETRIES:
                delay, provider_delay = _rate_limit_delay(error, retry_number)
                if delay is not None:
                    logger.warning(
                        "ai_provider_rate_limit_retry",
                        extra={
                            "event": "ai_provider_rate_limit_retry",
                            "operation": operation,
                            "provider": "openrouter",
                            "model": model,
                            "retry_number": retry_number + 1,
                            "delay_seconds": round(delay, 2),
                            "provider_reset_guidance": provider_delay is not None,
                        },
                    )
                    time.sleep(delay)
                    continue

            message, error_code = _provider_failure(
                error,
                status_code,
                provider="openrouter",
                retry_after=provider_delay or (
                    _retry_after_seconds(error) if is_transient_limit else None
                ),
            )
            _log_provider_failure(
                error,
                provider="openrouter",
                operation=operation,
                model=model,
                status_code=status_code,
                retry_after=provider_delay,
            )
            raise OpenRouterProviderError(message, error_code) from error


def _log_provider_failure(
    error,
    *,
    provider,
    operation,
    model,
    status_code,
    retry_after=None,
):
    provider_code = (
        _provider_error_metadata(error).get("provider_code")
        or getattr(error, "code", None)
    )
    if not isinstance(provider_code, (str, int)):
        provider_code = None
    elif not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(provider_code)):
        provider_code = None
    logger.warning(
        "ai_provider_request_failed",
        extra={
            "event": "ai_provider_request_failed",
            "provider": provider,
            "operation": operation,
            "model": model,
            "provider_status": status_code if isinstance(status_code, int) else None,
            "provider_code": provider_code,
            "exception_type": type(error).__name__,
            "retry_after_seconds": (
                round(retry_after, 2) if retry_after is not None else None
            ),
        },
    )


def request_chat_completion(
    client_override=None,
    *,
    operation: str,
    allow_fallback=True,
    **request,
):
    configured_primary = client_override is None or client_override is client
    if not configured_primary:
        active_client = require_openrouter_client(client_override)
        return _request_openrouter_with_retries(
            active_client,
            request,
            operation=operation,
        )

    provider = AI_PROVIDER
    active_client = require_ai_provider_client(provider)
    model = str(request.get("model", MODEL_NAME))[:120]
    if provider == "openrouter":
        return _request_openrouter_with_retries(
            active_client,
            request,
            operation=operation,
        )

    try:
        response = active_client.chat.completions.create(**request)
        _log_provider_response(
            response,
            provider=provider,
            model=model,
            operation=operation,
        )
        return response
    except OPENAI_ERROR_TYPES as primary_error:
        status_code = getattr(primary_error, "status_code", None)
        primary_message, primary_code = _provider_failure(
            primary_error,
            status_code,
            provider=provider,
            retry_after=_retry_after_seconds(primary_error),
        )
        _log_provider_failure(
            primary_error,
            provider=provider,
            operation=operation,
            model=model,
            status_code=status_code,
            retry_after=_retry_after_seconds(primary_error),
        )
        if (
            provider != "groq"
            or not allow_fallback
            or not _is_transient_provider_failure(
                primary_error,
                status_code,
            )
        ):
            error_type = GroqProviderError if provider == "groq" else OpenRouterProviderError
            raise error_type(primary_message, primary_code) from primary_error

        try:
            fallback_client = require_openrouter_client()
        except OpenRouterConfigurationError as configuration_error:
            raise GroqProviderError(
                f"{primary_message} OpenRouter fallback is unavailable: "
                f"{configuration_error}",
                "groq_fallback_unavailable",
            ) from primary_error

        fallback_request = dict(request)
        fallback_request["model"] = OPENROUTER_MODEL
        logger.warning(
            "ai_provider_fallback_started",
            extra={
                "event": "ai_provider_fallback_started",
                "primary_provider": "groq",
                "fallback_provider": "openrouter",
                "operation": operation,
                "primary_error_code": primary_code,
            },
        )
        try:
            response = _request_openrouter_with_retries(
                fallback_client,
                fallback_request,
                operation=operation,
                fallback=True,
            )
        except OpenRouterProviderError as fallback_error:
            raise AIProviderError(
                f"Groq failed ({primary_message}); OpenRouter fallback also "
                f"failed ({fallback_error}).",
                "ai_provider_fallback_failed",
            ) from fallback_error
        logger.info(
            "ai_provider_fallback_succeeded",
            extra={
                "event": "ai_provider_fallback_succeeded",
                "primary_provider": "groq",
                "provider": "openrouter",
                "operation": operation,
                "model": OPENROUTER_MODEL,
            },
        )
        return response


def completion_text(response, *, operation: str, budget_name: str, max_tokens: int):
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise OpenRouterResponseError(
            "The configured AI provider returned no completion choices. "
            "Check the selected model.",
            "openrouter_empty_choices",
        )

    choice = choices[0]
    finish_reason = getattr(choice, "finish_reason", None)
    if finish_reason == "length":
        raise OpenRouterResponseError(
            "The configured AI provider reached the output limit before completing "
            f"the {operation} response ({max_tokens} tokens). Increase "
            f"{budget_name} within the supported limit, or choose a model that "
            "returns its final answer with less reasoning. No automatic retry "
            "was made.",
            "openrouter_response_truncated",
        )

    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise OpenRouterResponseError(
            "The configured AI provider returned no final text content. It may have "
            "returned reasoning without an answer; choose a compatible model or "
            f"review {budget_name}.",
            "openrouter_empty_content",
        )
    return content.strip()


def test_ai_connection():
    max_tokens = 1_000
    last_successful_provider.set(None)
    response = request_chat_completion(
        operation="connectivity_check",
        model=MODEL_NAME,
        messages=[
            {
                "role": "user",
                "content": (
                    "Reply with exactly: CodeForge AI connection successful."
                ),
            }
        ],
        max_tokens=max_tokens,
        temperature=0.2,
        allow_fallback=False,
    )
    answer = completion_text(
        response,
        operation="connectivity check",
        budget_name="connectivity output limit",
        max_tokens=max_tokens,
    )
    provider = last_successful_provider.get() or AI_PROVIDER
    model = getattr(response, "model", None) or (
        GROQ_MODEL if provider == "groq" else OPENROUTER_MODEL
    )
    return {
        "provider": provider,
        "model": model,
        "response": answer,
    }


def test_openrouter_connection():
    return test_ai_connection()


def runtime_environment_details():
    executable = Path(os.path.abspath(sys.executable))
    prefix = Path(os.path.abspath(sys.prefix))
    base_prefix = Path(os.path.abspath(sys.base_prefix))
    selected_key_configured = (
        bool(GROQ_API_KEY and GROQ_API_KEY.strip())
        if AI_PROVIDER == "groq"
        else bool(API_KEY and API_KEY.strip())
    )
    return {
        "python_version": sys.version.split()[0],
        "python_executable": executable.name,
        "python_environment": prefix.name,
        "virtual_environment_active": prefix != base_prefix,
        "openai_sdk_available": OpenAI is not None,
        "ai_provider": AI_PROVIDER,
        "ai_model": MODEL_NAME or None,
        "ai_configured": bool(
            OpenAI is not None and selected_key_configured and MODEL_NAME
        ),
        "groq_key_configured": bool(GROQ_API_KEY and GROQ_API_KEY.strip()),
        "groq_model": GROQ_MODEL or None,
        "openrouter_key_configured": bool(API_KEY and API_KEY.strip()),
        "openrouter_model": OPENROUTER_MODEL or None,
        "openrouter_fallback_configured": bool(
            AI_PROVIDER == "groq"
            and OpenAI is not None
            and API_KEY
            and API_KEY.strip()
            and OPENROUTER_MODEL
        ),
        "generation_limits": {
            "candidate_max_tokens": CANDIDATE_MAX_TOKENS,
            "task_package_max_tokens": TASK_PACKAGE_MAX_TOKENS,
            "maximum_per_request": MAX_AI_OUTPUT_TOKENS,
        },
    }
