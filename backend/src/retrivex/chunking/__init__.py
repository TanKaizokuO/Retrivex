"""Chunking: one strategy registry, exact character offsets, no FastAPI or DB imports."""

from retrivex.chunking.base import (
    Chunk,
    ChunkConfig,
    ChunkingContext,
    ChunkingError,
    ChunkingMethodUnavailable,
    UnknownChunkingMethod,
)
from retrivex.chunking.registry import (
    ChunkerSpec,
    chunk_text,
    get_spec,
    implemented_methods,
    list_specs,
    method_names,
    register_chunker,
)

__all__ = [
    "Chunk",
    "ChunkConfig",
    "ChunkerSpec",
    "ChunkingContext",
    "ChunkingError",
    "ChunkingMethodUnavailable",
    "UnknownChunkingMethod",
    "chunk_text",
    "get_spec",
    "implemented_methods",
    "list_specs",
    "method_names",
    "register_chunker",
]
