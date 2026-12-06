import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.services.openrouter_service import (
    MAX_AI_OUTPUT_TOKENS,
    OpenRouterConfigurationError,
    OpenRouterError,
    OpenRouterProviderError,
    OpenRouterResponseError,
    _retry_after_seconds,
    completion_text,
    configured_token_budget,
    require_openrouter_client,
    request_chat_completion,
)


class FakeProviderError(Exception):
    def __init__(self, status_code=None, *, headers=None, body=None, code=None):
        super().__init__("provider error")
        self.status_code = status_code
        self.response = SimpleNamespace(headers=headers or {})
        self.body = body
        self.code = code


class APITimeoutError(FakeProviderError):
    pass


class OpenRouterServiceTests(unittest.TestCase):
    def test_token_budgets_are_validated_and_capped(self):
        with patch.dict("os.environ", {"CODEFORGE_TEST_BUDGET": "12000"}):
            self.assertEqual(configured_token_budget("CODEFORGE_TEST_BUDGET", 9000), 12000)

        for value in ("not-a-number", "0", str(MAX_AI_OUTPUT_TOKENS + 1)):
            with self.subTest(value=value), patch.dict(
                "os.environ",
                {"CODEFORGE_TEST_BUDGET": value},
            ):
                with self.assertRaises(ValueError):
                    configured_token_budget("CODEFORGE_TEST_BUDGET", 9000)

    def test_missing_sdk_or_key_fails_before_client_use(self):
        with patch("app.services.openrouter_service.OpenAI", None):
            with self.assertRaises(OpenRouterConfigurationError) as error:
                require_openrouter_client()
            self.assertEqual(error.exception.error_code, "openai_sdk_missing")

        with patch("app.services.openrouter_service.API_KEY", None):
            with self.assertRaises(OpenRouterConfigurationError) as error:
                require_openrouter_client()
            self.assertEqual(error.exception.error_code, "openrouter_key_missing")

    def test_truncated_and_empty_model_responses_are_provider_errors(self):
        truncated = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="length",
                    message=SimpleNamespace(content=None),
                )
            ]
        )
        empty = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="  "),
                )
            ]
        )

        for response, code in (
            (truncated, "openrouter_response_truncated"),
            (empty, "openrouter_empty_content"),
            (SimpleNamespace(choices=[]), "openrouter_empty_choices"),
        ):
            with self.subTest(code=code):
                with self.assertRaises(OpenRouterResponseError) as error:
                    completion_text(
                        response,
                        operation="test generation",
                        budget_name="CODEFORGE_TEST_BUDGET",
                        max_tokens=9000,
                    )

                self.assertIsInstance(error.exception, OpenRouterError)
                self.assertEqual(error.exception.error_code, code)
                self.assertEqual(error.exception.status_code, 502)

    def test_request_logs_safe_response_metadata_not_credentials(self):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="complete"),
                )
            ],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_: response,
                )
            )
        )
        with patch("app.services.openrouter_service.logger.info") as log:
            request_chat_completion(
                client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )

        metadata = log.call_args.kwargs["extra"]
        self.assertEqual(metadata["event"], "openrouter_response")
        self.assertEqual(metadata["content_length"], 8)
        self.assertNotIn("api_key", metadata)

    def test_rate_limit_retries_use_bounded_exponential_jitter(self):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="complete"),
                )
            ]
        )
        attempts = []

        def create(**_):
            attempts.append(1)
            if len(attempts) < 3:
                raise FakeProviderError(429)
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create),
            )
        )
        with (
            patch("app.services.openrouter_service.OPENAI_ERROR_TYPES", (FakeProviderError,)),
            patch("app.services.openrouter_service.random.uniform", side_effect=[0.6, 1.4]) as jitter,
            patch("app.services.openrouter_service.time.sleep") as sleep,
        ):
            result = request_chat_completion(
                client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )

        self.assertIs(result, response)
        self.assertEqual(len(attempts), 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.6, 1.4])
        self.assertEqual(jitter.call_args_list[0].args, (0.5, 1.0))
        self.assertEqual(jitter.call_args_list[1].args, (1.0, 2.0))

    def test_rate_limit_respects_retry_after_and_stops_when_reset_is_too_far(self):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="complete"),
                )
            ]
        )
        attempts = []

        def create_after_short_wait(**_):
            attempts.append(1)
            if len(attempts) == 1:
                raise FakeProviderError(429, headers={"Retry-After": "4"})
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create_after_short_wait),
            )
        )
        with (
            patch("app.services.openrouter_service.OPENAI_ERROR_TYPES", (FakeProviderError,)),
            patch("app.services.openrouter_service.random.uniform", return_value=0.25),
            patch("app.services.openrouter_service.time.sleep") as sleep,
        ):
            request_chat_completion(
                client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )
        sleep.assert_called_once_with(4.25)

        long_wait_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_: (_ for _ in ()).throw(
                        FakeProviderError(429, headers={"Retry-After": "120"})
                    ),
                )
            )
        )
        with (
            patch("app.services.openrouter_service.OPENAI_ERROR_TYPES", (FakeProviderError,)),
            patch("app.services.openrouter_service.time.sleep") as long_wait_sleep,
            self.assertRaises(OpenRouterProviderError) as error,
        ):
            request_chat_completion(
                long_wait_client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )
        long_wait_sleep.assert_not_called()
        self.assertEqual(error.exception.error_code, "openrouter_rate_limited")
        self.assertIn("120.0 seconds", str(error.exception))

        attempts = []

        def persistently_limited(**_):
            attempts.append(1)
            raise FakeProviderError(429)

        persistent_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=persistently_limited),
            )
        )
        with (
            patch("app.services.openrouter_service.OPENAI_ERROR_TYPES", (FakeProviderError,)),
            patch("app.services.openrouter_service.random.uniform", return_value=0.5),
            patch("app.services.openrouter_service.time.sleep") as bounded_sleep,
            self.assertRaises(OpenRouterProviderError) as bounded_error,
        ):
            request_chat_completion(
                persistent_client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )
        self.assertEqual(len(attempts), 3)
        self.assertEqual(bounded_sleep.call_count, 2)
        self.assertIn("no usable reset header", str(bounded_error.exception))

    def test_rate_limit_reset_header_supports_epoch_seconds_and_milliseconds(self):
        error = FakeProviderError(
            429,
            headers={"X-RateLimit-Reset": "1700000004"},
        )
        with patch("app.services.openrouter_service.time.time", return_value=1700000000):
            self.assertEqual(_retry_after_seconds(error), 4.0)

        error = FakeProviderError(
            429,
            headers={"X-RateLimit-Reset": "1700000004000"},
        )
        with patch("app.services.openrouter_service.time.time", return_value=1700000000):
            self.assertEqual(_retry_after_seconds(error), 4.0)

    def test_inflight_budget_error_honors_retry_after(self):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="complete"),
                )
            ]
        )
        attempts = []

        def create(**_):
            attempts.append(1)
            if len(attempts) == 1:
                raise FakeProviderError(
                    402,
                    headers={"Retry-After": "3"},
                    body={
                        "error": {
                            "metadata": {
                                "reason": "in_flight_budget_exhausted",
                                "limit_source": "openrouter_in_flight_budget",
                            }
                        }
                    },
                )
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create),
            )
        )
        with (
            patch("app.services.openrouter_service.OPENAI_ERROR_TYPES", (FakeProviderError,)),
            patch("app.services.openrouter_service.random.uniform", return_value=0.25),
            patch("app.services.openrouter_service.time.sleep") as sleep,
        ):
            result = request_chat_completion(
                client,
                operation="test",
                model="test/model",
                max_tokens=20,
            )
        self.assertIs(result, response)
        self.assertEqual(len(attempts), 2)
        sleep.assert_called_once_with(3.25)

    def test_provider_errors_distinguish_auth_credits_budgets_and_timeouts(self):
        cases = (
            (
                FakeProviderError(401),
                "openrouter_authentication_failed",
                "rejected",
            ),
            (
                FakeProviderError(
                    402,
                    body={"error": {"metadata": {"limit_source": "openrouter_credits"}}},
                ),
                "openrouter_insufficient_credits",
                "insufficient credits",
            ),
            (
                FakeProviderError(
                    403,
                    body={
                        "error": {
                            "metadata": {
                                "limit_source": "openrouter_workspace_budget",
                                "resets_at": "2026-12-07T00:00:00Z",
                            }
                        }
                    },
                ),
                "openrouter_budget_exhausted",
                "2026-12-07T00:00:00Z",
            ),
            (
                FakeProviderError(
                    429,
                    body={"error": {"metadata": {"provider_code": "provider_busy"}}},
                ),
                "openrouter_upstream_rate_limited",
                "provider_busy",
            ),
            (
                APITimeoutError(),
                "openrouter_timeout",
                "timed out",
            ),
        )

        for provider_error, expected_code, expected_message in cases:
            with self.subTest(code=expected_code):
                client = SimpleNamespace(
                    chat=SimpleNamespace(
                        completions=SimpleNamespace(
                            create=lambda **_: (_ for _ in ()).throw(provider_error),
                        )
                    )
                )
                with (
                    patch(
                        "app.services.openrouter_service.OPENAI_ERROR_TYPES",
                        (FakeProviderError,),
                    ),
                    patch("app.services.openrouter_service.random.uniform", return_value=0.1),
                    patch("app.services.openrouter_service.time.sleep"),
                    self.assertRaises(OpenRouterProviderError) as error,
                ):
                    request_chat_completion(
                        client,
                        operation="test",
                        model="test/model",
                        max_tokens=20,
                    )
                self.assertEqual(error.exception.error_code, expected_code)
                self.assertIn(expected_message, str(error.exception))
