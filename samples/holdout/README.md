# Held-out set: never tune on this

20 documents in four groups and 140 questions (120 answerable, 20 unanswerable) about an invented
parcel-locker company. It was sealed until the one run recorded in `docs/build-log.md` (HOLDOUT). That
run has used it: it is no longer held out, and no rule, threshold or grid may be chosen against it.

## Origin and limits

- Documents and questions were written by an AI agent (Claude), not by users, and not checked by a
  human.
- Its author did not set out to see this system's rules or results. It saw the sample corpus manifest,
  the first lines of the sample golden file, one sample document, the golden loader (and so the 50%
  relevance rule) and `AGENTS.md`, which names the default settings (512/50, hybrid).
- Small (about 105,000 characters), plain text, Markdown, Python and TypeScript only; one author for
  both documents and questions; every `multi` question has both passages in one document.

## Files

- `corpus/`, `golden/`: byte for byte as sealed. SHA-256 over the per-file sums, sorted by path:
  `29311434c83255040dc12dfb2fea00deb8891a08344e3038c1ac447d19e56cda`, from this directory:

      LC_ALL=C; find corpus golden -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum

- `adapted/`: what was measured, written by `scripts/adapt_holdout.py`. No question was left out
  (`exclusions.json`), and no question, answer, quote or document was changed.
