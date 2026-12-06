import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from app.services import openrouter_service as provider


class FakeProviderError(Exception):
    def __init__(self, status_code=None, *, body=None, headers=None):
        super().__init__("provider request failed")
        self.status_code = status_code
        self.body = body
        self.response = SimpleNamespace(headers=headers or {})


class APIConnectionError(FakeProviderError):
    pass


def _client(create):
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create),
        )
    )


def _response(content="mock response", model="mock/model"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content),
            )
        ],
        model=model,
    )


@contextmanager
def _groq_selected(groq_client, openrouter_client=None, *, openrouter_key=None):
    with patch.multiple(
        provider,
        AI_PROVIDER="groq",
        MODEL_NAME="llama-test",
        GROQ_MODEL="llama-test",
        GROQ_API_KEY="test-groq-key",
        client=groq_client,
        groq_client=groq_client,
        OPENROUTER_MODEL="openrouter/test",
        API_KEY=openrouter_key,
        OPENROUTER_API_KEY=openrouter_key,
        openrouter_client=openrouter_client,
        OpenAI=object,
        OPENAI_ERROR_TYPES=(FakeProviderError,),
    ):
        yield


class AIProviderServiceTests(unittest.TestCase):
    def test_environment_selects_provider_model_and_endpoint(self):
        self.assertEqual(
            provider.resolve_provider_selection({
                "AI_PROVIDER": "groq",
                "GROQ_MODEL": "llama-test",
            }),
            ("groq", "llama-test", "https://api.groq.com/openai/v1"),
        )
        self.assertEqual(
            provider.resolve_provider_selection({
                "AI_PROVIDER": "openrouter",
                "OPENROUTER_MODEL": "router-test",
            }),
            ("openrouter", "router-test", "https://openrouter.ai/api/v1"),
        )
        self.assertEqual(
            provider.resolve_provider_selection({}),
            (
                "openrouter",
                provider.DEFAULT_OPENROUTER_MODEL,
                "https://openrouter.ai/api/v1",
            ),
        )

    def test_groq_success_records_the_selected_provider(self):
        requests = []
        groq = _client(lambda **request: requests.append(request) or _response())
        with (
            _groq_selected(groq),
            patch.object(provider.logger, "info") as log,
        ):
            result = provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[{"role": "user", "content": "test"}],
            )

        self.assertEqual(result.model, "mock/model")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["model"], "llama-test")
        success = next(
            call.kwargs["extra"]
            for call in log.call_args_list
            if call.kwargs.get("extra", {}).get("event") == "ai_provider_response"
        )
        self.assertEqual(success["provider"], "groq")
        self.assertFalse(success["fallback"])

    def test_groq_invalid_key_does_not_fall_back(self):
        fallback_calls = []
        groq = _client(lambda **_: (_ for _ in ()).throw(FakeProviderError(401)))
        openrouter = _client(
            lambda **request: fallback_calls.append(request) or _response()
        )
        with (
            _groq_selected(
                groq,
                openrouter,
                openrouter_key="test-openrouter-key",
            ),
            self.assertRaises(provider.GroqProviderError) as error,
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[],
            )

        self.assertEqual(error.exception.error_code, "groq_authentication_failed")
        self.assertEqual(fallback_calls, [])
        self.assertNotIn("test-groq-key", str(error.exception))

    def test_unavailable_groq_model_does_not_fall_back(self):
        fallback_calls = []
        groq = _client(lambda **_: (_ for _ in ()).throw(FakeProviderError(404)))
        openrouter = _client(
            lambda **request: fallback_calls.append(request) or _response()
        )
        with (
            _groq_selected(
                groq,
                openrouter,
                openrouter_key="test-openrouter-key",
            ),
            self.assertRaises(provider.GroqProviderError) as error,
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[],
            )

        self.assertEqual(error.exception.error_code, "groq_model_unavailable")
        self.assertIn("Groq could not find", str(error.exception))
        self.assertEqual(fallback_calls, [])

    def test_oversized_groq_request_reports_input_limit(self):
        groq = _client(lambda **_: (_ for _ in ()).throw(FakeProviderError(413)))
        with (
            _groq_selected(groq),
            self.assertRaises(provider.GroqProviderError) as error,
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[],
            )

        self.assertEqual(error.exception.error_code, "groq_request_too_large")
        self.assertIn("input or request-size limit", str(error.exception))

    def test_groq_transient_failures_use_openrouter_fallback(self):
        failures = (
            FakeProviderError(429),
            FakeProviderError(503),
            APIConnectionError(),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                fallback_requests = []
                groq = _client(lambda **_: (_ for _ in ()).throw(failure))
                openrouter = _client(
                    lambda **request: fallback_requests.append(request)
                    or _response(model="openrouter/test")
                )
                with (
                    _groq_selected(
                        groq,
                        openrouter,
                        openrouter_key="test-openrouter-key",
                    ),
                    patch.object(provider.logger, "info") as log,
                ):
                    response = provider.request_chat_completion(
                        operation="unit-test",
                        model="llama-test",
                        messages=[],
                    )

                self.assertEqual(response.model, "openrouter/test")
                self.assertEqual(len(fallback_requests), 1)
                self.assertEqual(
                    fallback_requests[0]["model"],
                    "openrouter/test",
                )
                success = next(
                    call.kwargs["extra"]
                    for call in log.call_args_list
                    if call.kwargs.get("extra", {}).get("event")
                    == "openrouter_response"
                )
                self.assertEqual(success["provider"], "openrouter")
                self.assertTrue(success["fallback"])

    def test_transient_groq_failure_without_openrouter_credentials_is_explicit(self):
        fallback_calls = []
        groq = _client(lambda **_: (_ for _ in ()).throw(FakeProviderError(429)))
        openrouter = _client(
            lambda **request: fallback_calls.append(request) or _response()
        )
        with (
            _groq_selected(groq, openrouter),
            self.assertRaises(provider.GroqProviderError) as error,
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[],
            )

        self.assertEqual(error.exception.error_code, "groq_fallback_unavailable")
        self.assertIn("OPENROUTER_API_KEY is not configured", str(error.exception))
        self.assertEqual(fallback_calls, [])

    def test_both_providers_failing_reports_both_safe_causes(self):
        groq = _client(lambda **_: (_ for _ in ()).throw(FakeProviderError(503)))
        openrouter = _client(
            lambda **_: (_ for _ in ()).throw(FakeProviderError(401))
        )
        with (
            _groq_selected(
                groq,
                openrouter,
                openrouter_key="test-openrouter-key",
            ),
            self.assertRaises(provider.AIProviderError) as error,
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="llama-test",
                messages=[],
            )

        self.assertEqual(
            error.exception.error_code,
            "ai_provider_fallback_failed",
        )
        self.assertIn("Groq failed", str(error.exception))
        self.assertIn("OpenRouter fallback also failed", str(error.exception))
        self.assertNotIn("test-groq-key", str(error.exception))
        self.assertNotIn("test-openrouter-key", str(error.exception))

    def test_missing_groq_credentials_fail_without_using_openrouter(self):
        with (
            patch.multiple(
                provider,
                AI_PROVIDER="groq",
                GROQ_API_KEY=None,
                GROQ_MODEL="llama-test",
                client=None,
                groq_client=None,
                OpenAI=object,
            ),
            self.assertRaises(provider.GroqConfigurationError) as error,
        ):
            provider.require_ai_provider_client()

        self.assertEqual(error.exception.error_code, "groq_key_missing")

    def test_groq_connection_check_does_not_use_fallback(self):
        fallback_calls = []
        groq_calls = []
        groq = _client(
            lambda **request: groq_calls.append(request)
            or (_ for _ in ()).throw(FakeProviderError(429))
        )
        openrouter = _client(
            lambda **request: fallback_calls.append(request) or _response()
        )
        with (
            _groq_selected(
                groq,
                openrouter,
                openrouter_key="test-openrouter-key",
            ),
            self.assertRaises(provider.GroqProviderError) as error,
        ):
            provider.test_ai_connection()

        self.assertEqual(error.exception.error_code, "groq_rate_limited")
        self.assertEqual(len(groq_calls), 1)
        self.assertEqual(fallback_calls, [])

    def test_openrouter_primary_keeps_bounded_retries_without_groq_fallback(self):
        groq_calls = []
        openrouter_calls = []

        def openrouter_request(**request):
            openrouter_calls.append(request)
            if len(openrouter_calls) < 3:
                raise FakeProviderError(429)
            return _response()

        openrouter = _client(openrouter_request)
        groq = _client(
            lambda **request: groq_calls.append(request) or _response()
        )
        with (
            patch.multiple(
                provider,
                AI_PROVIDER="openrouter",
                MODEL_NAME="router-test",
                OPENROUTER_MODEL="router-test",
                API_KEY="test-openrouter-key",
                OPENROUTER_API_KEY="test-openrouter-key",
                client=openrouter,
                openrouter_client=openrouter,
                groq_client=groq,
                GROQ_API_KEY="test-groq-key",
                OpenAI=object,
                OPENAI_ERROR_TYPES=(FakeProviderError,),
            ),
            patch("app.services.openrouter_service.random.uniform", return_value=0.5),
            patch("app.services.openrouter_service.time.sleep"),
        ):
            provider.request_chat_completion(
                operation="unit-test",
                model="router-test",
                messages=[],
            )

        self.assertEqual(len(openrouter_calls), 3)
        self.assertEqual(groq_calls, [])


if __name__ == "__main__":
    unittest.main()
