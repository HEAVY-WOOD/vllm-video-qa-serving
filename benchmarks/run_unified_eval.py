#!/usr/bin/env python3
"""Unified quality and serving-metrics evaluator for LongVideoBench and Video-MME.

The evaluator deliberately talks to the existing Gateway HTTP/SSE contract. It
keeps the benchmark answer score and serving observations in the same JSONL
record so a later report can slice both dimensions by dataset, duration, domain,
worker, or session mode.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import httpx

try:
    import yaml
except ImportError:  # pragma: no cover - only used for optional worker->GPU mapping
    yaml = None


LETTERS = "ABCDEFGH"


@dataclass(frozen=True)
class BenchmarkSample:
    dataset: str
    sample_id: str
    video_id: str
    video_path: Path
    question: str
    choices: tuple[str, ...]
    answer: str | None
    metadata: dict[str, Any] = field(default_factory=dict)
    subtitle_path: Path | None = None

    @property
    def group_id(self) -> str:
        return f"{self.dataset}:{self.video_id}"


@dataclass
class MemorySample:
    monotonic: float
    by_gpu: dict[int, dict[str, float]]


class GpuMemorySampler:
    """Best-effort local nvidia-smi sampler.

    The benchmark can still run when nvidia-smi is unavailable. In that case the
    report records null memory fields and an explicit warning.
    """

    def __init__(self, interval_seconds: float = 0.2) -> None:
        self.interval_seconds = max(0.05, interval_seconds)
        self.samples: list[MemorySample] = []
        self.available = True
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @staticmethod
    def _read_once() -> dict[int, dict[str, float]]:
        command = [
            "nvidia-smi",
            "--query-gpu=index,memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader,nounits",
        ]
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
        result: dict[int, dict[str, float]] = {}
        for line in completed.stdout.splitlines():
            fields = [item.strip() for item in line.split(",")]
            if len(fields) != 4:
                continue
            try:
                index = int(fields[0])
                result[index] = {
                    "used_mb": float(fields[1]),
                    "total_mb": float(fields[2]),
                    "utilization_pct": float(fields[3]),
                }
            except ValueError:
                continue
        return result

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                current = self._read_once()
                with self._lock:
                    self.samples.append(MemorySample(time.perf_counter(), current))
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                self.available = False
                self.error = f"{type(exc).__name__}: {exc}"
                return
            self._stop.wait(self.interval_seconds)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="gpu-memory-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def window(self, started: float, ended: float, gpu_index: int | None) -> dict[str, float | None]:
        with self._lock:
            samples = list(self.samples)
        if gpu_index is None:
            return {"gpu_index": None, "start_used_mb": None, "end_used_mb": None, "peak_used_mb": None, "total_mb": None, "peak_utilization_pct": None}
        selected = [sample.by_gpu[gpu_index] for sample in samples if started <= sample.monotonic <= ended and gpu_index in sample.by_gpu]
        before = [sample.by_gpu[gpu_index] for sample in samples if sample.monotonic < started and gpu_index in sample.by_gpu]
        after = [sample.by_gpu[gpu_index] for sample in samples if sample.monotonic > ended and gpu_index in sample.by_gpu]
        if not selected:
            selected = ([before[-1]] if before else []) + ([after[0]] if after else [])
        if not selected:
            return {"gpu_index": gpu_index, "start_used_mb": None, "end_used_mb": None, "peak_used_mb": None, "total_mb": None, "peak_utilization_pct": None}
        start_used = before[-1]["used_mb"] if before else selected[0]["used_mb"]
        end_used = after[0]["used_mb"] if after else selected[-1]["used_mb"]
        return {
            "gpu_index": gpu_index,
            "start_used_mb": round(start_used, 1),
            "end_used_mb": round(end_used, 1),
            "peak_used_mb": round(max(item["used_mb"] for item in selected), 1),
            "total_mb": round(selected[-1]["total_mb"], 1),
            "peak_utilization_pct": round(max(item["utilization_pct"] for item in selected), 1),
        }


def _json_load(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _resolve_video(root: Path, raw: dict[str, Any], video_dir: Path | None = None) -> Path:
    explicit = raw.get("video_path") or raw.get("video") or raw.get("video_file")
    candidates: list[Path] = []
    if explicit:
        explicit_path = Path(str(explicit))
        candidates.extend([root / explicit_path, explicit_path])
        if video_dir:
            candidates.append(video_dir / explicit_path)
    video_id = str(raw.get("video_id") or raw.get("videoID") or raw.get("id") or "")
    stems = [video_id]
    if explicit:
        stems.append(Path(str(explicit)).stem)
    bases = [video_dir] if video_dir else []
    bases.extend([root / "videos", root / "video", root])
    for base in bases:
        if base is None:
            continue
        for stem in stems:
            if not stem:
                continue
            for suffix in ("", ".mp4", ".mkv", ".webm", ".mov"):
                candidates.append(base / f"{stem}{suffix}")
    seen: set[Path] = set()
    for candidate in candidates:
        candidate = candidate.expanduser()
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        f"video file not found for video_id={video_id!r}; checked "
        + ", ".join(str(item) for item in candidates[:12])
    )


def _resolve_subtitle(root: Path, raw: dict[str, Any]) -> Path | None:
    explicit = raw.get("subtitle_path") or raw.get("subtitle") or raw.get("subtitle_file")
    if not explicit:
        return None
    path = Path(str(explicit))
    for candidate in (root / path, root / "subtitles" / path, path):
        if candidate.is_file():
            return candidate.resolve()
    return None


def _letters_for(choices: Sequence[str]) -> tuple[str, ...]:
    if len(choices) > len(LETTERS):
        raise ValueError(f"at most {len(LETTERS)} choices are supported, got {len(choices)}")
    return tuple(LETTERS[index] for index in range(len(choices)))


def _normalize_choice_text(value: Any) -> str:
    text = str(value).strip()
    return re.sub(r"^[A-H][\.)\]:]\s*", "", text, flags=re.IGNORECASE)


def load_longvideobench(root: Path, annotation_file: str = "lvb_val.json", limit: int | None = None) -> list[BenchmarkSample]:
    rows = _json_load(root / annotation_file)
    if not isinstance(rows, list):
        raise ValueError(f"LongVideoBench annotation must be a JSON list: {root / annotation_file}")
    samples: list[BenchmarkSample] = []
    for row in rows[:limit] if limit else rows:
        if not isinstance(row, dict):
            continue
        choices = tuple(_normalize_choice_text(item) for item in row.get("candidates", []))
        if not choices:
            continue
        correct = row.get("correct_choice")
        answer = None
        if isinstance(correct, int) and 0 <= correct < len(choices):
            answer = LETTERS[correct]
        sample_id = str(row.get("id") or row.get("question_id") or f"{row.get('video_id', 'video')}-{len(samples)}")
        samples.append(
            BenchmarkSample(
                dataset="longvideobench",
                sample_id=sample_id,
                video_id=str(row.get("video_id") or sample_id),
                video_path=_resolve_video(root, row),
                question=str(row.get("question", "")),
                choices=choices,
                answer=answer,
                subtitle_path=_resolve_subtitle(root, row),
                metadata={
                    "duration": row.get("duration"),
                    "duration_group": row.get("duration_group"),
                    "topic_category": row.get("topic_category"),
                    "question_category": row.get("question_category"),
                    "level": row.get("level"),
                    "type": row.get("type"),
                },
            )
        )
    return samples


def _flatten_video_mme_rows(payload: Any) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    if not isinstance(payload, list):
        raise ValueError("Video-MME annotation must be a JSON list")
    for video_row in payload:
        if not isinstance(video_row, dict):
            continue
        questions = video_row.get("questions")
        if isinstance(questions, list):
            for question in questions:
                if isinstance(question, dict):
                    merged = dict(video_row)
                    merged.update(question)
                    yield video_row, merged
        else:
            yield video_row, video_row


def load_video_mme(root: Path, annotation_file: str = "test.json", video_dir: Path | None = None, limit: int | None = None) -> list[BenchmarkSample]:
    rows = _json_load(root / annotation_file)
    samples: list[BenchmarkSample] = []
    for parent, row in _flatten_video_mme_rows(rows):
        if limit is not None and len(samples) >= limit:
            break
        options = row.get("options") or row.get("choices") or row.get("candidates") or []
        if isinstance(options, dict):
            options = [options[key] for key in sorted(options)]
        choices = tuple(_normalize_choice_text(item) for item in options)
        if not choices:
            continue
        answer_value = row.get("answer") or row.get("correct_choice") or row.get("label")
        answer: str | None = None
        if isinstance(answer_value, int) and 0 <= answer_value < len(choices):
            answer = LETTERS[answer_value]
        elif answer_value is not None:
            match = re.search(r"[A-H]", str(answer_value).upper())
            if match and LETTERS.index(match.group(0)) < len(choices):
                answer = match.group(0)
        sample_id = str(row.get("question_id") or row.get("id") or f"{row.get('video_id') or row.get('videoID', 'video')}-{len(samples)}")
        video_id = str(row.get("video_id") or row.get("videoID") or parent.get("video_id") or parent.get("videoID") or row.get("video") or sample_id)
        video_row_for_path = dict(parent)
        video_row_for_path.update(row)
        samples.append(
            BenchmarkSample(
                dataset="video-mme",
                sample_id=sample_id,
                video_id=video_id,
                video_path=_resolve_video(root, video_row_for_path, video_dir=video_dir),
                question=str(row.get("question", "")),
                choices=choices,
                answer=answer,
                subtitle_path=_resolve_subtitle(root, video_row_for_path),
                metadata={
                    "duration": row.get("duration") or parent.get("duration"),
                    "domain": row.get("domain") or parent.get("domain"),
                    "sub_category": row.get("sub_category") or parent.get("sub_category"),
                    "task_type": row.get("task_type") or parent.get("task_type"),
                    "duration_type": row.get("duration") or parent.get("duration"),
                },
            )
        )
    return samples


def _subtitle_text(path: Path | None, max_chars: int) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        if path.suffix.lower() == ".srt":
            values = []
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if not stripped or stripped.isdigit() or "-->" in stripped:
                    continue
                values.append(stripped)
            text = " ".join(values)
        elif path.suffix.lower() == ".jsonl":
            values = []
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    values.append(str(item.get("text") or item.get("line") or ""))
            text = " ".join(values)
        else:
            payload = _json_load(path)
            if isinstance(payload, list):
                values = []
                for item in payload:
                    if isinstance(item, dict):
                        values.append(str(item.get("text") or item.get("line") or ""))
                    else:
                        values.append(str(item))
                text = " ".join(values)
            else:
                text = str(payload)
    except (OSError, UnicodeError, ValueError):
        return ""
    return text[:max_chars]


def build_prompt(sample: BenchmarkSample, subtitle_mode: str, max_subtitle_chars: int) -> str:
    pieces: list[str] = []
    if subtitle_mode == "all":
        subtitle = _subtitle_text(sample.subtitle_path, max_subtitle_chars)
        if subtitle:
            pieces.append("This video's subtitles are listed below:\n" + subtitle)
    pieces.append("Select the best answer to the following multiple-choice question based on the video.")
    pieces.append(sample.question)
    pieces.extend(f"{letter}. {choice}" for letter, choice in zip(_letters_for(sample.choices), sample.choices))
    pieces.append("Respond with only the letter of the correct option.")
    return "\n".join(pieces)


def extract_option_letter(text: str, choice_count: int) -> str | None:
    if not text or choice_count < 1:
        return None
    allowed = LETTERS[:choice_count]
    upper = text.upper()
    patterns = [
        r"(?:THE\s+)?(?:BEST\s+)?(?:ANSWER|OPTION|CHOICE)\s*(?:IS|:|=)?\s*[\(\[]?([A-H])\b",
        r"\b([A-H])\s*[\.)\]:]",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, upper):
            if match.group(1) in allowed:
                return match.group(1)
    for match in re.finditer(r"\b([A-H])\b", upper):
        if match.group(1) in allowed:
            return match.group(1)
    return None


def _parse_labels(raw: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    for key, value in re.findall(r'(\w+)="((?:\\.|[^"\\])*)"', raw):
        labels[key] = value.replace('\\"', '"')
    return labels


def _metric_value(text: str, metric_name: str, labels: dict[str, str] | None = None) -> float | None:
    labels = labels or {}
    escaped = re.escape(metric_name)
    for line in text.splitlines():
        match = re.match(rf"^{escaped}(?:\{{([^}}]*)\}})?\s+([-+0-9.eE]+)$", line.strip())
        if not match:
            continue
        current = _parse_labels(match.group(1) or "")
        if any(current.get(key) != value for key, value in labels.items()):
            continue
        try:
            return float(match.group(2))
        except ValueError:
            return None
    return None


def queue_snapshot(text: str, worker_id: str) -> dict[str, float | None]:
    return {
        "count": _metric_value(text, "videoqa_worker_queue_wait_seconds_count", {"worker_id": worker_id}),
        "sum_seconds": _metric_value(text, "videoqa_worker_queue_wait_seconds_sum", {"worker_id": worker_id}),
    }


def queue_delta(before: dict[str, float | None], after: dict[str, float | None]) -> tuple[float | None, str]:
    before_count = before.get("count")
    after_count = after.get("count")
    before_sum = before.get("sum_seconds")
    after_sum = after.get("sum_seconds")
    if None in (before_count, after_count, before_sum, after_sum):
        return None, "unavailable"
    count_delta = float(after_count) - float(before_count)
    sum_delta = float(after_sum) - float(before_sum)
    if count_delta == 1:
        return max(0.0, sum_delta) * 1000.0, "single_request_counter_delta"
    if count_delta > 1:
        return None, "ambiguous_counter_delta"
    return None, "no_new_observation"


def percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(ordered[low])
    return float(ordered[low] + (ordered[high] - ordered[low]) * (position - low))


def _safe_ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _finite_values(records: Iterable[dict[str, Any]], key: str) -> list[float]:
    values = []
    for record in records:
        value = record.get(key)
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            values.append(float(value))
    return values


def summarize_records(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    scored = [record for record in records if record.get("correct") is not None]
    correct = sum(1 for record in scored if record.get("correct") is True)
    prefix_queries = sum(float(record.get("prefix_cache_queries") or 0) for record in records)
    prefix_hits = sum(float(record.get("prefix_hit_tokens") or 0) for record in records)
    mm_queries = sum(float(record.get("mm_cache_queries") or 0) for record in records)
    mm_hits = sum(float(record.get("mm_cache_hits") or 0) for record in records)
    ttft = _finite_values(records, "ttft_ms")
    total = _finite_values(records, "total_ms")
    queue = _finite_values(records, "queue_wait_ms")
    memory = _finite_values(records, "gpu_peak_used_mb")
    return {
        "samples": len(records),
        "scored_samples": len(scored),
        "errors": sum(1 for record in records if record.get("error")),
        "accuracy": _safe_ratio(correct, len(scored)),
        "correct": correct,
        "ttft_ms": {"p50": percentile(ttft, 0.50), "p95": percentile(ttft, 0.95), "mean": statistics.fmean(ttft) if ttft else None},
        "total_ms": {"p50": percentile(total, 0.50), "p95": percentile(total, 0.95), "mean": statistics.fmean(total) if total else None},
        "queue_wait_ms": {"p50": percentile(queue, 0.50), "p95": percentile(queue, 0.95), "mean": statistics.fmean(queue) if queue else None, "observed_samples": len(queue)},
        "prefix_cache_hit_ratio": _safe_ratio(prefix_hits, prefix_queries),
        "prefix_cache_queries": int(prefix_queries),
        "prefix_hit_tokens": int(prefix_hits),
        "mm_cache_hit_ratio": _safe_ratio(mm_hits, mm_queries),
        "mm_cache_queries": int(mm_queries),
        "mm_cache_hits": int(mm_hits),
        "gpu_peak_used_mb": {"p50": percentile(memory, 0.50), "p95": percentile(memory, 0.95), "max": max(memory) if memory else None},
    }


def group_summary(records: Sequence[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        value = record.get(key) if key == "turn_index" else record.get("metadata", {}).get(key)
        if value is None:
            continue
        groups[str(value)].append(record)
    return {name: summarize_records(items) for name, items in sorted(groups.items())}


def render_report(summary: dict[str, Any]) -> str:
    lines = [
        "# Unified Video QA Benchmark Report",
        "",
        f"Generated at: `{summary['generated_at']}`",
        f"Gateway: `{summary['base_url']}`",
        f"Model: `{summary['model']}`",
        f"Session mode: `{summary['session_mode']}`",
        f"Concurrency: `{summary['concurrency']}`",
        "",
        "## Scope and interpretation",
        "",
        "- Accuracy is exact option-letter accuracy on labeled validation annotations.",
        "- TTFT is measured at the benchmark client from request start to the first non-empty SSE token.",
        "- APC and multimodal cache ratios come from the gateway SSE metrics, which are based on vLLM counter deltas.",
        "- Queue wait is exact only when a request observes one new gateway histogram sample. Concurrent runs report ambiguous samples separately.",
        "- GPU memory is sampled with `nvidia-smi` on the host running this evaluator. A missing sampler leaves memory fields null.",
        "- `per-video` session mode is a serving/cache workload. Its accuracy is not directly comparable to the independent-session benchmark protocol because prior turns are included in history.",
        "",
        "## Aggregate queue wait",
        "",
        f"The evaluation window observed `{summary['queue_wait_aggregate']['samples']}` queue histogram samples with total wait `{summary['queue_wait_aggregate']['sum_ms']} ms` and mean wait `{summary['queue_wait_aggregate']['mean_ms'] if summary['queue_wait_aggregate']['mean_ms'] is not None else 'n/a'} ms`.",
        "",
        "| Worker | Samples | Sum ms | Mean ms |",
        "|---|---:|---:|---:|",
    ]
    for worker_id, item in summary["queue_wait_aggregate"].get("by_worker", {}).items():
        lines.append(f"| {worker_id} | {item['samples']} | {item['sum_ms']} | {item['mean_ms'] if item['mean_ms'] is not None else 'n/a'} |")
    lines.extend([
        "",
        "",
        "## Dataset summary",
        "",
        "| Dataset | Samples | Accuracy | TTFT p50 ms | TTFT p95 ms | APC hit ratio | MM hit ratio | Queue p50 ms | GPU peak p95 MB | Errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for dataset, item in summary["datasets"].items():
        lines.append(
            f"| {dataset} | {item['samples']} | {item['accuracy'] if item['accuracy'] is not None else 'n/a'} | "
            f"{item['ttft_ms']['p50'] if item['ttft_ms']['p50'] is not None else 'n/a'} | "
            f"{item['ttft_ms']['p95'] if item['ttft_ms']['p95'] is not None else 'n/a'} | "
            f"{item['prefix_cache_hit_ratio'] if item['prefix_cache_hit_ratio'] is not None else 'n/a'} | "
            f"{item['mm_cache_hit_ratio'] if item['mm_cache_hit_ratio'] is not None else 'n/a'} | "
            f"{item['queue_wait_ms']['p50'] if item['queue_wait_ms']['p50'] is not None else 'n/a'} | "
            f"{item['gpu_peak_used_mb']['p95'] if item['gpu_peak_used_mb']['p95'] is not None else 'n/a'} | {item['errors']} |"
        )
    lines.extend(["", "## Breakdown", ""])
    for dataset, item in summary["datasets"].items():
        lines.append(f"### {dataset}")
        lines.append("")
        for dimension, groups in item.get("breakdown", {}).items():
            if not groups:
                continue
            lines.append(f"#### By {dimension}")
            lines.append("")
            lines.append("| Group | Samples | Accuracy | TTFT p50 ms | APC hit ratio | Queue p50 ms |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for name, group in groups.items():
                lines.append(
                    f"| {name} | {group['samples']} | {group['accuracy'] if group['accuracy'] is not None else 'n/a'} | "
                    f"{group['ttft_ms']['p50'] if group['ttft_ms']['p50'] is not None else 'n/a'} | "
                    f"{group['prefix_cache_hit_ratio'] if group['prefix_cache_hit_ratio'] is not None else 'n/a'} | "
                    f"{group['queue_wait_ms']['p50'] if group['queue_wait_ms']['p50'] is not None else 'n/a'} |"
                )
            lines.append("")
    lines.extend([
        "## Reproducibility",
        "",
        "The raw per-sample records are stored in `results.jsonl` beside this report. The evaluator does not download benchmark data automatically. Pass local dataset roots and use the official validation annotations. LongVideoBench and Video-MME have non-commercial or research-only data restrictions, so the dataset files are intentionally kept outside the repository.",
        "",
    ])
    return "\n".join(lines)


class UnifiedEvaluator:
    def __init__(self, args: argparse.Namespace, samples: list[BenchmarkSample], gpu_map: dict[str, int]) -> None:
        self.args = args
        self.samples = samples
        self.gpu_map = gpu_map
        timeout = httpx.Timeout(args.timeout, connect=15.0)
        self.client = httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=timeout)
        self.uploaded: dict[Path, dict[str, Any]] = {}
        self.upload_lock = asyncio.Lock()
        self.sampler = GpuMemorySampler(args.memory_sample_ms / 1000.0)
        self.run_metrics_before = ""
        self.run_metrics_after = ""

    async def close(self) -> None:
        await self.client.aclose()

    async def _gateway_metrics(self) -> str:
        try:
            response = await self.client.get("/metrics")
            if response.status_code == 200:
                return response.text
        except httpx.HTTPError:
            pass
        return ""

    async def _upload(self, path: Path) -> dict[str, Any]:
        path = path.resolve()
        async with self.upload_lock:
            cached = self.uploaded.get(path)
            if cached is not None:
                return cached
            content_type = "video/mp4" if path.suffix.lower() == ".mp4" else "application/octet-stream"
            with path.open("rb") as handle:
                response = await self.client.post("/v1/videos", files={"file": (path.name, handle, content_type)})
            response.raise_for_status()
            payload = response.json()
            self.uploaded[path] = payload
            return payload

    async def _create_session(self, video_id: str) -> dict[str, Any]:
        response = await self.client.post("/v1/sessions", json={"video_id": video_id, "model": self.args.model})
        response.raise_for_status()
        return response.json()

    async def _turn(self, sample: BenchmarkSample, session_id: str) -> dict[str, Any]:
        question = build_prompt(sample, self.args.subtitle_mode, self.args.max_subtitle_chars)
        request_payload = {
            "question": question,
            "max_tokens": self.args.max_tokens,
            "temperature": self.args.temperature,
            "stream": True,
        }
        metrics_before = await self._gateway_metrics()
        started = time.perf_counter()
        first_token_at: float | None = None
        meta_at: float | None = None
        meta: dict[str, Any] = {}
        metrics: dict[str, Any] = {}
        text_parts: list[str] = []
        errors: list[dict[str, Any]] = []
        done = False
        status_code: int | None = None
        try:
            async with self.client.stream("POST", f"/v1/sessions/{session_id}/turns", json=request_payload) as response:
                status_code = response.status_code
                response.raise_for_status()
                event = ""
                async for line in response.aiter_lines():
                    now = time.perf_counter()
                    if line.startswith("event: "):
                        event = line[7:].strip()
                        continue
                    if not line.startswith("data: "):
                        continue
                    try:
                        payload = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
                    if event == "meta":
                        meta = payload
                        meta_at = now
                    elif event == "token":
                        token = str(payload.get("text", ""))
                        if token and first_token_at is None:
                            first_token_at = now
                        text_parts.append(token)
                    elif event == "metrics":
                        metrics = payload.get("metrics") or {}
                    elif event == "done":
                        done = True
                    elif event == "error":
                        errors.append(payload)
        except (httpx.HTTPError, OSError, RuntimeError) as exc:
            errors.append({"code": type(exc).__name__, "message": str(exc)})
        ended = time.perf_counter()
        worker_id = str(meta.get("worker_id") or "")
        metrics_after = await self._gateway_metrics()
        queue_wait, queue_attribution = queue_delta(
            queue_snapshot(metrics_before, worker_id) if worker_id else {},
            queue_snapshot(metrics_after, worker_id) if worker_id else {},
        )
        cache = metrics.get("cache") or {}
        answer_text = "".join(text_parts).strip()
        predicted = extract_option_letter(answer_text, len(sample.choices))
        correct = None if sample.answer is None else predicted == sample.answer
        gpu_index = self.gpu_map.get(worker_id)
        memory = self.sampler.window(started, ended, gpu_index)
        turn_id = str(meta.get("turn_id") or "")
        turn_match = re.search(r"turn_(\d+)$", turn_id)
        turn_index = int(turn_match.group(1)) if turn_match else None
        record: dict[str, Any] = {
            "dataset": sample.dataset,
            "sample_id": sample.sample_id,
            "video_id": sample.video_id,
            "video_path": str(sample.video_path),
            "session_id": session_id,
            "turn_id": turn_id or None,
            "turn_index": turn_index,
            "worker_id": worker_id or None,
            "gpu_index": gpu_index,
            "question": sample.question,
            "choices": list(sample.choices),
            "gold_answer": sample.answer,
            "prediction": predicted,
            "correct": correct,
            "answer_text": answer_text,
            "status_code": status_code,
            "done": done,
            "error": errors[0] if errors else None,
            "metadata": sample.metadata,
            "ttft_ms": round((first_token_at - started) * 1000.0, 3) if first_token_at else None,
            "meta_wait_ms": round((meta_at - started) * 1000.0, 3) if meta_at else None,
            "total_ms": round((ended - started) * 1000.0, 3),
            "queue_wait_ms": round(queue_wait, 3) if queue_wait is not None else None,
            "queue_attribution": queue_attribution,
            "prefix_cache_queries": cache.get("prefix_cache_queries"),
            "prefix_hit_tokens": cache.get("prefix_hit_tokens"),
            "prefix_hit_ratio": cache.get("prefix_hit_ratio"),
            "mm_cache_queries": cache.get("mm_cache_queries"),
            "mm_cache_hits": cache.get("mm_cache_hits"),
            "mm_cache_hit_ratio": cache.get("mm_cache_hit_ratio"),
            "cache_attribution": cache.get("attribution"),
            "gpu_start_used_mb": memory.get("start_used_mb"),
            "gpu_end_used_mb": memory.get("end_used_mb"),
            "gpu_peak_used_mb": memory.get("peak_used_mb"),
            "gpu_total_mb": memory.get("total_mb"),
            "gpu_peak_utilization_pct": memory.get("peak_utilization_pct"),
            "request_id": (metrics.get("request_id") if isinstance(metrics, dict) else None) or meta.get("request_id"),
        }
        return record

    async def _evaluate_independent(self) -> list[dict[str, Any]]:
        semaphore = asyncio.Semaphore(max(1, self.args.concurrency))

        async def run_one(sample: BenchmarkSample) -> dict[str, Any]:
            async with semaphore:
                uploaded = await self._upload(sample.video_path)
                session = await self._create_session(uploaded["video_id"])
                return await self._turn(sample, session["session_id"])

        return await asyncio.gather(*(run_one(sample) for sample in self.samples))

    async def _evaluate_per_video(self) -> list[dict[str, Any]]:
        groups: dict[str, list[BenchmarkSample]] = defaultdict(list)
        for sample in self.samples:
            groups[sample.group_id].append(sample)
        semaphore = asyncio.Semaphore(max(1, self.args.concurrency))

        async def run_group(group: list[BenchmarkSample]) -> list[dict[str, Any]]:
            async with semaphore:
                uploaded = await self._upload(group[0].video_path)
                session = await self._create_session(uploaded["video_id"])
                results = []
                for sample in group:
                    results.append(await self._turn(sample, session["session_id"]))
                return results

        nested = await asyncio.gather(*(run_group(group) for group in groups.values()))
        return [record for group in nested for record in group]

    def aggregate_queue_summary(self, records: Sequence[dict[str, Any]]) -> dict[str, Any]:
        workers = sorted({str(record.get("worker_id")) for record in records if record.get("worker_id")})
        by_worker: dict[str, dict[str, Any]] = {}
        total_count = 0
        total_sum_seconds = 0.0
        for worker_id in workers:
            before = queue_snapshot(self.run_metrics_before, worker_id)
            after = queue_snapshot(self.run_metrics_after, worker_id)
            before_count = before.get("count")
            after_count = after.get("count")
            before_sum = before.get("sum_seconds")
            after_sum = after.get("sum_seconds")
            if None in (before_count, after_count, before_sum, after_sum):
                continue
            count_delta = max(0, int(round(float(after_count) - float(before_count))))
            sum_delta = max(0.0, float(after_sum) - float(before_sum))
            total_count += count_delta
            total_sum_seconds += sum_delta
            by_worker[worker_id] = {
                "samples": count_delta,
                "sum_ms": round(sum_delta * 1000.0, 3),
                "mean_ms": round(sum_delta * 1000.0 / count_delta, 3) if count_delta else None,
            }
        return {
            "samples": total_count,
            "sum_ms": round(total_sum_seconds * 1000.0, 3),
            "mean_ms": round(total_sum_seconds * 1000.0 / total_count, 3) if total_count else None,
            "by_worker": by_worker,
        }

    async def run(self) -> list[dict[str, Any]]:
        self.run_metrics_before = await self._gateway_metrics()
        self.sampler.start()
        try:
            if self.args.session_mode == "per-video":
                records = await self._evaluate_per_video()
            else:
                records = await self._evaluate_independent()
        finally:
            self.sampler.stop()
            self.run_metrics_after = await self._gateway_metrics()
        for record in records:
            record["memory_sampler_available"] = self.sampler.available
            record["memory_sampler_error"] = self.sampler.error
        return records


def load_gpu_map(config_path: str | None, explicit: str | None) -> dict[str, int]:
    mapping: dict[str, int] = {}
    if config_path and yaml is not None and Path(config_path).is_file():
        try:
            payload = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
            for item in payload.get("workers", []):
                worker_id = str(item.get("id"))
                gpu = str(item.get("gpu", ""))
                if gpu.isdigit():
                    mapping[worker_id] = int(gpu)
        except (OSError, ValueError, TypeError):
            pass
    if explicit:
        for item in explicit.split(","):
            if "=" not in item:
                continue
            worker, gpu = item.split("=", 1)
            if gpu.strip().isdigit():
                mapping[worker.strip()] = int(gpu.strip())
    return mapping


def write_outputs(output_dir: Path, records: list[dict[str, Any]], args: argparse.Namespace, sampler_warning: str | None, queue_wait_aggregate: dict[str, Any]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    records_path = output_dir / "results.jsonl"
    with records_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    datasets: dict[str, Any] = {}
    for dataset in sorted({record["dataset"] for record in records}):
        subset = [record for record in records if record["dataset"] == dataset]
        summary = summarize_records(subset)
        breakdown_keys = ["duration", "duration_group", "domain", "sub_category", "task_type", "question_category", "level", "turn_index"]
        summary["breakdown"] = {key: group_summary(subset, key) for key in breakdown_keys}
        datasets[dataset] = summary
    summary_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "model": args.model,
        "session_mode": args.session_mode,
        "concurrency": args.concurrency,
        "subtitle_mode": args.subtitle_mode,
        "datasets": datasets,
        "queue_wait_aggregate": queue_wait_aggregate,
        "records": len(records),
        "warnings": [item for item in [sampler_warning] if item],
    }
    (output_dir / "summary.json").write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(render_report(summary_payload), encoding="utf-8")
    print(json.dumps({"output_dir": str(output_dir), "summary": summary_payload}, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("longvideobench", "video-mme", "all"), default="all")
    parser.add_argument("--longvideobench-root")
    parser.add_argument("--longvideobench-annotations", default="lvb_val.json")
    parser.add_argument("--video-mme-root")
    parser.add_argument("--video-mme-annotations", default="test.json")
    parser.add_argument("--video-mme-video-dir")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--model", default="qwen2.5-vl-7b-instruct")
    parser.add_argument("--server-config")
    parser.add_argument("--gpu-map", help="worker-0=0,worker-1=1")
    parser.add_argument("--session-mode", choices=("independent", "per-video"), default="independent")
    parser.add_argument("--subtitle-mode", choices=("none", "all"), default="none")
    parser.add_argument("--max-subtitle-chars", type=int, default=12000)
    parser.add_argument("--max-tokens", type=int, default=16)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--memory-sample-ms", type=int, default=200)
    parser.add_argument("--output-dir", default="data/benchmarks/latest")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    roots_missing: list[str] = []
    samples: list[BenchmarkSample] = []
    if args.dataset in ("longvideobench", "all"):
        if not args.longvideobench_root:
            roots_missing.append("--longvideobench-root")
        else:
            samples.extend(load_longvideobench(Path(args.longvideobench_root).expanduser(), args.longvideobench_annotations, args.limit))
    if args.dataset in ("video-mme", "all"):
        if not args.video_mme_root:
            roots_missing.append("--video-mme-root")
        else:
            samples.extend(load_video_mme(Path(args.video_mme_root).expanduser(), args.video_mme_annotations, Path(args.video_mme_video_dir).expanduser() if args.video_mme_video_dir else None, args.limit))
    if roots_missing:
        raise SystemExit("missing dataset root arguments: " + ", ".join(roots_missing))
    if not samples:
        raise SystemExit("no benchmark samples loaded")
    gpu_map = load_gpu_map(args.server_config, args.gpu_map)
    async def run_evaluation() -> tuple[list[dict[str, Any]], str | None, dict[str, Any]]:
        evaluator = UnifiedEvaluator(args, samples, gpu_map)
        try:
            records = await evaluator.run()
            warning = evaluator.sampler.error if not evaluator.sampler.available else None
            aggregate_queue = evaluator.aggregate_queue_summary(records)
            return records, warning, aggregate_queue
        finally:
            await evaluator.close()

    records, warning, aggregate_queue = asyncio.run(run_evaluation())
    write_outputs(Path(args.output_dir), records, args, warning, aggregate_queue)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
