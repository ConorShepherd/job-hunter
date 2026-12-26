"""One person's API keys, passed explicitly so they are never process-wide state."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional


class MissingCredentialsError(RuntimeError):
    pass


@dataclass(frozen=True)
class AIAccount:
    provider: str  # "anthropic", "openai" or "google"
    key: str = field(repr=False)


@dataclass(frozen=True)
class Credentials:
    # repr=False: printing or logging this object must never reveal a key.
    anthropic_key: Optional[str] = field(default=None, repr=False)
    adzuna_app_id: Optional[str] = field(default=None, repr=False)
    adzuna_app_key: Optional[str] = field(default=None, repr=False)
    serpapi_key: Optional[str] = field(default=None, repr=False)
    openai_key: Optional[str] = field(default=None, repr=False)
    google_key: Optional[str] = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> "Credentials":
        """For single-user entry points (the CLI and local MCP server) only."""
        return cls(
            anthropic_key=os.environ.get("ANTHROPIC_API_KEY"),
            adzuna_app_id=os.environ.get("ADZUNA_APP_ID"),
            adzuna_app_key=os.environ.get("ADZUNA_APP_KEY"),
            serpapi_key=os.environ.get("SERPAPI_API_KEY"),
            openai_key=os.environ.get("OPENAI_API_KEY"),
            google_key=os.environ.get("GEMINI_API_KEY"),
        )

    @property
    def ai(self) -> Optional[AIAccount]:
        """The AI provider to use: the first of Anthropic, OpenAI and Google that has a key."""
        for provider, key in (("anthropic", self.anthropic_key), ("openai", self.openai_key), ("google", self.google_key)):
            if key:
                return AIAccount(provider, key)
        return None

    @property
    def has_adzuna(self) -> bool:
        return bool(self.adzuna_app_id and self.adzuna_app_key)

    def require_for_cv_search(self) -> None:
        if not self.ai:
            raise MissingCredentialsError(
                "An Anthropic, OpenAI or Google API key is needed (ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY; "
                "see .env.example)."
            )
        if not self.has_adzuna and not self.serpapi_key:
            raise MissingCredentialsError(
                "Keys for at least one job board are needed: Adzuna (ADZUNA_APP_ID and ADZUNA_APP_KEY) "
                "or SerpApi (SERPAPI_API_KEY). See .env.example."
            )


MIN_SECRET_LENGTH = 8  # shorter values are not real keys, and redacting them would garble ordinary words


def redact(text: str, *secrets: Optional[str]) -> str:
    """Remove known secrets from text that came back from a third party."""
    for secret in secrets:
        if secret and len(secret) >= MIN_SECRET_LENGTH:
            text = text.replace(secret, "[redacted]")
    return text
