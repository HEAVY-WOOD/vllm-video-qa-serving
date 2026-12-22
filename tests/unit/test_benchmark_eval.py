from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from benchmarks.run_unified_eval import (
    extract_option_letter,
    load_longvideobench,
    load_video_mme,
    queue_delta,
    queue_snapshot,
    summarize_records,
)


class BenchmarkEvalTests(unittest.TestCase):
    def test_extract_option_letter(self) -> None:
        self.assertEqual(extract_option_letter("The best answer is C.", 4), "C")
        self.assertEqual(extract_option_letter("Answer: B because ...", 4), "B")
        self.assertEqual(extract_option_letter("D", 4), "D")
        self.assertIsNone(extract_option_letter("The answer is H", 4))

    def test_queue_delta_is_exact_for_one_new_sample(self) -> None:
        before = {"count": 2.0, "sum_seconds": 0.25}
        after = {"count": 3.0, "sum_seconds": 0.40}
        value, attribution = queue_delta(before, after)
        self.assertAlmostEqual(value or 0.0, 150.0)
        self.assertEqual(attribution, "single_request_counter_delta")

    def test_queue_snapshot(self) -> None:
        text = 'videoqa_worker_queue_wait_seconds_count{worker_id="worker-0"} 3\nvideoqa_worker_queue_wait_seconds_sum{worker_id="worker-0"} 0.4\n'
        self.assertEqual(queue_snapshot(text, "worker-0"), {"count": 3.0, "sum_seconds": 0.4})

    def test_loaders_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "videos").mkdir()
            (root / "videos" / "vid.mp4").write_bytes(b"synthetic")
            (root / "lvb_val.json").write_text(json.dumps([
                {
                    "id": "lvb-1",
                    "video_id": "vid",
                    "video_path": "vid.mp4",
                    "question": "What?",
                    "candidates": ["one", "two"],
                    "correct_choice": 1,
                    "duration_group": 15,
                }
            ]), encoding="utf-8")
            lvb = load_longvideobench(root)
            self.assertEqual(lvb[0].answer, "B")
            (root / "mme.json").write_text(json.dumps([
                {
                    "video_id": "vid",
                    "duration": "short",
                    "domain": "Knowledge",
                    "questions": [{
                        "question_id": "mme-1",
                        "question": "What?",
                        "options": ["A", "B"],
                        "answer": "A",
                    }],
                }
            ]), encoding="utf-8")
            mme = load_video_mme(root, "mme.json")
            self.assertEqual(mme[0].sample_id, "mme-1")
            summary = summarize_records([
                {"correct": True, "ttft_ms": 10.0, "total_ms": 20.0, "queue_wait_ms": 1.0, "prefix_cache_queries": 10, "prefix_hit_tokens": 8, "mm_cache_queries": 2, "mm_cache_hits": 2, "gpu_peak_used_mb": 100.0},
                {"correct": False, "ttft_ms": 20.0, "total_ms": 30.0, "queue_wait_ms": 3.0, "prefix_cache_queries": 10, "prefix_hit_tokens": 2, "mm_cache_queries": 2, "mm_cache_hits": 1, "gpu_peak_used_mb": 120.0},
            ])
            self.assertEqual(summary["accuracy"], 0.5)
            self.assertEqual(summary["prefix_cache_hit_ratio"], 0.5)
            self.assertEqual(summary["mm_cache_hit_ratio"], 0.75)


if __name__ == "__main__":
    unittest.main()
