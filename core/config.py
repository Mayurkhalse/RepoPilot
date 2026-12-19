"""Strict configuration loading and validation for holiday-mode.yml (README §7)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.errors import ConfigError


class StrictModel(BaseModel):
    """Base config model rejecting unknown keys."""

    model_config = ConfigDict(extra="forbid")


class DigestConfig(StrictModel):
    github_issue: bool = True
    email: list[str] = Field(default_factory=list)
    sns_topic: bool = True


class HolidayModeConfig(StrictModel):
    back_on: str
    timezone: str = "UTC"
    digest: DigestConfig = Field(default_factory=DigestConfig)

    @field_validator("back_on", mode="before")
    @classmethod
    def coerce_date_to_iso(cls, value: Any) -> Any:
        if isinstance(value, date):
            return value.isoformat()
        return value


class AgentConfig(StrictModel):
    mode: Literal["comment_only", "comment_and_merge"] = "comment_only"
    reply_to_issues: bool = True
    reply_sources: list[Literal["readme", "docs", "closed_issues"]] = Field(
        default_factory=lambda: ["readme", "docs", "closed_issues"]  # type: ignore[arg-type]
    )
    fallback_reply: str = "A maintainer will look at this after {back_on}."
    duplicate_threshold: float = Field(default=0.88, ge=0.0, le=1.0)


class TierThresholds(StrictModel):
    suspicious: float = Field(ge=0.0, le=1.0)
    blocked: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_order(self) -> TierThresholds:
        if self.suspicious >= self.blocked:
            raise ValueError("suspicious threshold must be strictly less than blocked threshold")
        return self


class InputGuardThresholds(StrictModel):
    trusted: TierThresholds = Field(
        default_factory=lambda: TierThresholds(suspicious=0.60, blocked=0.90)
    )
    known: TierThresholds = Field(
        default_factory=lambda: TierThresholds(suspicious=0.45, blocked=0.80)
    )
    new: TierThresholds = Field(
        default_factory=lambda: TierThresholds(suspicious=0.30, blocked=0.65)
    )


class InputGuardConfig(StrictModel):
    plugins: list[str] = Field(
        default_factory=lambda: ["heuristics", "ml_classifier", "bedrock_guardrails"]
    )
    thresholds: InputGuardThresholds = Field(default_factory=InputGuardThresholds)
    max_field_chars: int = Field(default=20000, gt=0)


class OutputGuardConfig(StrictModel):
    plugins: list[str] = Field(default_factory=lambda: ["comment_filter", "action_validator"])
    link_allowlist: list[str] = Field(default_factory=list)
    required_footer: bool = True
    max_comment_chars: int = Field(default=4000, gt=0)


class GuardrailsConfig(StrictModel):
    input: InputGuardConfig = Field(default_factory=InputGuardConfig)
    output: OutputGuardConfig = Field(default_factory=OutputGuardConfig)


class SizeThreshold(StrictModel):
    max_lines: int = Field(gt=0)
    max_files: int = Field(gt=0)


class PRSizeConfig(StrictModel):
    small: SizeThreshold = Field(default_factory=lambda: SizeThreshold(max_lines=50, max_files=2))
    medium: SizeThreshold = Field(
        default_factory=lambda: SizeThreshold(max_lines=300, max_files=10)
    )


class PRClassificationConfig(StrictModel):
    docs_globs: list[str] = Field(default_factory=lambda: ["**/*.md", "docs/**"])
    security_paths: list[str] = Field(
        default_factory=lambda: [".github/workflows/**", "**/auth/**", "**/secrets*", "Dockerfile"]
    )
    public_api_globs: list[str] = Field(default_factory=lambda: ["src/api/**"])
    size: PRSizeConfig = Field(default_factory=PRSizeConfig)


class MergeTypeRule(StrictModel):
    allow: bool = False
    requires: list[str] = Field(default_factory=list)
    veto_window_hours: int = Field(default=2, ge=0)


class MergePolicyConfig(StrictModel):
    enabled: bool = False
    method: Literal["merge", "squash", "rebase"] = "squash"
    sandbox_ci_if_files_over: int = Field(default=5, ge=0)
    types: dict[str, MergeTypeRule] = Field(
        default_factory=lambda: {
            "docs": MergeTypeRule(allow=True, requires=["ci"], veto_window_hours=2),
            "small_fix": MergeTypeRule(
                allow=True, requires=["ci", "generated_tests"], veto_window_hours=12
            ),
            "medium": MergeTypeRule(
                allow=False,
                requires=["ci", "generated_tests", "maintainer_ack"],
                veto_window_hours=24,
            ),
            "dependency": MergeTypeRule(allow=False),
            "feature": MergeTypeRule(allow=False),
            "breaking": MergeTypeRule(allow=False),
            "security_sensitive": MergeTypeRule(allow=False),
        }
    )


class HardFloorOverride(StrictModel):
    i_understand_the_risk: bool = False


class HardFloorConfig(StrictModel):
    never_merge_paths: list[str] = Field(
        default_factory=lambda: [".github/workflows/**", "**/auth/**", "package.json"]
    )
    never_merge_trust_tiers: list[Literal["trusted", "known", "new"]] = Field(
        default_factory=lambda: ["new"]  # type: ignore[arg-type]
    )
    never_merge_verdicts: list[Literal["clean", "suspicious", "blocked"]] = Field(
        default_factory=lambda: ["suspicious", "blocked"]  # type: ignore[arg-type]
    )
    require_ci_pass: bool = True
    override: HardFloorOverride = Field(default_factory=HardFloorOverride)


class PostMergeConfig(StrictModel):
    watch_minutes: int = Field(default=30, ge=0)
    on_failure: Literal["revert_pr", "notify_only"] = "revert_pr"
    circuit_breaker: bool = True


class IncidentTriggersConfig(StrictModel):
    dlq_depth: int = Field(default=5, ge=1)
    processor_error_rate_percent: int = Field(default=20, ge=1, le=100)
    quarantine_per_10_min: int = Field(default=5, ge=1)
    webhook_events_per_minute: int = Field(default=120, ge=1)
    github_error_rate_percent: int = Field(default=25, ge=1, le=100)
    sandbox_failures_per_hour: int = Field(default=5, ge=1)
    budget_degrade_percent: int = Field(default=80, ge=1, le=100)
    budget_halt_percent: int = Field(default=100, ge=1, le=100)


class IncidentAutoResumeConfig(StrictModel):
    degraded: bool = True
    safe_mode: bool = False
    healthy_minutes: int = Field(default=15, ge=1)


class IncidentPolicyConfig(StrictModel):
    enabled: bool = True
    notify_email: list[str] = Field(default_factory=list)
    reminder_hours: int = Field(default=6, ge=1)
    max_emails_per_day: int = Field(default=12, ge=1)
    triggers: IncidentTriggersConfig = Field(default_factory=IncidentTriggersConfig)
    auto_resume: IncidentAutoResumeConfig = Field(default_factory=IncidentAutoResumeConfig)


class LimitsConfig(StrictModel):
    agent_invocations_per_hour: int = Field(default=30, ge=1)
    comments_per_hour: int = Field(default=20, ge=1)
    labels_per_hour: int = Field(default=60, ge=1)
    merges_per_hour: int = Field(default=3, ge=1)
    sandbox_runs_per_day: int = Field(default=20, ge=1)


class SandboxConfig(StrictModel):
    language: str = "python"
    test_command: str = "auto"
    timeout_minutes: int = Field(default=15, ge=1, le=60)
    cpu: int = Field(default=1024, ge=256)
    memory: int = Field(default=2048, ge=512)


class KnowledgeConfig(StrictModel):
    provider: str = "embeddings_index"
    max_docs: int = Field(default=200, ge=1)


class PluginsConfig(StrictModel):
    guards: list[str] = Field(
        default_factory=lambda: ["heuristics", "ml_classifier", "bedrock_guardrails"]
    )
    classifiers: list[str] = Field(default_factory=lambda: ["rule_based"])
    verifiers: list[str] = Field(default_factory=lambda: ["ci_status"])
    output_guards: list[str] = Field(default_factory=lambda: ["comment_filter", "action_validator"])
    knowledge: list[str] = Field(default_factory=lambda: ["embeddings_index"])


class Config(StrictModel):
    """Top-level RepoPilot configuration loaded from holiday-mode.yml."""

    version: Literal[1] = 1
    holiday_mode: HolidayModeConfig
    agent: AgentConfig = Field(default_factory=AgentConfig)
    guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)
    pr_classification: PRClassificationConfig = Field(default_factory=PRClassificationConfig)
    merge_policy: MergePolicyConfig = Field(default_factory=MergePolicyConfig)
    hard_floor: HardFloorConfig = Field(default_factory=HardFloorConfig)
    post_merge: PostMergeConfig = Field(default_factory=PostMergeConfig)
    incident_policy: IncidentPolicyConfig = Field(default_factory=IncidentPolicyConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)

    @model_validator(mode="after")
    def enforce_safety_rules(self) -> Config:
        # Rule 1: security_sensitive merge requires explicit override flag
        sec_rule = self.merge_policy.types.get("security_sensitive")
        if sec_rule and sec_rule.allow and not self.hard_floor.override.i_understand_the_risk:
            raise ValueError(
                "merge_policy.types.security_sensitive.allow cannot be true "
                "unless hard_floor.override.i_understand_the_risk is true"
            )

        # Rule 2: Allowing medium requires maintainer_ack
        med_rule = self.merge_policy.types.get("medium")
        if med_rule and med_rule.allow and "maintainer_ack" not in med_rule.requires:
            raise ValueError(
                "merge_policy.types.medium.allow requires 'maintainer_ack' in requires"
            )

        # Rule 3: Any allowed merge type must require 'ci'
        for pr_type, rule in self.merge_policy.types.items():
            if rule.allow and "ci" not in rule.requires:
                raise ValueError(f"merge_policy.types.{pr_type}.allow requires 'ci' in requires")
        return self


def load_config_from_dict(data: dict[str, Any]) -> Config:
    """Validate and construct Config from a parsed dictionary."""
    if not isinstance(data, dict):
        raise ConfigError("Configuration must be a mapping")
    try:
        return Config.model_validate(data)
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"Invalid holiday-mode configuration: {exc}") from exc


def load_config_yaml(raw_yaml: str) -> Config:
    """Parse and validate a YAML string into Config."""
    try:
        data = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Malformed YAML configuration: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("Configuration YAML must decode to a mapping")
    return load_config_from_dict(data)


def load_config(path: str | Path) -> Config:
    """Load and validate holiday-mode.yml from disk."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise ConfigError(f"Configuration file not found: {cfg_path}")
    return load_config_yaml(cfg_path.read_text(encoding="utf-8"))


class RuntimeSettings(BaseSettings):
    """Environment-driven runtime settings (no hardcoded secrets or model IDs)."""

    model_config = SettingsConfigDict(env_prefix="REPOPILOT_", extra="ignore")

    environment: str = "local"
    aws_region: str = "us-east-1"
    aws_endpoint_url: str | None = None
    ddb_table_name: str = "repopilot"
    s3_bucket_name: str = "repopilot-artifacts"
    sqs_queue_url: str = ""
    sns_topic_arn: str = ""
    ses_sender_email: str = ""
    github_app_id: str = ""
    github_webhook_secret_name: str = "repopilot/github-webhook-secret"  # noqa: S105
    github_app_key_secret_name: str = "repopilot/github-app-key"  # noqa: S105
    bedrock_model_id: str = ""
    bedrock_embedding_model_id: str = ""
    bedrock_guardrail_id: str = ""
    bedrock_guardrail_version: str = "DRAFT"
    agent_runner_fn: str = ""
    action_executor_fn: str = ""
    session_control_fn: str = ""
    require_explicit_merge_approval: bool = True
