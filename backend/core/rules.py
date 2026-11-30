"""Planning constraints and illustrative cost assumptions from data/planning_rules.json."""

import json
from functools import lru_cache
from pathlib import Path

RULES_PATH = Path(__file__).parents[2] / "data" / "planning_rules.json"


@lru_cache(maxsize=1)
def load_rules() -> dict:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))
