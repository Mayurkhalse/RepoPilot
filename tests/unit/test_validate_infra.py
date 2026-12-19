"""Regression tests for Phase 8 static infrastructure validation (P1V-009)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.validate_infra import validate_template


@pytest.mark.unit
def test_validate_infra_catches_wildcard_actions_resources_env_and_agent_secrets(
    tmp_path: Path,
) -> None:
    bad_template = tmp_path / "bad_template.yaml"
    bad_template.write_text(
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  AgentRunnerFn:
    Type: AWS::Serverless::Function
    Properties:
      Handler: functions.agent_runner.handler.lambda_handler
      Environment:
        Variables:
          REPOPILOT_UNKNOWN_FLAG: "1"
      Policies:
        - Statement:
            Effect: Allow
            Action:
              - s3:*
              - secretsmanager:GetSecretValue
            Resource: "*"
""",
        encoding="utf-8",
    )
    errors = validate_template(bad_template)
    joined = "\n".join(errors)
    assert "REPOPILOT_UNKNOWN_FLAG" in joined
    assert "wildcard IAM Action 's3:*'" in joined
    assert "Secrets Manager access is forbidden" in joined
    assert "literal IAM Resource '*'" in joined


@pytest.mark.unit
def test_repo_template_scopes_embedding_model_id() -> None:
    text = Path("infra/template.yaml").read_text(encoding="utf-8")
    assert "HasEmbeddingModelId:" in text
    assert "foundation-model/${EmbeddingModelId}" in text
    assert validate_template(Path("infra/template.yaml")) == []
