import os
import unittest
from pathlib import Path
from dotenv import load_dotenv

from backend.core.llm import generate_json

load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")


@unittest.skipUnless(
    os.getenv("GEMINI_API_KEY")
    and os.getenv("RUN_GEMINI_INTEGRATION_TESTS") == "1",
    "configure GEMINI_API_KEY and set RUN_GEMINI_INTEGRATION_TESTS=1 to call Gemini",
)
class GeminiApiIntegrationTests(unittest.TestCase):
    def test_configured_key_can_generate_json(self):
        result = generate_json('Return exactly this JSON object: {"status":"ok"}')
        self.assertEqual(result, {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
