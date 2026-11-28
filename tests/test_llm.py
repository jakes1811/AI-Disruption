import os
import unittest
from unittest.mock import patch

from backend.core import llm
from backend.core.llm import generate_json, validate_configured_models


class GeminiLlmTests(unittest.TestCase):
    def setUp(self):
        llm._VALIDATED_MODELS_CACHE.clear()

    def test_client_http_timeout_is_30_seconds(self):
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "GEMINI_FALLBACK_MODEL": "",
            },
        ), patch("backend.core.llm.genai.Client") as create_client:
            llm._get_gemini_config()

        timeout_ms = create_client.call_args.kwargs["http_options"].timeout
        self.assertEqual(timeout_ms, 30_000)

    def _generate_with_mock_client(self, response, env_overrides=None, **kwargs):
        client = unittest.mock.Mock()
        client.models.generate_content.return_value = response
        env = {
            "GEMINI_API_KEY": "test-key",
            "GEMINI_MODEL": "gemini-3.8-flash",
            "GEMINI_FALLBACK_MODEL": "",
        }
        if env_overrides:
            env.update(env_overrides)
        with patch("backend.core.llm.load_dotenv"), patch.dict(os.environ, env), patch(
            "backend.core.llm.genai.Client", return_value=client
        ):
            result = generate_json("test prompt", **kwargs)
        return result, client

    def test_generate_json_parses_gemini_response(self):
        response = unittest.mock.Mock()
        response.text = '{"status":"ok"}'
        response.candidates = []
        response.usage_metadata = None

        result, client = self._generate_with_mock_client(response)

        self.assertEqual(result, {"status": "ok"})
        client.models.generate_content.assert_called_once()
        call = client.models.generate_content.call_args.kwargs
        self.assertEqual(call["model"], "gemini-3.8-flash")
        self.assertEqual(call["contents"], "test prompt")
        self.assertEqual(call["config"].response_mime_type, "application/json")
        self.assertEqual(call["config"].max_output_tokens, 1024)

    def test_generate_json_passes_response_schema_and_token_limit(self):
        response = unittest.mock.Mock()
        response.text = '{"plans":[]}'
        response.candidates = []
        response.usage_metadata = None
        schema = {
            "type": "object",
            "properties": {"plans": {"type": "array", "items": {"type": "object"}}},
            "required": ["plans"],
            "additionalProperties": False,
        }

        _, client = self._generate_with_mock_client(
            response,
            response_schema=schema,
            max_completion_tokens=2048,
        )

        config = client.models.generate_content.call_args.kwargs["config"]
        self.assertEqual(config.max_output_tokens, 2048)
        self.assertEqual(config.response_json_schema, schema)

    @patch("backend.core.llm.time.sleep")
    def test_retries_temporary_gemini_error_then_succeeds(self, sleep):
        response = unittest.mock.Mock()
        response.text = '{"status":"ok"}'
        response.candidates = []
        response.usage_metadata = None
        client = unittest.mock.Mock()
        client.models.generate_content.side_effect = [
            RuntimeError("429 resource exhausted"),
            response,
        ]
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "GEMINI_FALLBACK_MODEL": "",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            self.assertEqual(generate_json("test prompt"), {"status": "ok"})

        self.assertEqual(client.models.generate_content.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch("backend.core.llm.time.sleep")
    def test_temporary_gemini_errors_stop_after_bounded_retries(self, sleep):
        client = unittest.mock.Mock()
        client.models.generate_content.side_effect = RuntimeError(
            "503 temporarily unavailable"
        )
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "GEMINI_FALLBACK_MODEL": "",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "503 temporarily unavailable"):
                generate_json("test prompt")

        self.assertEqual(client.models.generate_content.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    @patch("backend.core.llm.time.sleep")
    def test_falls_back_to_secondary_model_after_primary_temporary_failure(self, sleep):
        response = unittest.mock.Mock()
        response.text = '{"status":"ok"}'
        response.candidates = []
        response.usage_metadata = None
        client = unittest.mock.Mock()
        client.models.generate_content.side_effect = [
            RuntimeError("503 UNAVAILABLE"),
            RuntimeError("503 UNAVAILABLE"),
            RuntimeError("503 UNAVAILABLE"),
            response,
        ]
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "GEMINI_FALLBACK_MODEL": "gemini-3.7-flash",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            result = generate_json("test prompt")

        self.assertEqual(result, {"status": "ok"})
        models_called = [
            call.kwargs["model"] for call in client.models.generate_content.call_args_list
        ]
        self.assertEqual(
            models_called,
            [
                "gemini-3.8-flash",
                "gemini-3.8-flash",
                "gemini-3.8-flash",
                "gemini-3.7-flash",
            ],
        )
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    @patch("backend.core.llm.time.sleep")
    def test_does_not_retry_permanent_auth_error(self, sleep):
        client = unittest.mock.Mock()
        client.models.generate_content.side_effect = RuntimeError("401 API key not valid")
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "GEMINI_FALLBACK_MODEL": "gemini-3.7-flash",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "401 API key not valid"):
                generate_json("test prompt")

        self.assertEqual(client.models.generate_content.call_count, 1)
        sleep.assert_not_called()

    @patch("backend.core.llm.time.sleep")
    def test_404_unavailable_model_does_not_retry_and_uses_fallback(self, sleep):
        response = unittest.mock.Mock()
        response.text = '{"status":"ok"}'
        response.candidates = []
        response.usage_metadata = None
        client = unittest.mock.Mock()
        client.models.generate_content.side_effect = [
            RuntimeError("404 NOT_FOUND"),
            response,
        ]
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-2.5-flash",
                "GEMINI_FALLBACK_MODEL": "gemini-3.7-flash",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            result = generate_json("test prompt")

        self.assertEqual(result, {"status": "ok"})
        models_called = [
            call.kwargs["model"] for call in client.models.generate_content.call_args_list
        ]
        self.assertEqual(models_called, ["gemini-2.5-flash", "gemini-3.7-flash"])
        sleep.assert_not_called()

    def test_model_validation_checks_listed_models(self):
        listed_model = unittest.mock.Mock()
        listed_model.name = "models/gemini-3.7-flash"
        listed_model.supported_actions = ["generateContent"]

        client = unittest.mock.Mock()
        client.models.list.return_value = [listed_model]

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-invalid",
                "GEMINI_FALLBACK_MODEL": "gemini-3.7-flash",
            },
        ), patch("backend.core.llm.genai.Client", return_value=client):
            status = validate_configured_models(probe_generate=False)

        self.assertFalse(status["models"]["gemini-invalid"]["listed_for_generate_content"])
        self.assertTrue(status["models"]["gemini-3.7-flash"]["listed_for_generate_content"])

    def test_generate_json_rejects_non_object_response(self):
        response = unittest.mock.Mock()
        response.text = '["not","an","object"]'
        response.candidates = []
        response.usage_metadata = None

        with self.assertRaisesRegex(RuntimeError, "must be a JSON object"):
            self._generate_with_mock_client(response)

    def test_generate_json_rejects_malformed_json_response(self):
        response = unittest.mock.Mock()
        response.text = '{"status": '
        response.candidates = []
        response.usage_metadata = None

        with self.assertRaisesRegex(RuntimeError, "malformed JSON"):
            self._generate_with_mock_client(response)


if __name__ == "__main__":
    unittest.main()
