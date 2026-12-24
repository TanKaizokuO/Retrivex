"""The benchmark chunks a document as a project run does: with its file type (round R6c).

covers: F-EVL-10, F-CHK-03
"""

from __future__ import annotations

import json
from pathlib import Path

from retrivex.bench.golden import load_corpus
from retrivex.bench.sweep import _chunk_corpus
from retrivex.chunking.base import ChunkConfig
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.llm.fake import FakeLLM

SOURCE = "import os\n\n# Retry settings\nLIMIT = 3\n\n\ndef retry():\n    return LIMIT\n"


async def test_a_code_file_of_a_corpus_is_chunked_as_code(tmp_path: Path) -> None:
    (tmp_path / "retry.py").write_text(SOURCE, encoding="utf-8")
    manifest = {"documents": [{"file": "retry.py", "group": "code"}]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    docs = load_corpus(tmp_path)

    assert docs[0].metadata["file_type"] == "code"
    config = ChunkConfig(method="heading_based", chunk_size=512, overlap=0)
    chunks = await _chunk_corpus(docs, config, HashEmbedder("retrivex-hash-384", 384), FakeLLM())
    # In source code a `#` line is a comment, not a Markdown heading.
    headings = {title for chunk in chunks["retry.py"] for title in chunk.metadata["heading_path"]}
    assert "Retry settings" not in headings
