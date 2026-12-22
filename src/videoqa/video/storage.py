"""Safe local video upload storage for the gateway stage."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from videoqa.errors import VideoProbeError, VideoValidationError
from videoqa.video.probe import VideoMetadata, probe_video


ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


class VideoStorage:
    def __init__(
        self,
        root: str | Path,
        *,
        max_size_bytes: int = 512 * 1024 * 1024,
        max_duration_ms: int = 600_000,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.max_size_bytes = max_size_bytes
        self.max_duration_ms = max_duration_ms
        self.root.mkdir(parents=True, exist_ok=True)

    def find_video(self, video_id: str) -> Path | None:
        if not video_id.startswith("vid_") or not video_id.replace("_", "").isalnum():
            return None
        for candidate in self.root.glob(f"{video_id}.*"):
            if candidate.is_file() and candidate.suffix.lower() in ALLOWED_EXTENSIONS:
                return candidate
        return None

    async def save_and_probe(self, upload: UploadFile) -> tuple[str, Path, VideoMetadata]:
        filename = Path(upload.filename or "upload.mp4").name
        extension = Path(filename).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise VideoValidationError(
                f"unsupported video extension: {extension or '<none>'}"
            )

        video_id = f"vid_{uuid4().hex}"
        temporary_path: Path | None = None
        final_path = self.root / f"{video_id}{extension}"

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=f".{video_id}.", suffix=extension,
                dir=self.root, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                total = 0
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_size_bytes:
                        raise VideoValidationError(
                            f"video exceeds {self.max_size_bytes} bytes"
                        )
                    temporary.write(chunk)

            metadata = await asyncio.to_thread(probe_video, temporary_path)
            if metadata.duration_ms > self.max_duration_ms:
                raise VideoValidationError(
                    f"video exceeds {self.max_duration_ms} ms duration limit"
                )
            os.replace(temporary_path, final_path)
            temporary_path = None
            return video_id, final_path, metadata
        except (VideoValidationError, VideoProbeError):
            raise
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            await upload.close()
