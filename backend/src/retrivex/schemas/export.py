"""Code export of a stored pipeline (F-EXP)."""

from pydantic import BaseModel


class ExportOut(BaseModel):
    files: dict[str, str]  # path in the project -> content
