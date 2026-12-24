"""`GET /bench/report`: the committed result documents, reshaped by `bench.committed`."""

from typing import Literal

from pydantic import BaseModel

from retrivex.schemas.evaluations import BenchConfigSummary


class BenchGoldenCounts(BaseModel):
    total: int
    answerable: int
    unanswerable: int
    curated: int
    synthetic: int


class BenchSourceOut(BaseModel):
    """Where a figure comes from. `source` is the result directory under `bench/results`;
    `in_sample` is as the document records it (null when it does not say)."""

    source: str
    embedder: str
    embedding_provider: str
    llm_provider: str | None
    label_source: str
    generated_at: str
    git_sha: str | None
    in_sample: bool | None
    golden_counts: BenchGoldenCounts | None


class BenchSweepOut(BenchSourceOut):
    name: str
    cells: int
    failed_cells: int
    configs: list[BenchConfigSummary]


class BenchChoiceOut(BaseModel):
    """One way of choosing a configuration, over `groups` groups. `top1` and `top3` count groups
    (expected values for `random`, which has no `max_regret`)."""

    key: Literal["recommended", "nearest", "random", "default"]
    groups: int
    top1: float
    top3: float
    mean_regret: float
    max_regret: float | None


class BenchGroupResult(BaseModel):
    mrr: float
    best_mrr: float
    regret: float
    rank: int
    cells: int
    tied_with_recommended: int


class BenchGroupRow(BaseModel):
    """`recommended` is the exact recommendation, `nearest` the closest grid cell. A null result
    was not measured."""

    group: str
    documents: int
    answerable: int
    recommended_label: str | None
    recommended: BenchGroupResult | None
    nearest_label: str
    nearest_exact: bool
    nearest: BenchGroupResult | None
    default: BenchGroupResult | None


class BenchCalibrationOut(BenchSourceOut):
    rules_revision: int
    excluded_rerankers: list[str]
    cells: int
    choices: list[BenchChoiceOut]
    groups: list[BenchGroupRow]


class BenchAbSide(BaseModel):
    failure_rate_at_20: float
    missed_items_at_20: float
    recall_at_5: float
    mrr_at_10: float


class BenchAbArm(BaseModel):
    retriever: str
    reranker: str
    items: int
    baseline: BenchAbSide
    contextual: BenchAbSide
    relative_reduction: float | None
    too_few_misses: bool


class BenchContextualOut(BenchSourceOut):
    """`context_sources` counts documents by how their context was made (`deterministic` is the
    title and heading path, no language model)."""

    metric: str
    context_sources: dict[str, int]
    min_missed_items: int
    arms: list[BenchAbArm]


class BenchParityRow(BaseModel):
    retriever: str
    backend: str
    mrr_at_10: float
    recall_at_10: float
    hit_at_10: float


class BenchParityOut(BenchSourceOut):
    chunks: int
    questions: int
    top_k: int
    alpha: float
    rows: list[BenchParityRow]


class BenchHoldoutArm(BaseModel):
    """`r4` is the recommender under the rules tested, `r3` under the previous rules."""

    key: Literal["r4", "r3", "default", "random"]
    groups: int
    mean_mrr: float
    mean_regret: float
    top1: float
    top3: float


class BenchHoldoutDifference(BaseModel):
    """The rules tested minus `against`, in mean MRR@10 per group."""

    against: Literal["random", "default", "r3"]
    groups: int
    mean: float
    interval_groups: list[float] | None
    interval_questions: list[float] | None
    won: int
    tied: int
    lost: int
    too_few_groups: bool
    verdict: str


class BenchHoldoutGroup(BaseModel):
    group: str
    questions: int
    documents: int
    r4_is_default: bool
    recommended: str | None
    previous: str | None
    r4: float | None
    r3: float | None
    default: float | None
    random: float | None
    best: float | None


class BenchHoldoutComparisonOut(BaseModel):
    source: str
    metric: str
    embedding_model: str
    rules_commit: str
    rules_revision: int
    previous_rules_revision: int
    group_count: int
    groups_recommending_default: int
    headline_cells: int
    excluded: int
    arms: list[BenchHoldoutArm]
    differences: list[BenchHoldoutDifference]
    groups: list[BenchHoldoutGroup]


class BenchReportOut(BaseModel):
    """The committed results. `holdout` and `holdout_comparison` are apart from the in-sample
    `calibrations` and empty when none is committed. `unreadable` names directories and files that
    could not be read."""

    sweeps: list[BenchSweepOut]
    calibrations: list[BenchCalibrationOut]
    contextual: list[BenchContextualOut]
    parity: list[BenchParityOut]
    holdout: list[BenchCalibrationOut]
    holdout_comparison: BenchHoldoutComparisonOut | None
    unreadable: list[str]
