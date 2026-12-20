#!/usr/bin/env python3
"""Final online acceptance for a running dual-worker gateway."""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx


class AcceptanceError(RuntimeError):
    pass


def parse_sse(body: str) -> dict[str, Any]:
    event = ""
    meta = None
    metrics = None
    done = False
    tokens = 0
    errors: list[dict[str, Any]] = []
    for line in body.splitlines():
        if line.startswith("event: "):
            event = line[7:]
            continue
        if not line.startswith("data: "):
            continue
        try:
            payload = json.loads(line[6:])
        except json.JSONDecodeError:
            continue
        if event == "meta":
            meta = payload
        elif event == "metrics":
            metrics = payload.get("metrics")
        elif event == "token":
            tokens += 1
        elif event == "done":
            done = True
        elif event == "error":
            errors.append(payload)
    if meta is None or metrics is None or not done or errors:
        raise AcceptanceError(f"invalid SSE response: {body[:500]}")
    return {"meta": meta, "metrics": metrics, "tokens": tokens}


async def create_session(client: httpx.AsyncClient, video_id: str, model: str) -> dict[str, Any]:
    response = await client.post(
        "/v1/sessions", json={"video_id": video_id, "model": model}
    )
    if response.status_code != 201:
        raise AcceptanceError(f"session creation failed: {response.status_code} {response.text}")
    return response.json()


async def turn(
    client: httpx.AsyncClient, session_id: str, question: str, max_tokens: int = 16
) -> dict[str, Any]:
    response = await client.post(
        f"/v1/sessions/{session_id}/turns",
        json={"question": question, "max_tokens": max_tokens, "temperature": 0.1},
    )
    if response.status_code != 200:
        raise AcceptanceError(f"turn failed: {response.status_code} {response.text}")
    parsed = parse_sse(response.text)
    parsed["status_code"] = response.status_code
    return parsed


async def main(args: argparse.Namespace) -> None:
    video_path = Path(args.video).expanduser().resolve()
    if not video_path.is_file():
        raise AcceptanceError(f"video does not exist: {video_path}")
    timeout = httpx.Timeout(args.timeout, connect=10.0)
    started = time.perf_counter()
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout) as client:
        ready = await client.get("/readyz")
        if ready.status_code != 200:
            raise AcceptanceError(f"gateway is not ready: {ready.status_code} {ready.text}")
        ready_payload = ready.json()
        ready_workers = [
            value for value in ready_payload.get("detail", "").split("ready_workers=", 1)[-1].split(",")
            if value
        ]
        if len(ready_workers) < args.expected_workers:
            raise AcceptanceError(f"expected {args.expected_workers} ready workers: {ready_payload}")

        with video_path.open("rb") as handle:
            upload = await client.post(
                "/v1/videos",
                files={"file": (video_path.name, handle, "video/mp4")},
            )
        if upload.status_code != 201:
            raise AcceptanceError(f"upload failed: {upload.status_code} {upload.text}")
        video = upload.json()
        session = await create_session(client, video["video_id"], args.model)
        first = await turn(client, session["session_id"], "What is shown in the video?")
        second = await turn(client, session["session_id"], "What color is the object?")
        if first["meta"]["worker_id"] != session["worker_id"]:
            raise AcceptanceError("first turn did not preserve session affinity")
        if second["meta"]["worker_id"] != session["worker_id"]:
            raise AcceptanceError("second turn did not preserve session affinity")
        cache = second["metrics"].get("cache", {})
        if cache.get("prefix_cache_queries") is None or cache.get("mm_cache_queries") is None:
            raise AcceptanceError(f"APC metrics are missing: {second['metrics']}")

        sessions = [await create_session(client, video["video_id"], args.model) for _ in range(args.concurrency)]
        concurrent_started = time.perf_counter()
        concurrent = await asyncio.gather(
            *(turn(client, item["session_id"], "What color is it?", max_tokens=8) for item in sessions)
        )
        concurrent_wall_ms = (time.perf_counter() - concurrent_started) * 1000
        workers_seen = [item["meta"]["worker_id"] for item in concurrent]
        if not all(item["status_code"] == 200 for item in concurrent):
            raise AcceptanceError(f"concurrent requests failed: {concurrent}")

        metrics_response = await client.get("/metrics")
        if metrics_response.status_code != 200:
            raise AcceptanceError("gateway metrics endpoint failed")
        metrics_text = metrics_response.text
        required_metrics = ["videoqa_worker_queue_wait_seconds", "videoqa_worker_active_requests"]
        missing = [name for name in required_metrics if name not in metrics_text]
        if missing:
            raise AcceptanceError(f"missing gateway metrics: {missing}")

        print(json.dumps({
            "status": "accepted",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "ready_workers": ready_workers,
            "video_id": video["video_id"],
            "session_id": session["session_id"],
            "affinity_worker": session["worker_id"],
            "first_turn": first,
            "second_turn": second,
            "concurrency_requests": len(concurrent),
            "concurrency_workers": workers_seen,
            "concurrency_wall_ms": round(concurrent_wall_ms, 1),
            "metrics_checked": required_metrics,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--video", required=True)
    parser.add_argument("--model", default="qwen2.5-vl-7b-instruct")
    parser.add_argument("--expected-workers", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=180.0)
    asyncio.run(main(parser.parse_args()))
