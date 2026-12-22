"""Budget full chat prompts with vLLM, or an estimate for mock workers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from math import ceil

from videoqa.api.schemas import ContextBudgetMetrics
from videoqa.worker.client import TokenizeError
from videoqa.worker.protocol import PromptCount, WorkerContent, WorkerMessage

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _content_text(content: WorkerContent) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        str(item.get("text", ""))
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    )


def contains_video(content: WorkerContent) -> bool:
    return isinstance(content, list) and any(
        isinstance(item, dict) and item.get("type") == "video_url"
        for item in content
    )


def estimate_text_tokens(text: str) -> int:
    """Estimate text tokens without loading a second model tokenizer."""
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    non_cjk = max(0, len(text) - cjk)
    return max(1, cjk + ceil(non_cjk / 4))


def estimate_message_tokens(
    message: WorkerMessage,
    *,
    video_token_reserve: int,
) -> int:
    tokens = 4 + estimate_text_tokens(_content_text(message.content))
    if contains_video(message.content):
        tokens += video_token_reserve
    return tokens


def estimate_prompt_tokens(
    history: list[WorkerMessage],
    *,
    question: str,
    include_video: bool,
    video_token_reserve: int,
) -> int:
    current_content: WorkerContent = [{"type": "text", "text": question}]
    if include_video:
        current_content = [
            {"type": "video_url", "video_url": {"url": "file://video"}},
            {"type": "text", "text": question},
        ]
    messages = [*history, WorkerMessage(role="user", content=current_content)]
    return 8 + sum(
        estimate_message_tokens(message, video_token_reserve=video_token_reserve)
        for message in messages
    )


class ContextBudgetExceeded(ValueError):
    """The video and current question cannot fit even without old text."""


@dataclass(frozen=True)
class PreparedContext:
    history: list[WorkerMessage]
    original_prompt_tokens: int
    preflight_prompt_tokens: int
    max_model_len: int
    prompt_budget: int
    exact: bool
    trimmed_messages: int
    trimmed_turns: int
    protected_video: bool
    stripped_protected_text: bool = False
    prefix_blocks: tuple[bytes, ...] = ()


class ContextBudgetManager:
    def __init__(
        self,
        *,
        max_model_len: int = 8192,
        video_token_reserve: int = 2048,
        safety_margin_tokens: int = 128,
    ) -> None:
        if max_model_len < 1:
            raise ValueError("max_model_len must be positive")
        if video_token_reserve < 0:
            raise ValueError("video_token_reserve must be non-negative")
        if safety_margin_tokens < 0:
            raise ValueError("safety_margin_tokens must be non-negative")
        self.max_model_len = max_model_len
        self.video_token_reserve = video_token_reserve
        self.safety_margin_tokens = safety_margin_tokens

    async def prepare(
        self,
        *,
        history: list[WorkerMessage],
        question: str,
        include_video: bool,
        max_tokens: int,
        count_prompt: Callable[[list[WorkerMessage]], Awaitable[PromptCount]] | None = None,
    ) -> PreparedContext:
        """Count the original prompt first. Never modify the stored messages."""
        async def measure(messages: list[WorkerMessage]) -> PromptCount:
            if count_prompt is not None:
                return await count_prompt(messages)
            estimate = estimate_prompt_tokens(
                messages,
                question=question,
                include_video=include_video,
                video_token_reserve=self.video_token_reserve,
            )
            return PromptCount(count=estimate)

        initial = selected = await measure(history)
        limit = min(self.max_model_len, initial.max_model_len or self.max_model_len)
        available = limit - max_tokens - self.safety_margin_tokens

        async def recount(messages: list[WorkerMessage]) -> PromptCount:
            result = await measure(messages)
            if result.max_model_len != initial.max_model_len:
                raise TokenizeError("worker context limit changed during /tokenize")
            return result

        # The registry stores the video in the first user message. Its paired
        # answer may already have been removed on a previous very long turn.
        video = next((i for i, msg in enumerate(history) if contains_video(msg.content)), None)
        keep = video + 1 if video is not None else 0
        if keep < len(history) and history[keep].role == "assistant":
            keep += 1

        working = history
        count = initial.count
        dropped = 0
        stripped = False
        if count > available and keep < len(history):
            # Only cut at turn boundaries. Probe one turn first (the common
            # case), then binary search for the smallest sufficient cut.
            ends = [i for i in range(keep + 1, len(history)) if history[i].role == "user"]
            ends.append(len(history))
            low, high = 0, len(ends) - 1
            index = low
            while low <= high:
                candidate = history[:keep] + history[ends[index]:]
                candidate_count = await recount(candidate)
                tokens = candidate_count.count
                if tokens <= available or index == len(ends) - 1:
                    selected = candidate_count
                    working, count, dropped = candidate, tokens, index + 1
                    high = index - 1
                else:
                    low = index + 1
                index = (low + high) // 2

        if count > available and video is not None:
            # Last resort: release the first answer, then its question text.
            if len(working) > video + 1:
                working = working[:video + 1]
                selected = await recount(working)
                count = selected.count
            first = working[video]
            if count > available and isinstance(first.content, list):
                refs = [part for part in first.content if part.get("type") == "video_url"]
                if len(refs) < len(first.content):
                    working = [*working[:video], first.model_copy(update={"content": refs})]
                    selected = await recount(working)
                    count = selected.count
                    stripped = True

        if count > available:
            raise ContextBudgetExceeded(
                f"video and current question exceed the context budget: "
                f"prompt_tokens={count}, available_prompt_tokens={available}, "
                f"max_model_len={limit}, max_tokens={max_tokens}"
            )
        return PreparedContext(
            history=working,
            prefix_blocks=selected.prefix_blocks,
            original_prompt_tokens=initial.count,
            preflight_prompt_tokens=count,
            max_model_len=limit,
            prompt_budget=available,
            exact=count_prompt is not None,
            trimmed_messages=len(history) - len(working),
            trimmed_turns=dropped,
            protected_video=video is not None or include_video,
            stripped_protected_text=stripped,
        )


def build_context_metrics(
    *,
    prepared: PreparedContext,
    prompt_tokens: int | None,
    max_tokens: int,
) -> ContextBudgetMetrics:
    measured = prompt_tokens if prompt_tokens is not None else prepared.preflight_prompt_tokens
    remaining = max(0, prepared.max_model_len - measured - max_tokens)
    trimmed = prepared.trimmed_messages > 0 or prepared.stripped_protected_text
    return ContextBudgetMetrics(
        prompt_tokens=measured,
        estimated_prompt_tokens=None if prepared.exact else prepared.preflight_prompt_tokens,
        count_source="vllm_tokenize" if prepared.exact else "estimate",
        original_prompt_tokens=prepared.original_prompt_tokens,
        preflight_prompt_tokens=prepared.preflight_prompt_tokens,
        prompt_budget=prepared.prompt_budget,
        max_tokens=max_tokens,
        max_model_len=prepared.max_model_len,
        remaining_tokens=remaining,
        history_messages=len(prepared.history),
        trimmed_messages=prepared.trimmed_messages,
        trimmed_turns=prepared.trimmed_turns,
        protected_video=prepared.protected_video,
        stripped_protected_text=prepared.stripped_protected_text,
        status="trimmed" if trimmed else "ok",
    )
