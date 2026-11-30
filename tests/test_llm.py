import os
import unittest
from unittest.mock import patch

import httpx
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from backend.core.llm import generate_json, generate_text


class OllamaLlmTests(unittest.TestCase):
    def _generate_with_response(self, response, **kwargs):
        env = {
            "OLLAMA_API_URL": "http://localhost:11434/",
            "OLLAMA_MODEL": "deepseek-r1:1.5b",
                "GROQ_API_KEY": "",
                "GROQ_API_KEY_FALLBACK": "",
                "GROQ_API_KEY_FALLBACK_2": "",
            "OLLAMA_TIMEOUT_SECONDS": "120",
        }
        captured = {}

        def respond(prompt_value):
            captured["messages"] = prompt_value.to_messages()
            return response

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ, env
        ), patch(
            "backend.core.llm.ChatOllama",
            return_value=RunnableLambda(respond),
        ) as chat_model:
            result = generate_json("test prompt", **kwargs)
        return result, chat_model, captured

    def test_generate_json_uses_langchain_ollama_and_hides_reasoning(self):
        response = AIMessage(
            content='{"status":"ok"}',
            additional_kwargs={"reasoning_content": "private model reasoning"},
            response_metadata={"prompt_eval_count": 12, "eval_count": 4},
        )

        result, chat_model, captured = self._generate_with_response(response)

        self.assertEqual(result, {"status": "ok"})
        self.assertNotIn("reasoning_content", result)
        chat_model.assert_called_once_with(
            model="deepseek-r1:1.5b",
            base_url="http://localhost:11434",
            temperature=0,
            num_predict=1024,
            format="json",
            reasoning=True,
            client_kwargs={"timeout": 120.0},
        )
        self.assertEqual(captured["messages"][0].content, "test prompt")

    def test_generate_json_passes_json_schema_and_token_limit(self):
        response = AIMessage(content='{"plans":[]}')
        schema = {
            "type": "object",
            "properties": {"plans": {"type": "array", "items": {"type": "object"}}},
            "required": ["plans"],
            "additionalProperties": False,
        }

        _, chat_model, _ = self._generate_with_response(
            response,
            response_schema=schema,
            max_completion_tokens=2048,
        )

        self.assertEqual(chat_model.call_args.kwargs["format"], schema)
        self.assertEqual(chat_model.call_args.kwargs["num_predict"], 2048)

    @patch("backend.core.llm.time.sleep")
    def test_retries_temporary_http_failure_then_succeeds(self, sleep):
        limited = RuntimeError("temporarily unavailable")
        limited.status_code = 503
        responses = iter([limited, AIMessage(content='{"status":"ok"}')])

        def respond(_):
            result = next(responses)
            if isinstance(result, Exception):
                raise result
            return result

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
                "GROQ_API_KEY": "",
                "GROQ_API_KEY_FALLBACK": "",
                "GROQ_API_KEY_FALLBACK_2": "",
            },
        ), patch("backend.core.llm.ChatOllama", return_value=RunnableLambda(respond)):
            self.assertEqual(generate_json("test prompt"), {"status": "ok"})

        sleep.assert_called_once_with(1)

    @patch("backend.core.llm.time.sleep")
    def test_retries_transport_errors_with_a_bounded_attempt_count(self, sleep):
        def fail(_):
            raise httpx.ConnectError("Ollama is unreachable")

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
                "GROQ_API_KEY": "",
                "GROQ_API_KEY_FALLBACK": "",
                "GROQ_API_KEY_FALLBACK_2": "",
            },
        ), patch("backend.core.llm.ChatOllama", return_value=RunnableLambda(fail)):
            with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
                generate_json("test prompt")

        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_does_not_retry_non_retryable_http_errors(self):
        error = RuntimeError("model not found")
        error.status_code = 404

        def fail(_):
            raise error

        with patch("backend.core.llm.load_dotenv"), patch.dict(
            os.environ,
            {
                "OLLAMA_API_URL": "http://localhost:11434",
                "OLLAMA_MODEL": "deepseek-r1:1.5b",
                "GROQ_API_KEY": "",
                "GROQ_API_KEY_FALLBACK": "",
                "GROQ_API_KEY_FALLBACK_2": "",
            },
        ), patch("backend.core.llm.ChatOllama", return_value=RunnableLambda(fail)):
            with self.assertRaisesRegex(RuntimeError, "model not found"):
                generate_json("test prompt")

    def test_rejects_non_object_response(self):
        response = AIMessage(content='["not","an","object"]')

        with self.assertRaisesRegex(RuntimeError, "must be a JSON object"):
            self._generate_with_response(response)

    def test_rejects_malformed_json_response(self):
        response = AIMessage(
            content='{"status":',
            response_metadata={"done_reason": "length", "eval_count": 1024},
        )

        with self.assertLogs("backend.core.llm", level="WARNING") as logs:
            with self.assertRaisesRegex(RuntimeError, "malformed JSON"):
                self._generate_with_response(response)

        self.assertIn("done_reason=length", logs.output[0])
        self.assertIn("output=1024", logs.output[0])

    def test_rejects_invalid_prompt_and_token_limit(self):
        with self.assertRaisesRegex(ValueError, "non-empty"):
            generate_json(" ")
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            generate_json("test", max_completion_tokens=0)


class GroqTests(unittest.TestCase):
    ENV = {
        "GROQ_API_KEY": "first", "GROQ_API_KEY_FALLBACK": "second",
        "GROQ_API_KEY_FALLBACK_2": "", "GROQ_MODEL": "test-model",
    }

    def _call(self, function, statuses, content):
        used = []

        def post(url, headers, json, timeout):
            used.append((headers["Authorization"], json))
            return httpx.Response(
                statuses[len(used) - 1],
                json={"choices": [{"message": {"content": content}}]},
                request=httpx.Request("POST", url),
            )

        with patch("backend.core.llm.load_dotenv"), patch.dict(os.environ, self.ENV), patch(
            "backend.core.llm.httpx.post", side_effect=post
        ), patch("backend.core.llm.ChatOllama") as ollama:
            try:
                return function("test prompt"), used
            finally:
                ollama.assert_not_called()

    def test_json_and_text_both_use_groq_when_a_key_is_set(self):
        result, used = self._call(generate_json, [200], '{"status":"ok"}')
        self.assertEqual(result, {"status": "ok"})
        self.assertEqual(used[0][0], "Bearer first")
        self.assertEqual(used[0][1]["response_format"], {"type": "json_object"})
        text, used = self._call(generate_text, [200], "Hello.")
        self.assertEqual(text, "Hello.")
        self.assertNotIn("response_format", used[0][1])

    def test_next_key_is_tried_and_the_last_failure_is_raised(self):
        text, used = self._call(generate_text, [429, 200], "Hello.")
        self.assertEqual([key for key, _ in used], ["Bearer first", "Bearer second"])
        self.assertEqual(text, "Hello.")
        with self.assertRaises(httpx.HTTPStatusError):
            self._call(generate_text, [429, 401], "Hello.")


if __name__ == "__main__":
    unittest.main()
