"""How much text a job may work on at once.

A job holds its project's texts in the worker process, and a benchmark holds every chunk and its
vector too, so a large project could exhaust the memory the worker is allowed. The lengths are
summed in SQL: a refusal loads no text. `bench/`, which measures, is not limited, and neither are
its command-line runs.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench.config import SweepSpec
from retrivex.chunking.base import DEFAULT_WINDOW, ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.embeddings.catalogue import canonical, find_spec

MB = 1024 * 1024
# A benchmark is weighed against the shape it was measured with: 512/50 chunks and 384
# dimensions take about 65 MB of memory per MB of text (6.4 KB a chunk and 55 B a dimension).
_BASE_STEP = 462
_BASE_DIMENSIONS = 384
_SENTENCE_CHARS = 80


async def project_chars(session: AsyncSession, project_id: uuid.UUID) -> int:
    """The characters of extracted text in the project, without loading them."""
    total = await session.execute(
        select(func.coalesce(func.sum(func.length(Document.extracted_text)), 0)).where(
            Document.project_id == project_id
        )
    )
    return int(total.scalar_one())


async def require_text_size(
    session: AsyncSession, settings: Settings, project_id: uuid.UUID, *, action: str
) -> None:
    """400 `too_much_text` for a job that holds the project's texts: the analysis' own limit."""
    if await project_chars(session, project_id) > settings.analyze_max_text_mb * MB:
        raise _too_much(
            f"The project holds more than {settings.analyze_max_text_mb} MB of text, too much to "
            f"{action} at once; remove documents or split the project"
        )


async def require_benchmark_size(
    session: AsyncSession, settings: Settings, project_id: uuid.UUID, spec: SweepSpec
) -> None:
    """400 `too_much_text` when the sweep's indexes would not fit in the worker's memory."""
    chars = await project_chars(session, project_id)
    weight = sum(
        _chunk_factor(chunker) * _dimension_factor(model)
        for chunker in spec.chunkers
        for model in spec.embedding_models
    )
    if chars * weight > settings.benchmark_max_text_mb * MB:
        raise _too_much(
            f"This benchmark is too large to run at once: {chars / MB:.1f} MB of text with "
            f"{len(spec.chunkers)} chunker(s) and {len(spec.embedding_models)} embedding model(s) "
            f"counts as {chars * weight / MB:.1f} MB, over the limit of "
            f"{settings.benchmark_max_text_mb} MB (small chunks and large vectors count for "
            "more). Use fewer chunkers or embedding models, larger chunks, or less text."
        )


def _chunk_factor(config: ChunkConfig) -> float:
    """How many more chunks than the measured shape this chunker makes of one text, about. It
    reads no text, so very many tiny sections or sentences can give more than this."""
    method = config.base_method if config.method == "contextual" else config.method
    if method == "sentence_window":
        stride = max(1, (config.window_size or DEFAULT_WINDOW) - config.window_overlap)
        step = stride * min(config.chunk_size, _SENTENCE_CHARS)
    elif method == "semantic":
        between_breaks = _SENTENCE_CHARS * 100 // max(100 - config.threshold_percentile, 1)
        step = min(config.chunk_size, max(config.min_chunk_size, between_breaks))
    else:
        step = max(1, config.chunk_size - config.overlap)
    return max(1.0, _BASE_STEP / step)


def _dimension_factor(model: str) -> float:
    spec = find_spec(canonical(model))
    return 1.0 if spec is None else max(1.0, spec.dimensions / _BASE_DIMENSIONS)


def _too_much(message: str) -> AppError:
    return AppError(ErrorCode.BAD_REQUEST, message, details={"reason": "too_much_text"})
