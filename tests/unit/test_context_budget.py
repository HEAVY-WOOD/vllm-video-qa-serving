import asyncio

import pytest

from videoqa.context_budget import (
    ContextBudgetExceeded,
    ContextBudgetManager,
    build_context_metrics,
    estimate_text_tokens,
)
from videoqa.worker.protocol import PromptCount, WorkerMessage


def _video_message(text: str = "first question") -> WorkerMessage:
    return WorkerMessage(
        role="user",
        content=[
            {"type": "video_url", "video_url": {"url": "file:///video.mp4"}},
            {"type": "text", "text": text},
        ],
    )


def test_estimate_text_tokens_handles_cjk():
    assert estimate_text_tokens("蓝色") >= 2
    assert estimate_text_tokens("hello world") >= 2


def test_context_trims_old_text_and_keeps_video_reference():
    manager = ContextBudgetManager(
        max_model_len=120,
        video_token_reserve=32,
        safety_margin_tokens=8,
    )
    history = [
        _video_message(),
        WorkerMessage(role="assistant", content="old answer " * 8),
        WorkerMessage(role="user", content="old question " * 8),
        WorkerMessage(role="assistant", content="another answer " * 8),
    ]
    prepared = asyncio.run(
        manager.prepare(
            history=history,
            question="current question",
            include_video=False,
            max_tokens=16,
        )
    )
    assert prepared.trimmed_messages > 0
    assert any(
        isinstance(message.content, list)
        and message.content[0]["type"] == "video_url"
        for message in prepared.history
    )


def _history(turns):
    history = [_video_message(), WorkerMessage(role="assistant", content="收到")]
    for i in range(turns):
        history += [
            WorkerMessage(role="user", content=f"{i}" + "文" * 2900),
            WorkerMessage(role="assistant", content="收到"),
        ]
    return history


def _prepare(history, counter):
    return asyncio.run(
        ContextBudgetManager().prepare(
            history=history,
            question="左边是什么颜色？",
            include_video=not history,
            max_tokens=256,
            count_prompt=counter,
        )
    )


@pytest.mark.parametrize("tokens", [3808, 7808])
def test_exact_count_keeps_history_through_budget_boundary(tokens):
    history = _history(2)
    calls = []

    async def counter(messages):
        calls.append(messages)
        return PromptCount(count=tokens, max_model_len=8192)

    prepared = _prepare(history, counter)
    assert calls == [history]
    assert prepared.history == history
    assert prepared.trimmed_turns == 0
    metrics = build_context_metrics(prepared=prepared, prompt_tokens=None, max_tokens=256)
    assert metrics.count_source == "vllm_tokenize"
    assert metrics.prompt_tokens == metrics.preflight_prompt_tokens == tokens
    assert metrics.remaining_tokens == 8192 - tokens - 256
    assert metrics.estimated_prompt_tokens is None


@pytest.mark.parametrize("drop", [1, 2, 3, 7, 15, 16])
def test_oversized_prompt_keeps_longest_suffix_of_complete_turns(drop):
    history = _history(16)
    calls = []

    async def counter(messages):
        calls.append(len(messages))
        # The worker's reported limit is lower than the configured cap.
        removed = (len(history) - len(messages)) // 2
        return PromptCount(count=3712 + drop - removed, max_model_len=4096)

    result = _prepare(history, counter)
    assert result.history == history[:2] + history[2 + 2 * drop:]
    assert result.trimmed_messages == 2 * drop
    assert result.trimmed_turns == drop
    assert result.preflight_prompt_tokens == result.prompt_budget == 3712
    assert len(calls) <= (2 if drop == 1 else 6)
    assert len(history) == 34


def test_last_resort_only_keeps_video_or_rejects_without_mutation():
    history = _history(0)
    original = [msg.model_dump() for msg in history]

    async def counter(messages):
        return PromptCount(count=7808 if len(messages[0].content) == 1 else 7900)

    result = _prepare(history, counter)
    assert result.stripped_protected_text
    assert result.history[0].content == [original[0]["content"][0]]

    async def too_large(messages):
        return PromptCount(count=9000)

    with pytest.raises(ContextBudgetExceeded):
        _prepare(history, too_large)
    with pytest.raises(ContextBudgetExceeded):
        _prepare([], too_large)
    assert [msg.model_dump() for msg in history] == original
