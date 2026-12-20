#!/usr/bin/env python3
"""Small async SSE probe for the stage-10 dual-worker gateway."""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any

import httpx


async def create_session(client: httpx.AsyncClient, video_id: str, model: str) -> dict[str, Any]:
    response = await client.post(
        "/v1/sessions", json={"video_id": video_id, "model": model}
    )
    response.raise_for_status()
    return response.json()


async def run_turn(
    client: httpx.AsyncClient, session: dict[str, Any], question: str, max_tokens: int
) -> dict[str, Any]:
    session_id = session["session_id"]
    event = ""
    meta: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    errors: list[dict[str, Any]] = []
    tokens = 0
    started = time.perf_counter()
    async with client.stream(
        "POST",
        f"/v1/sessions/{session_id}/turns",
        json={"question": question, "max_tokens": max_tokens, "temperature": 0.1},
    ) as response:
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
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
                elif event == "error":
                    errors.append(payload)
    return {
        "session_id": session_id,
        "assigned_worker": session["worker_id"],
        "status": response.status_code,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "meta_worker": (meta or {}).get("worker_id"),
        "tokens": tokens,
        "metrics": metrics,
        "errors": errors,
    }


async def main(args: argparse.Namespace) -> None:
    timeout = httpx.Timeout(args.timeout, connect=10.0)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout) as client:
        sessions = [
            await create_session(client, args.video_id, args.model)
            for _ in range(args.requests)
        ]
        started = time.perf_counter()
        results = await asyncio.gather(
            *(run_turn(client, session, args.question, args.max_tokens) for session in sessions)
        )
        print(json.dumps({
            "sessions": sessions,
            "wall_ms": round((time.perf_counter() - started) * 1000, 1),
            "results": results,
            "ready": (await client.get("/readyz")).json(),
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--model", default="qwen2.5-vl-7b-instruct")
    parser.add_argument("--requests", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=8)
    parser.add_argument("--question", default="What color is the object?")
    parser.add_argument("--timeout", type=float, default=180.0)
    asyncio.run(main(parser.parse_args()))
