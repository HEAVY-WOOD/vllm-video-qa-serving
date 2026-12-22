"""Advisory, worker-local estimate of APC residency. Never supplies KV to the model."""

from __future__ import annotations

import hashlib
import time
from array import array
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

BLOCK = 16  # Deployment contract for the Qwen2.5-VL profile.
VIDEO = 151656


def fingerprint(model: str, messages: list[dict], ids: list[int]) -> tuple[bytes, ...]:
    """Digest each full block. A media identity enters at its first placeholder.

    Uploaded and derived files are immutable while leased. A re-encode at a new
    path/inode is deliberately treated as cold. No tokens or paths are logged.
    """
    try:
        media = iter(part["video_url"]["url"] for m in messages
                     if isinstance(m["content"], list) for part in m["content"]
                     if part.get("type") == "video_url")
        data = array("I", ids).tobytes()
        tag = hashlib.sha256(model.encode())
        blocks = []
        for start in range(0, len(ids), BLOCK):
            for i in range(start, min(start + BLOCK, len(ids))):
                if ids[i] == VIDEO and (not i or ids[i-1] != VIDEO):
                    url = next(media)
                    if not url.startswith("file:///"):
                        return ()
                    s = Path(url[7:]).stat()
                    tag.update(repr((i, url, s.st_dev, s.st_ino, s.st_size,
                                     s.st_mtime_ns, s.st_ctime_ns)).encode())
            if start + BLOCK <= len(ids):
                tag.update(data[4*start:4*(start+BLOCK)])
                blocks.append(tag.digest())
        return tuple(blocks) if next(media, None) is None else ()
    except (KeyError, OSError, OverflowError, StopIteration, TypeError, ValueError):
        return ()


@dataclass(frozen=True)
class Ticket:
    session: str
    blocks: tuple[bytes, ...]
    prompt: int
    hit: int
    source: str
    epoch: int
    mark: int
    created: float

    @property
    def remaining(self) -> int:
        return self.prompt - self.hit


class PrefixLedger:
    """Use only completed prompts, with bounded age, capacity and cardinality."""

    def __init__(self, capacity: int, ttl: int = 30):
        if any(type(x) is not int or x < 1 for x in (capacity, ttl)):
            raise ValueError("positive cache capacity and TTL required")
        self.capacity = capacity
        self.ttl = ttl
        self.epoch = self.cursor = 0
        self.last_mark = -1
        self.entries: OrderedDict[str, Ticket] = OrderedDict()

    def reset(self) -> None:
        self.entries.clear()
        self.epoch += 1

    def estimate(self, session: str, blocks: tuple[bytes, ...], prompt: int) -> Ticket:
        now = time.monotonic()
        entry = self.entries.get(session)
        hit = 0
        if not blocks or len(blocks) != prompt // BLOCK:
            source = "unavailable"
            blocks = ()
        elif entry is None:
            source = "cold"
        elif now - entry.created > self.ttl:
            source = "expired"
        elif self.cursor - entry.mark > self.capacity:
            source = "pressure"
        else:
            # Never count the final prompt token or generated text as a hit.
            for a, b in zip(entry.blocks, blocks):
                if a != b or hit + BLOCK >= prompt:
                    break
                hit += BLOCK
            source = "prefix" if hit else "changed"
        return Ticket(session, blocks, prompt, hit, source, self.epoch, self.cursor, now)

    def reserve(self, ticket: Ticket, max_output: int) -> None:
        # Charge *every* submission, including background jobs and aborted work.
        self.last_mark = ticket.mark
        self.cursor += ((ticket.remaining + max_output + BLOCK - 1) // BLOCK) * BLOCK

    def complete(self, ticket: Ticket, prompt: int | None, hit: int | None,
                 output: int | None = None) -> None:
        if ticket.epoch != self.epoch:
            return
        if prompt != ticket.prompt or hit is None or not 0 <= hit <= prompt or hit < ticket.hit:
            self.reset()
            return
        reused = ticket.hit
        if ticket.mark == self.last_mark and output is not None and output > 0:
            # Only the newest reservation can shrink. No later ticket can
            # refer to the space we are returning. Never rewind across peers.
            used = ((prompt - hit + output + BLOCK - 1) // BLOCK) * BLOCK
            self.cursor = ticket.mark + used
            self.last_mark = -1
            reused = hit
        if ticket.session and ticket.blocks:
            # The reused part also needs room. Other reservations since submission
            # remain charged, even if several requests complete out of order.
            key = ticket.session
            self.entries[key] = replace(ticket, mark=ticket.mark - reused)
            self.entries.move_to_end(key)
            if len(self.entries) > 128:
                self.entries.popitem(last=False)
