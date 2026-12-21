"""Deterministic randomized IQ probes with local rule-based scoring.

No LLM judge is required, and every probe uses fresh random inputs so accounts
cannot pass by memorizing fixed prompts.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProbeCase:
    prompt: str
    expected: dict[str, Any]
    seed: int


def generate_probe(seed: int | None = None) -> ProbeCase:
    actual_seed = seed if seed is not None else random.SystemRandom().randint(100000, 999999)
    rng = random.Random(actual_seed)

    # Task 1: Multi-step arithmetic + modulo (checks reasoning precision)
    a = rng.randint(17, 49)
    b = rng.randint(13, 37)
    c = rng.randint(5, 19)
    mod_n = rng.choice([7, 9, 11, 13])
    arith_value = (a * b - c) % mod_n

    # Task 2: List filtering + sorting descending (checks instruction following)
    nums = rng.sample(range(11, 99), 6)
    threshold = rng.randint(35, 65)
    filtered_desc = sorted([n for n in nums if n > threshold], reverse=True)
    if not filtered_desc:
        nums[0] = threshold + 15
        filtered_desc = sorted([n for n in nums if n > threshold], reverse=True)

    # Task 3: Reverse a short random token without spaces (checks character precision)
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    token = "".join(rng.choice(alphabet) for _ in range(6))
    reversed_token = token[::-1]

    # Task 4: Simple conditional logic (checks multi-rule evaluation)
    x = rng.randint(10, 40)
    y = rng.randint(10, 40)
    if x > y and (x - y) % 2 == 0:
        logic_label = "ALPHA"
    elif x <= y and (x + y) >= 50:
        logic_label = "BETA"
    else:
        logic_label = "GAMMA"

    prompt = (
        "Complete all 4 tasks carefully and output ONLY a valid single-line JSON object "
        "with exact keys: math, list, rev, logic. Do not add markdown fences or extra text.\n"
        f"1) math: compute (({a} * {b}) - {c}) mod {mod_n} as an integer.\n"
        f"2) list: from {nums}, keep only numbers strictly greater than {threshold}, "
        "sorted descending, as a JSON integer array.\n"
        f'3) rev: reverse the string "{token}" exactly as a string.\n'
        f'4) logic: given x={x}, y={y}, return "ALPHA" if (x>y and (x-y) is even); '
        'else "BETA" if (x<=y and x+y>=50); else "GAMMA".'
    )

    expected = {
        "math": arith_value,
        "list": filtered_desc,
        "rev": reversed_token,
        "logic": logic_label,
    }
    return ProbeCase(prompt=prompt, expected=expected, seed=actual_seed)


def extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if not cleaned:
        return None

    # Strip optional markdown code fences if the model included them
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: find the last balanced-looking JSON object substring
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


@dataclass(frozen=True)
class ScoreResult:
    score: int
    passed_items: tuple[str, ...]
    failed_items: tuple[str, ...]
    parsed_ok: bool


def score_response(response_text: str, expected: dict[str, Any]) -> ScoreResult:
    parsed = extract_json_object(response_text)
    if parsed is None:
        return ScoreResult(
            score=0,
            passed_items=(),
            failed_items=("json_format",),
            parsed_ok=False,
        )

    weights = {
        "math": 25,
        "list": 25,
        "rev": 25,
        "logic": 25,
    }
    passed: list[str] = []
    failed: list[str] = []
    total = 0

    for key, weight in weights.items():
        actual = parsed.get(key)
        target = expected[key]
        if key == "rev" and isinstance(actual, str):
            ok = actual.strip() == target
        elif key == "logic" and isinstance(actual, str):
            ok = actual.strip().upper() == target
        else:
            ok = actual == target and type(actual) is type(target)

        if ok:
            total += weight
            passed.append(key)
        else:
            failed.append(key)

    return ScoreResult(
        score=total,
        passed_items=tuple(passed),
        failed_items=tuple(failed),
        parsed_ok=True,
    )
