from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from videoqa.api.app import create_app
from videoqa.worker.client import VLLMWorkerClient


class DualWorkerRegressionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.data_root = self.root / "data"
        self.config = self.root / "dual.yaml"
        self.config.write_text(
            f"""runtime:\n  data_root: {self.data_root}\nworker_mode: real\nmodel:\n  name: qwen2.5-vl-7b-instruct\n  path: /tmp/model\nworkers:\n  - id: worker-0\n    gpu: \"0\"\n    host: worker-0\n    port: 8101\n  - id: worker-1\n    gpu: \"1\"\n    host: worker-1\n    port: 8102\nrouting:\n  session_affinity: true\n  spillover_on_unhealthy_worker: true\n  max_concurrent_requests_per_worker: 1\n""",
            encoding="utf-8",
        )
        self.health = {"worker-0": True, "worker-1": True}
        self.metric_calls = {"worker-0": 0, "worker-1": 0}
        self.clients: list[httpx.AsyncClient] = []

    def tearDown(self) -> None:
        import asyncio

        async def close_all() -> None:
            for client in self.clients:
                await client.aclose()

        asyncio.run(close_all())
        self.tempdir.cleanup()

    def _factory(self, spec):
        worker_id = spec.worker_id
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/health":
                if not self.health[worker_id]:
                    return httpx.Response(503, text="unavailable")
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/tokenize":
                return httpx.Response(200, json={"count": 10, "max_model_len": 8192})
            if request.url.path == "/metrics":
                self.metric_calls[worker_id] += 1
                scale = self.metric_calls[worker_id]
                return httpx.Response(
                    200,
                    text=(
                        f"vllm:prefix_cache_queries_total {10 * scale}\n"
                        f"vllm:prefix_cache_hits_total {8 * scale}\n"
                        f"vllm:mm_cache_queries_total {scale}\n"
                        f"vllm:mm_cache_hits_total {scale}\n"
                    ),
                )
            body = "\n".join(
                [
                    'data: {"choices":[{"delta":{"content":"ok"}}]}',
                    'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":1,"total_tokens":11}}',
                    "data: [DONE]",
                    "",
                ]
            )
            return httpx.Response(200, text=body)

        async_client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url=spec.endpoint(),
        )
        self.clients.append(async_client)
        return VLLMWorkerClient(
            worker_id=worker_id,
            endpoint=spec.endpoint(),
            client=async_client,
        )

    @staticmethod
    def _event(body: str, event_name: str) -> dict:
        current = None
        for line in body.splitlines():
            if line.startswith("event: "):
                current = line[7:]
            elif line.startswith("data: ") and current == event_name:
                return json.loads(line[6:])
        raise AssertionError(f"missing event {event_name}: {body}")

    def _app_and_video(self):
        app = create_app(self.config, worker_client_factory=self._factory)
        video = app.state.video_storage.root / "vid_fixture.mp4"
        video.write_bytes(b"fixture")
        return app

    def test_affinity_and_apc_metrics_for_two_real_workers(self):
        with TestClient(self._app_and_video()) as client:
            self.assertEqual(client.get("/readyz").status_code, 200)
            first = client.post(
                "/v1/sessions",
                json={"video_id": "vid_fixture", "model": "qwen2.5-vl-7b-instruct"},
            ).json()
            second = client.post(
                "/v1/sessions",
                json={"video_id": "vid_fixture", "model": "qwen2.5-vl-7b-instruct"},
            ).json()
            self.assertEqual((first["worker_id"], second["worker_id"]), ("worker-0", "worker-1"))
            for session in (first, second):
                response = client.post(
                    f"/v1/sessions/{session['session_id']}/turns",
                    json={"question": "what?", "max_tokens": 4},
                )
                self.assertEqual(response.status_code, 200)
                meta = self._event(response.text, "meta")
                metrics = self._event(response.text, "metrics")["metrics"]
                self.assertEqual(meta["worker_id"], session["worker_id"])
                self.assertEqual(metrics["cache"]["prefix_hit_tokens"], 8)
                self.assertEqual(metrics["cache"]["mm_cache_hit_ratio"], 1.0)

    def test_unhealthy_worker_spillover_reassigns_session(self):
        with TestClient(self._app_and_video()) as client:
            session = client.post(
                "/v1/sessions",
                json={"video_id": "vid_fixture", "model": "qwen2.5-vl-7b-instruct"},
            ).json()
            self.assertEqual(session["worker_id"], "worker-0")
            session2 = client.post(
                "/v1/sessions",
                json={"video_id": "vid_fixture", "model": "qwen2.5-vl-7b-instruct"},
            ).json()
            self.assertEqual(session2["worker_id"], "worker-1")
            self.health["worker-1"] = False
            response = client.post(
                f"/v1/sessions/{session2['session_id']}/turns",
                json={"question": "recover?", "max_tokens": 4},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self._event(response.text, "meta")["worker_id"], "worker-0")
            state = client.get(f"/v1/sessions/{session2['session_id']}").json()
            self.assertEqual(state["worker_id"], "worker-0")
            self.assertEqual(state["recovery_count"], 1)

    def test_readyz_degrades_gracefully_when_one_worker_is_down(self):
        with TestClient(self._app_and_video()) as client:
            self.assertEqual(client.get("/readyz").status_code, 200)
            self.health["worker-1"] = False
            response = client.get("/readyz")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["detail"], "worker_mode=real; ready_workers=worker-0")


if __name__ == "__main__":
    unittest.main()
