"""Prompt builders written by us. The contextual-chunk prompt, kept verbatim in `docs/prompts.md`.

The hint block comes first so that the offline `fake` model can read it without parsing the
document body.
"""

from retrivex.chunking.context_text import deterministic_context, one_line
from retrivex.providers.llm.base import Message

CONTEXTUALIZE_SYSTEM = (
    "You write a short context that situates a chunk of a document, so that the chunk can be "
    "found by search. Reply with one or two sentences of at most 100 tokens and nothing else."
)
CONTEXTUALIZE_INSTRUCTION = (
    "Give a short succinct context to situate this chunk within the overall document for the "
    "purposes of improving search retrieval of the chunk. Answer only with the succinct context "
    "and nothing else."
)
_DOC_TAG = "\n\n<document>\n"
HINT_FIELDS = ("Title", "Section", "Lead")


def build_contextualize_messages(
    *, title: str, section: str, lead: str, document: str, chunk: str
) -> list[Message]:
    hints = "\n".join(
        f"{name}: {one_line(value)}"
        for name, value in zip(HINT_FIELDS, (title, section, lead), strict=True)
    )
    user = (
        f"{hints}{_DOC_TAG}{document}\n</document>\n"
        f"Here is the chunk we want to situate within the whole document:\n"
        f"<chunk>\n{chunk}\n</chunk>\n{CONTEXTUALIZE_INSTRUCTION}"
    )
    return [Message("system", CONTEXTUALIZE_SYSTEM), Message("user", user)]


def parse_contextualize_hints(user_message: str) -> dict[str, str]:
    """The Title / Section / Lead hints of a prompt from `build_contextualize_messages`."""
    head = user_message.split(_DOC_TAG, 1)[0]
    hints: dict[str, str] = {}
    for line in head.splitlines():
        name, sep, value = line.partition(": ")
        if sep and name in HINT_FIELDS:
            hints[name.lower()] = value.strip()
    return hints


__all__ = [
    "CONTEXTUALIZE_INSTRUCTION",
    "CONTEXTUALIZE_SYSTEM",
    "build_contextualize_messages",
    "deterministic_context",
    "parse_contextualize_hints",
]
