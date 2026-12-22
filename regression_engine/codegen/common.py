import keyword
import re


class GenerationError(Exception):
    """The execution evidence is not good enough to generate a trustworthy script."""


RESERVED = {"page", "t", "expect", "re", "value", "data", "path_pattern", "Runner", "os", "sys", "time", "json", "traceback", "DOM_SCRIPT"}


def py(value: object) -> str:
    """A Python literal for a string (or None/bool/number)."""
    return repr(value)


def identifier(text: str | None, suffix: str = "", used: set[str] | None = None) -> str:
    base = re.sub(r"[^0-9a-zA-Z]+", "_", (text or "").strip()).strip("_").lower()[:40] or "element"
    if suffix and not base.endswith(suffix.strip("_")):
        base = f"{base}{suffix}"
    if base[0].isdigit():
        base = f"e_{base}"
    if keyword.iskeyword(base) or base in RESERVED:
        base = f"{base}_el"
    name, n = base, 2
    while used is not None and name in used:
        name, n = f"{base}_{n}", n + 1
    if used is not None:
        used.add(name)
    return name


def slug(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", text.lower()).strip("_") or "case"
