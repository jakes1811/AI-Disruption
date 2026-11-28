import os
import unittest

from backend.core.llm import generate_json


@unittest.skipUnless(
    os.getenv("RUN_OLLAMA_INTEGRATION_TESTS") == "1",
    "set RUN_OLLAMA_INTEGRATION_TESTS=1 to call the local Ollama service",
)
class OllamaApiIntegrationTests(unittest.TestCase):
    def test_local_model_can_generate_json(self):
        result = generate_json('Return exactly this JSON object: {"status":"ok"}')
        self.assertEqual(result, {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
