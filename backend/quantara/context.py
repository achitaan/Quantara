"""Local prompt accounting. The bundled tokenizer matches Qwen/Qwen3.5-4B
revision 851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a (Apache 2.0)."""

from functools import lru_cache
import gzip
import json
from pathlib import Path


@lru_cache(maxsize=1)
def qwen_tokenizer():
    from tokenizers import Tokenizer

    with gzip.open(
        Path(__file__).parent / "assets" / "qwen-tokenizer.json.gz", "rb"
    ) as handle:
        return Tokenizer.from_buffer(handle.read())


def count(value, model):
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    if model.lower().split(":")[0] == "qwen3.5":
        return len(qwen_tokenizer().encode(text, add_special_tokens=False).ids) + 8
    return len(text.encode()) + 8


def fit(messages, tools, settings, reserve=0):
    """Reserve the chat template and generation, trimming earlier dialogue first.

    `reserve` is extra generation room, such as a thinking budget."""
    budget = (
        settings.llm_context
        - settings.llm_max_tokens
        - reserve
        - 256
        - count(tools, settings.llm_model)
    )
    costs = [count(m, settings.llm_model) for m in messages]
    total = sum(costs)
    keep = [True] * len(messages)
    # Preserve the current request and its tool-call/reply chain.
    newest_user = max(
        (i for i, m in enumerate(messages) if m["role"] == "user"), default=0
    )
    for i in range(1, newest_user):
        if total <= budget:
            break
        keep[i] = False
        total -= costs[i]
    if total > budget:
        raise ValueError(
            "Local model context budget exceeded by the current message and evidence"
        )
    return [m for i, m in enumerate(messages) if keep[i]]
