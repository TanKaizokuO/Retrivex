"""Document analysis: content signals, type classification and the one chunking decision function.

Pure logic lives in ``signals``, ``classify``, ``decision`` and ``profile`` (no FastAPI or database
imports); ``service`` orchestrates files, corpora and projects.
"""
