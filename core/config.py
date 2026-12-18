"""Configuration and credential access."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
KEY_NAMES = (
    "PAGESPEED_API_KEY",
    "SERPAPI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "PERPLEXITY_API_KEY",
)


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    load_dotenv(ROOT / ".env")
    with open(path or ROOT / "config.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def api_key(name: str) -> str:
    """Return a key from the environment, or an empty string."""
    return os.environ.get(name, "").strip()


_KEY_PARAM = re.compile(r"((?:api_?key|key|token)=)[^&\s\"']+", re.I)


def redact(value: Any) -> Any:
    """Remove credentials from anything that may be stored, shown or exported."""
    if isinstance(value, str):
        for name in KEY_NAMES:
            secret = api_key(name)
            if len(secret) >= 6:
                value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def safe_error(error: BaseException) -> str:
    """Describe an exception without leaking keys carried in URLs."""
    text = redact(str(error)) or type(error).__name__
    return _KEY_PARAM.sub(r"\1[redacted]", text)[:400]
