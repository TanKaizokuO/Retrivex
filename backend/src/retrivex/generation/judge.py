"""LLM judges: the answer judge (F-EVL-11) and the chunk judge (F-PRJ-05).

Answer judge: `{relevance, faithfulness, completeness: 1-5, verdict, reasoning}` through
`complete_json` (one retry). When the reply is still invalid the result is `status="judge_failed"`
with the reason and no scores: there is no placeholder verdict. A failed answer is never judged.

Chunk judge: the model's JSON object is returned as it is (`status="ok"`); a reply that is not
JSON gives `status="unparsed"` with `{feedback: <raw reply>, overall_grade: "?"}` (spec F-PRJ-05).
Nothing here logs queries, chunks or answers.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from retrivex.generation.prompts import (
    CHUNK_JUDGE_MAX_CHARS,
    JUDGE_PASSAGE_MAX_CHARS,
    build_chunk_judge_messages,
    build_judge_messages,
)
from retrivex.providers.llm.base import (
    LLM,
    LLMResult,
    LLMTask,
    complete_json,
    parse_json_reply,
)

JUDGE_TEMPERATURE = 0.1
JUDGE_MAX_TOKENS = 300
CHUNK_JUDGE_MAX_TOKENS = 800

JudgeStatus = Literal["ok", "judge_failed", "skipped"]


class JudgeScores(BaseModel):
    """What the answer judge must reply with."""

    model_config = ConfigDict(extra="ignore")

    relevance: int = Field(ge=1, le=5)
    faithfulness: int = Field(ge=1, le=5)
    completeness: int = Field(ge=1, le=5)
    verdict: Literal["good", "acceptable", "poor"]
    reasoning: str = Field(min_length=1, max_length=2000)


# Required by `complete_json`; never returned: `judge_failed` carries no scores.
_UNUSED_FALLBACK = JudgeScores(
    relevance=1, faithfulness=1, completeness=1, verdict="poor", reasoning="unused"
)


@dataclass
class JudgeResult:
    status: JudgeStatus
    scores: JudgeScores | None
    error: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    notes: list[str] = field(default_factory=list)


def _usage(results: list[LLMResult]) -> tuple[int, int, float | None]:
    prompt = sum(r.usage.prompt_tokens for r in results)
    completion = sum(r.usage.completion_tokens for r in results)
    cost: float | None = 0.0
    for r in results:
        cost = None if cost is None or r.cost_usd is None else cost + r.cost_usd
    return prompt, completion, cost


async def judge_answer(
    llm: LLM,
    question: str,
    answer: str,
    passages: list[str],
    *,
    model: str | None = None,
    max_chars: int = JUDGE_PASSAGE_MAX_CHARS,
) -> JudgeResult:
    """Grade `answer` against the context `passages`. `ProviderUnavailable` propagates."""
    completion = await complete_json(
        llm,
        JudgeScores,
        build_judge_messages(question, answer, passages, max_chars=max_chars),
        fallback=_UNUSED_FALLBACK,
        task=LLMTask.JUDGE_ANSWER,
        model=model,
        temperature=JUDGE_TEMPERATURE,
        max_tokens=JUDGE_MAX_TOKENS,
    )
    prompt, completion_tokens, cost = _usage(completion.results)
    last = completion.results[-1] if completion.results else None
    common: dict[str, Any] = {
        "provider": last.provider if last else llm.provider,
        "model": last.model if last else (model or llm.default_model),
        "prompt_tokens": prompt,
        "completion_tokens": completion_tokens,
        "cost_usd": cost,
    }
    if completion.source == "fallback":
        return JudgeResult(status="judge_failed", scores=None, error=completion.error, **common)
    return JudgeResult(status="ok", scores=completion.value, **common)


@dataclass
class ChunkJudgement:
    status: Literal["ok", "unparsed"]
    evaluation: dict[str, Any]
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None


async def judge_chunks(
    llm: LLM,
    query: str,
    chunks: list[tuple[str, float | None]],
    *,
    model: str | None = None,
    max_chars: int = CHUNK_JUDGE_MAX_CHARS,
) -> ChunkJudgement:
    """Grade `chunks` (text, score) against `query`. A provider error propagates (the route turns
    it into 400 "LLM evaluation failed")."""
    result: LLMResult = await llm.complete(
        build_chunk_judge_messages(query, chunks, max_chars=max_chars),
        task=LLMTask.JUDGE_CHUNKS,
        model=model,
        temperature=JUDGE_TEMPERATURE,
        max_tokens=CHUNK_JUDGE_MAX_TOKENS,
    )
    evaluation: dict[str, Any]
    status: Literal["ok", "unparsed"] = "ok"
    try:
        parsed = parse_json_reply(result.text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        evaluation = parsed
    else:
        status = "unparsed"
        evaluation = {"feedback": result.text, "overall_grade": "?"}
    return ChunkJudgement(
        status=status,
        evaluation=evaluation,
        provider=result.provider,
        model=result.model,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
        cost_usd=result.cost_usd,
    )


__all__ = ["ChunkJudgement", "JudgeResult", "JudgeScores", "judge_answer", "judge_chunks"]
