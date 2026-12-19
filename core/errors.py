"""Explicit domain errors for RepoPilot."""

from __future__ import annotations


class RepoPilotError(Exception):
    """Base exception for all RepoPilot errors."""


class ConfigError(RepoPilotError):
    """Raised when holiday-mode.yml or runtime configuration is invalid."""


class WebhookVerificationError(RepoPilotError):
    """Raised when a GitHub webhook signature cannot be verified."""


class AuthorizationError(RepoPilotError):
    """Raised when a caller lacks permission to perform an action."""


class GuardrailError(RepoPilotError):
    """Raised when an input or output guardrail fails unexpectedly."""


class RateLimitExceededError(RepoPilotError):
    """Raised when an hourly or daily rate limit cap is reached."""


class PolicyViolationError(RepoPilotError):
    """Raised when an action violates a deterministic policy rule."""


class ExternalServiceError(RepoPilotError):
    """Raised when an external service (GitHub, AWS, Bedrock) fails."""


class PluginError(RepoPilotError):
    """Raised when a plugin cannot be loaded or fails during execution."""
