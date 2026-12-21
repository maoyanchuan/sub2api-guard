import json
import unittest

from app.probes import generate_probe, score_response


class ProbesTest(unittest.TestCase):
    def test_deterministic_generation_and_perfect_score(self) -> None:
        probe1 = generate_probe(seed=123456)
        probe2 = generate_probe(seed=123456)
        self.assertEqual(probe1.prompt, probe2.prompt)
        self.assertEqual(probe1.expected, probe2.expected)

        answer = json.dumps(probe1.expected)
        result = score_response(answer, probe1.expected)
        self.assertTrue(result.parsed_ok)
        self.assertEqual(result.score, 100)
        self.assertEqual(result.failed_items, ())

    def test_markdown_fence_is_accepted(self) -> None:
        probe = generate_probe(seed=654321)
        fenced = f"```json\n{json.dumps(probe.expected)}\n```"
        result = score_response(fenced, probe.expected)
        self.assertTrue(result.parsed_ok)
        self.assertEqual(result.score, 100)

    def test_partial_and_invalid_responses(self) -> None:
        probe = generate_probe(seed=777777)
        wrong = dict(probe.expected)
        wrong["math"] = probe.expected["math"] + 1
        partial = score_response(json.dumps(wrong), probe.expected)
        self.assertTrue(partial.parsed_ok)
        self.assertEqual(partial.score, 75)
        self.assertEqual(partial.failed_items, ("math",))

        invalid = score_response("sorry I cannot help with that", probe.expected)
        self.assertFalse(invalid.parsed_ok)
        self.assertEqual(invalid.score, 0)
        self.assertEqual(invalid.failed_items, ("json_format",))

    def test_different_seeds_produce_different_prompts(self) -> None:
        p1 = generate_probe(seed=100001)
        p2 = generate_probe(seed=100002)
        self.assertNotEqual(p1.prompt, p2.prompt)


if __name__ == "__main__":
    unittest.main()
