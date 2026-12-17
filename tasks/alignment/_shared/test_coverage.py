import json
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from coverage import DetailScores, compare, jobs, replay


class CoverageTests(unittest.TestCase):
    def test_attributes_before_id_and_zero(self):
        page = DetailScores()
        page.feed('<td title="score and uncertainty" data-benchmark="test_v3">.000</td>')
        self.assertEqual(page.scores, {"test_v3": ".000"})

    def test_snapshot_contains_each_website_state_and_each_modality(self):
        rows = list(jobs())
        self.assertEqual(len({(r["model"], r["benchmark"], r["version"]) for r in rows}), 396)
        self.assertEqual(Counter(r["website_status"] for r in rows),
                         {"published": 374, "missing": 20, "X": 2})
        path = Path(__file__).resolve().parents[1] / "fixed-layer-full.jsonl"
        report = list(compare(rows, [json.loads(line) for line in path.read_text().splitlines()]))
        self.assertEqual(Counter(r["comparison"] for r in report), {"matches_display": 12, "pending": 384})
        self.assertTrue(all(r["activations"] == "reuse_fp32" for r in report if r["local_score"] is not None))

    def test_reject_split_version_and_duplicate(self):
        first, *rest = jobs()
        record = dict(first, scope="official_full", score=0.)
        for group in ([dict(record, scope="holdout")], [dict(record, version=999)], [record, record]):
            with self.assertRaises(ValueError):
                list(compare([first], group))
        self.assertEqual(list(compare([first], [record]))[0]["comparison"], "different")

    def test_numeric_local_with_missing_website(self):
        job = next(j for j in jobs() if j["website_status"] == "X")
        result, = compare([job], [dict(job, scope="official_full", score=0.)])
        self.assertEqual(result["comparison"], "no_numeric_reference")
        self.assertIsNone(result["delta"])

    def test_native_language_replay_checks_version_before_loading_weights(self):
        job = next(j for j in jobs() if j["benchmark"] == "syntaxgym-cleft")
        upstream = Mock()
        benchmark = upstream.load_benchmark.return_value
        benchmark.version = 2
        with patch("importlib.import_module", return_value=upstream):
            with self.assertRaisesRegex(ValueError, "version|differs"):
                replay(job)
            upstream.load_model.assert_not_called()
            benchmark.version = job["version"]
            benchmark.return_value = 0.0
            record = replay(job)
        benchmark.assert_called_once_with(upstream.load_model.return_value)
        self.assertEqual((record["scope"], record["score"]), ("official_full", 0.0))
