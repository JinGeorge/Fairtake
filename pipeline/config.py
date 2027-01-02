"""Load config.yaml into typed, read-only settings.

The file is chosen in this order:
1. the path passed to ``load_config()``
2. the ``FAIRTAKE_CONFIG`` environment variable
3. ``config.yaml`` at the repository root

Unknown keys are rejected, so a typo in the file fails loudly instead of being ignored.
"""

from __future__ import annotations

import os
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yaml"
CONFIG_ENV_VAR = "FAIRTAKE_CONFIG"
MODEL_PLACEHOLDER = "CHANGE_ME"


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderSettings(_Settings):
    provider: str
    api_key_env: str
    base_url: str | None = None
    timeout_s: float = Field(default=120, gt=0)
    max_retries: int = Field(default=3, ge=0)


class CallModels(_Settings):
    call3_write: str
    call4_privacy: str
    find_names: str
    single_group: str
    baseline: str


class Price(_Settings):
    input: float = Field(ge=0)  # USD per million input tokens
    output: float = Field(ge=0)  # USD per million output tokens


class LLMSettings(ProviderSettings):
    cache_dir: str | None = None
    temperature: float | None = Field(default=0, ge=0, le=2)
    max_output_tokens: int = Field(default=16000, ge=256)
    # Lower caps for single calls (keys are llm.models slots), so a runaway answer fails fast.
    max_output_tokens_by_call: dict[str, int] = Field(default_factory=dict)
    strict_schema: bool = True
    # How the JSON shape is enforced: json_schema (OpenAI structured outputs), guided_json
    # (self-hosted vLLM guided decoding; the hosted NIM API rejects it) or prompt (schema in the prompt, checked in code).
    structured_output: Literal["json_schema", "guided_json", "prompt"] = "json_schema"
    max_tokens_param: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    top_p: float | None = Field(default=None, gt=0, le=1)
    extra_body: dict[str, Any] = Field(default_factory=dict)  # extra request fields, sent as is
    prices: dict[str, Price] = Field(default_factory=dict)
    models: CallModels

    @field_validator("max_output_tokens_by_call")
    @classmethod
    def _known_calls(cls, caps: dict[str, int]) -> dict[str, int]:
        unknown = sorted(set(caps) - set(CallModels.model_fields))
        if unknown:
            raise ValueError(f"unknown call slots: {unknown}")
        low = sorted(call for call, cap in caps.items() if cap < 256)
        if low:
            raise ValueError(f"caps below 256 tokens: {low}")
        return caps

    def output_cap(self, call: str) -> int:
        return self.max_output_tokens_by_call.get(call, self.max_output_tokens)


class JudgeSettings(ProviderSettings):
    """The evaluation's judge (spec §20). The app never uses it."""

    model: str
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int = Field(default=16000, ge=256)
    max_tokens_param: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    structured_output: Literal["json_schema", "guided_json", "prompt"] = "json_schema"
    extra_body: dict[str, Any] = Field(default_factory=dict)
    max_calls: int = Field(default=60, ge=1)

    def as_llm(self, llm: LLMSettings) -> LLMSettings:
        """Settings for ``LLMClient`` with the judge's model in every slot."""
        own = self.model_dump(exclude={"model", "max_calls"})
        models = CallModels(**dict.fromkeys(CallModels.model_fields, self.model))
        return LLMSettings(**own, models=models, cache_dir=llm.cache_dir)


class PipelineSettings(_Settings):
    min_respondents: int = Field(ge=1)
    min_words: int = Field(ge=0)
    max_stances: int = Field(ge=1)
    clear_majority: float = Field(gt=0.5, le=1.0)
    plurality_margin: float = Field(ge=0.0, lt=1.0)
    min_group: int = Field(ge=1)
    leak_ngram: int = Field(ge=3)
    shuffle: bool
    privacy_review: bool

    @property
    def clear_majority_exact(self) -> Fraction:
        """Threshold as an exact fraction, so 24/40 compares equal to 0.60."""
        return Fraction(str(self.clear_majority))

    @property
    def plurality_margin_exact(self) -> Fraction:
        return Fraction(str(self.plurality_margin))


class ScrubSettings(_Settings):
    unit_pattern: str
    email_pattern: str
    phone_min_digits: int = Field(ge=5)


class EvalSettings(_Settings):
    n_runs: int = Field(ge=1)
    workers: int = Field(default=1, ge=1)
    polls_dir: str
    answer_keys_dir: str
    overlays_dir: str
    results_dir: str

    def path(self, name: str) -> Path:
        """Resolve one of the directory settings against the repository root."""
        return (REPO_ROOT / getattr(self, name)).resolve()


class DemoConfig(_Settings):
    """Limits of the public demo (``app.demo``). Used only when ``FAIRTAKE_DEMO`` is on."""

    workspace_hours: int = Field(default=24, ge=1)
    max_workspaces: int = Field(default=200, ge=1)
    workspaces_per_hour: int = Field(default=5, ge=1)
    max_polls: int = Field(default=8, ge=1)
    max_links: int = Field(default=40, ge=1)
    analyses_per_workspace: int = Field(default=5, ge=0)
    analyses_per_day: int = Field(default=100, ge=0)


class AppConfig(_Settings):
    """Web app tunables (Fairtake_app.md). Secrets live in .env, never here."""

    max_response_chars: int = Field(default=1000, ge=1)
    max_question_chars: int = Field(default=500, ge=1)
    max_sub_questions: int = Field(default=5, ge=0)
    min_links_per_poll: int = Field(default=5, ge=1)
    max_links_per_poll: int = Field(default=200, ge=1)
    max_open_poll_responses: int = Field(default=200, ge=1)
    base_url: str = "http://127.0.0.1:8000"
    rate_limit_per_minute: int = Field(default=30, ge=1)
    report_rate_limit_per_minute: int = Field(default=120, ge=1)
    worker_interval_s: float = Field(default=2.0, gt=0)
    # Organiser sign-in (app spec §9).
    email_backend: Literal["console", "smtp"] = "console"  # console prints sign-in links; refused in production
    login_token_minutes: int = Field(default=15, ge=1)
    session_days: int = Field(default=30, ge=1)
    signin_rate_limit_per_minute: int = Field(default=10, ge=1)
    signin_emails_per_hour: int = Field(default=5, ge=1)
    # Member email lists (app spec §2.1).
    member_emails_per_day: int = Field(default=500, ge=1)
    member_email_batch: int = Field(default=20, ge=1)
    member_link_requests_per_hour: int = Field(default=5, ge=1)
    # Retention (app spec §4).
    retention_days: int = Field(default=14, ge=1)
    demo: DemoConfig = Field(default_factory=DemoConfig)


class Settings(_Settings):
    llm: LLMSettings
    judge: JudgeSettings
    pipeline: PipelineSettings
    scrub: ScrubSettings
    eval: EvalSettings
    app: AppConfig = Field(default_factory=AppConfig)


def config_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env = os.environ.get(CONFIG_ENV_VAR)
    return Path(env) if env else DEFAULT_CONFIG_PATH


def load_config(path: str | Path | None = None) -> Settings:
    source = config_path(path)
    with open(source, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{source} does not contain a YAML mapping")
    return Settings.model_validate(data)
