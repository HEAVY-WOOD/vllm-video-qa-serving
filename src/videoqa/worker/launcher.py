"""Pure launch-plan builder for a vLLM OpenAI-compatible worker.

The module only builds argv and environment dictionaries. It never starts a
subprocess.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from videoqa.config import data_root_from_config


@dataclass(frozen=True)
class WorkerLaunchConfig:
    worker_id: str
    gpu: str
    host: str
    port: int
    model_path: str
    model_name: str
    python_bin: str
    allowed_local_media_path: str
    health_path: str = "/health"
    request_path: str = "/v1/chat/completions"
    tensor_parallel_size: int = 1
    dtype: str = "bfloat16"
    gpu_memory_utilization: float = 0.90
    enable_prefix_caching: bool = True
    enforce_eager: bool = False
    max_model_len: int | None = None
    max_num_seqs: int | None = None
    enable_chunked_prefill: bool | None = None
    max_num_batched_tokens: int | None = None
    per_request_metrics: bool = False

    def __post_init__(self) -> None:
        if type(self.per_request_metrics) is not bool or (
            self.enable_chunked_prefill is not None and type(self.enable_chunked_prefill) is not bool
        ):
            raise ValueError("worker feature flags must be booleans")
        if self.max_num_seqs is not None and (
            type(self.max_num_seqs) is not int or self.max_num_seqs < 1
        ):
            raise ValueError("invalid max_num_seqs")
        budget = self.max_num_batched_tokens
        if budget is not None:
            if type(budget) is not int or budget < (self.max_num_seqs or 1):
                raise ValueError("invalid max_num_batched_tokens")
            if self.enable_chunked_prefill is False and budget < (self.max_model_len or 1):
                raise ValueError("without chunked prefill, budget must cover max_model_len")

    @classmethod
    def from_server_config(
        cls, config: dict[str, Any], worker: dict[str, Any]
    ) -> "WorkerLaunchConfig":
        runtime = config.get("runtime", {})
        model = config.get("model", {})
        worker_id = str(worker["id"])
        python_env = Path(
            worker.get("python_env") or runtime.get("python_env", "")
        ).expanduser()
        if not python_env:
            raise ValueError("runtime.python_env is required")
        model_path = str(worker.get("model_path") or model.get("path") or "")
        if not model_path:
            raise ValueError("model.path is required")
        data_root = data_root_from_config(config) if runtime.get("data_root") else Path("/tmp/videoqa-data")
        return cls(
            worker_id=worker_id,
            gpu=str(worker.get("gpu", "")),
            host=str(worker.get("host", "127.0.0.1")),
            port=int(worker.get("port", 0)),
            model_path=model_path,
            model_name=str(
                worker.get("served_model_name")
                or model.get("name")
                or "served-model"
            ),
            python_bin=str(python_env / "bin" / "python"),
            allowed_local_media_path=str(
                worker.get("allowed_local_media_path")
                or data_root / "videos"
            ),
            health_path=str(worker.get("health_path", "/health")),
            request_path=str(
                worker.get("request_path", "/v1/chat/completions")
            ),
            tensor_parallel_size=int(
                worker.get("tensor_parallel_size")
                or model.get("tensor_parallel_size", 1)
            ),
            dtype=str(worker.get("dtype") or model.get("dtype", "bfloat16")),
            gpu_memory_utilization=float(
                worker.get("gpu_memory_utilization", 0.90)
            ),
            enable_prefix_caching=bool(
                worker.get("enable_prefix_caching", True)
            ),
            enforce_eager=bool(worker.get("enforce_eager", False)),
            max_model_len=(
                int(worker["max_model_len"])
                if worker.get("max_model_len") is not None
                else None
            ),
            enable_chunked_prefill=worker.get("enable_chunked_prefill"),
            max_num_batched_tokens=worker.get("max_num_batched_tokens"),
            per_request_metrics=worker.get("per_request_metrics", False),
            max_num_seqs=worker.get("max_num_seqs"),
        )

    def command(self) -> list[str]:
        command = [
            self.python_bin,
            "-m",
            "vllm.entrypoints.openai.api_server",
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--model",
            self.model_path,
            "--served-model-name",
            self.model_name,
            "--tensor-parallel-size",
            str(self.tensor_parallel_size),
            "--dtype",
            self.dtype,
            "--gpu-memory-utilization",
            str(self.gpu_memory_utilization),
            "--allowed-local-media-path",
            self.allowed_local_media_path,
        ]
        if self.enable_prefix_caching:
            command.append("--enable-prefix-caching")
        if self.enforce_eager:
            command.append("--enforce-eager")
        if self.max_model_len is not None:
            command.extend(["--max-model-len", str(self.max_model_len)])
        if self.max_num_seqs is not None:
            command.extend(["--max-num-seqs", str(self.max_num_seqs)])
        if self.enable_chunked_prefill is not None:
            command.append("--enable-chunked-prefill" if self.enable_chunked_prefill
                           else "--no-enable-chunked-prefill")
        if self.max_num_batched_tokens is not None:
            command.extend(["--max-num-batched-tokens", str(self.max_num_batched_tokens)])
        if self.per_request_metrics:
            command.extend(["--enable-prompt-tokens-details", "--enable-per-request-metrics"])
        return command

    def environment(self) -> dict[str, str]:
        return {
            "CUDA_VISIBLE_DEVICES": self.gpu,
            "VLLM_WORKER_ID": self.worker_id,
        }

    def endpoint(self) -> str:
        return f"http://{self.host}:{self.port}"
