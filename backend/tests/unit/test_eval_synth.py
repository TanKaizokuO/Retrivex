"""Review A7, finding 6: a synthesis makes a bounded number of model calls, whatever comes back.

covers: X-BEN-02
"""

import json
from typing import Any

import pytest

from retrivex.bench import synth
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMResult, LLMTask, Message, Usage

# about 1 MB: 350 passages, so that nothing but the bound stops a failing model early
SENTENCE = "The Acme server {} listens on port {} by default and logs every request it serves."
CORPUS = {
    f"d{d}.md": "\n".join(SENTENCE.format(d * 1000 + i, i) for i in range(1200)) + "\n"
    for d in range(10)
}


class Stub:
    provider = "stub"
    default_model = "stub-1"

    def __init__(self, reply: str | None) -> None:
        self.reply = reply
        self.calls = 0

    async def complete(
        self, messages: list[Message], *, task: LLMTask = LLMTask.GENERIC, **_: Any
    ) -> LLMResult:
        self.calls += 1
        if self.reply is None:
            raise ProviderError("stubbed outage", provider="stub", reason="timeout")
        return LLMResult(self.reply, self.provider, "stub-1", Usage(1, 1), 0.001, 1.0)


@pytest.mark.parametrize("reply", [None, "not json", "[]"], ids=["outage", "unparseable", "empty"])
@pytest.mark.parametrize("n", [1, 200])
async def test_a_model_that_gives_nothing_is_stopped_early(reply: str | None, n: int) -> None:
    llm = Stub(reply)
    result = await synth.generate_with_llm(llm, CORPUS, n)
    assert result.items == []
    assert llm.calls <= 6 and result.llm_calls == llm.calls
    assert "stopped" in result.errors[-1]


async def test_a_model_that_needs_every_retry_is_held_to_the_bound() -> None:
    """Each passage costs two calls and gives one pair, so `n` is never reached."""

    class Retried(Stub):
        async def complete(self, messages: list[Message], **kwargs: Any) -> LLMResult:
            line = next(x for x in messages[1].content.splitlines() if x.startswith("The Acme"))
            pair = json.dumps([{"question": line, "answer": "x", "evidence": line}])
            self.reply = pair if self.calls % 2 else "not json"
            return await super().complete(messages, **kwargs)

    llm = Retried("")
    result = await synth.generate_with_llm(llm, CORPUS, 40)
    assert llm.calls == result.llm_calls == synth.max_llm_calls(40) == 44
    assert len(result.items) == 22 and "limit" in result.errors[-1]
