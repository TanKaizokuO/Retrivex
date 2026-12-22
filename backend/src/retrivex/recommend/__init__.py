"""The recommendation engine (F-REC-01 .. F-REC-08, F-SUG-03, F-SUG-04).

One vocabulary built from the live registries (`vocabulary`), per-stage rule functions (`stages`),
margin-based confidence (`confidence`), a why-not entry for every technique that was not chosen
(`why_not`), the engine that ties them together (`engine`), the profile modifiers (`modifiers`)
and the base-strategy suggestions (`suggest`). Pure logic: no FastAPI or database
imports. The chunking stage calls the one decision function, `analysis.decision.decide_chunking`.
"""
