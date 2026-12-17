"""The offline (deterministic) chunk context. A leaf module: no provider or framework imports."""


def one_line(value: str) -> str:
    return " ".join(value.split())


def deterministic_context(title: str, section: str, lead: str, max_chars: int) -> str:
    """Offline context: `Document: <title>. Section: <path>. <first sentence of the section>`."""
    parts = [f"Document: {one_line(title) or 'Untitled'}."]
    if section.strip():
        parts.append(f"Section: {one_line(section)}.")
    if lead.strip():
        parts.append(one_line(lead))
    text = " ".join(parts)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text
