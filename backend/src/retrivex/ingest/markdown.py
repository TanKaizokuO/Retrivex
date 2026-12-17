"""Markdown pipe-table rendering shared by the PDF and DOCX extractors."""

from collections.abc import Sequence


def _cell(value: str | None) -> str:
    text = (value or "").replace("\x00", "").replace("\r", " ").replace("\n", " ").strip()
    return text.replace("|", "\\|")


def markdown_table(rows: Sequence[Sequence[str | None]]) -> str:
    """Render rows as a Markdown pipe table (the first row is the header).

    Returns an empty string when there is no non-empty cell.
    """
    cleaned = [[_cell(c) for c in row] for row in rows]
    width = max((len(r) for r in cleaned), default=0)
    if width == 0 or not any(c for row in cleaned for c in row):
        return ""
    padded = [row + [""] * (width - len(row)) for row in cleaned]
    lines = ["| " + " | ".join(padded[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join(lines)
