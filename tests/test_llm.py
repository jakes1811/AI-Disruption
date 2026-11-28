import os
import unittest
from unittest.mock import patch

import httpx

from backend.core.llm import generate_json


class OllamaLlmTests(unittest.TestCase):
    def _generate_with_response(self, response, **kwargs):
        env = {
            "OLLAMA_API_URL": "http://localhost:11434/",
            "OLLAMA_MODEL": "deepseek-r1:1.5b",
            "OLLAMA_TIMEOUT_SECONDS": "120",
        }
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ, env
        ), patch("backend.core.llm.httpx.post", return_value=response) as post:
            result = generate_json("test prompt", **kwargs)
        return result, post

    def test_generate_json_uses_local_ollama_chat_endpoint(self):
        response = unittest.mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "message": {"content": '{"status":"ok"}'},
            "prompt_eval_count": 12,
            "eval_count": 4,
        }

        result, post = self._generate_with_response(response)

        self.assertEqual(result, {"status": "ok"})
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "http://localhost:11434/api/chat")
        self.assertEqual(post.call_args.kwargs["timeout"], 120.0)
        request = post.call_args.kwargs["json"]
        self.assertEqual(request["model"], "deepseek-r1:1.5b")
        self.assertEqual(request["messages"], [{"role": "user", "content": "test prompt"}])
        self.assertFalse(request["stream"])
        self.assertEqual(request["format"], "json")
        self.assertEqual(request["options"]["temperature"], 0)
        self.assertEqual(request["options"]["num_predict"], 1024)

    def test_generate_json_passes_json_schema_and_token_limit(self):
        response = unittest.mock.Mock()
        response.status_code = 200
        response.json.return_value = {"message": {"content": '{"plans":[]}'}}
        schema = {
            "type": "object",
            "properties": {"plans": {"type": "array", "items": {"type": "object"}}},
            "required": ["plans"],
            "additionalProperties": False,
        }

        _, post = self._generate_with_response(
            response,
            response_schema=schema,
            max_completion_tokens=2048,
        )

        request = post.call_args.kwargs["json"]
        self.assertEqual(request["format"], schema)
        self.assertEqual(request["options"]["num_predict"], 2048)

    @patch("backend.core.llm.time.sleep")
    def test_retries_temporary_http_failure_then_succeeds(self, sleep):
        limited = unittest.mock.Mock()
        limited.status_code = 503
        limited.json.return_value = {"error": "temporarily unavailable"}
        success = unittest.mock.Mock()
        success.status_code = 200
        success.json.return_value = {"message": {"content": '{"status":"ok"}'}}
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
            },
        ), patch(
            "backend.core.llm.httpx.post", side_effect=[limited, success]
        ) as post:
            self.assertEqual(generate_json("test prompt"), {"status": "ok"})

        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch("backend.core.llm.time.sleep")
    def test_retries_transport_errors_with_a_bounded_attempt_count(self, sleep):
        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
            },
        ), patch(
            "backend.core.llm.httpx.post",
            side_effect=httpx.ConnectError("Ollama is unreachable"),
        ) as post:
            with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
                generate_json("test prompt")

        self.assertEqual(post.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_does_not_retry_non_retryable_http_errors(self):
        response = unittest.mock.Mock()
        response.status_code = 404
        response.json.return_value = {"error": "model not found"}

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
            },
        ), patch("backend.core.llm.httpx.post", return_value=response) as post:
            with self.assertRaisesRegex(RuntimeError, "model not found"):
                generate_json("test prompt")

        post.assert_called_once()

    def test_rejects_non_object_response(self):
        response = unittest.mock.Mock()
        response.status_code = 200
        response.json.return_value = {"message": {"content": '["not","an","object"]'}}

        with self.assertRaisesRegex(RuntimeError, "must be a JSON object"):
            self._generate_with_response(response)

    def test_rejects_malformed_json_response(self):
        response = unittest.mock.Mock()
        response.status_code = 200
        response.json.return_value = {"message": {"content": '{"status":'}}

        with self.assertRaisesRegex(RuntimeError, "malformed JSON"):
            self._generate_with_response(response)

    def test_rejects_invalid_prompt_and_token_limit(self):
        with self.assertRaisesRegex(ValueError, "non-empty"):
            generate_json(" ")
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            generate_json("test", max_completion_tokens=0)


if __name__ == "__main__":
    unittest.main()
