"""Regression tests for Phase 8 & 9.1 static infrastructure validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.validate_infra import validate_template


def _write_tpl(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.unit
def test_repo_template_passes_all_static_checks_and_scopes_embedding_model() -> None:
    import yaml

    from scripts.validate_infra import _CFNSafeLoader

    raw = Path("infra/template.yaml").read_text(encoding="utf-8")
    assert "foundation-model/*" not in raw
    assert "guardrail/*" not in raw
    assert "bedrock:ApplyGuardrail" not in raw
    assert "inference-profile" not in raw

    data = yaml.load(raw, Loader=_CFNSafeLoader)  # noqa: S506
    params = data["Parameters"]
    for p_name in ("BedrockModelId", "EmbeddingModelId", "GitHubAppId"):
        assert "Default" not in params[p_name], f"{p_name} must be mandatory"
        assert params[p_name]["MinLength"] == 1
        assert "AllowedPattern" in params[p_name]
    assert params["GitHubAppId"]["AllowedPattern"] == "^[0-9]+$"

    import tomllib

    samcfg = tomllib.loads(Path("samconfig.toml").read_text(encoding="utf-8"))
    assert samcfg["dev"]["global"]["parameters"]["profile"] == "repopilot"

    agent_policies = data["Resources"]["AgentRunnerFn"]["Properties"]["Policies"]
    bedrock_stmts = [
        p["Statement"]
        for p in agent_policies
        if isinstance(p, dict)
        and "Statement" in p
        and str(p["Statement"].get("Action", "")).startswith("bedrock:")
    ]
    assert bedrock_stmts == [
        {
            "Effect": "Allow",
            "Action": "bedrock:InvokeModel",
            "Resource": {
                "!Sub": "arn:aws:bedrock:${AWS::Region}::foundation-model/${BedrockModelId}"
            },
        },
        {
            "Effect": "Allow",
            "Action": "bedrock:InvokeModel",
            "Resource": {
                "!Sub": "arn:aws:bedrock:${AWS::Region}::foundation-model/${EmbeddingModelId}"
            },
        },
    ]
    assert validate_template(Path("infra/template.yaml")) == []


@pytest.mark.unit
def test_event_processor_uses_explicit_role_with_scoped_sqs_no_managed_sqs_policy() -> None:
    import yaml

    from scripts.validate_infra import _CFNSafeLoader

    raw = Path("infra/template.yaml").read_text(encoding="utf-8")
    assert "AWSLambdaSQSQueueExecutionRole" not in raw

    data = yaml.load(raw, Loader=_CFNSafeLoader)  # noqa: S506
    ep_props = data["Resources"]["EventProcessorFn"]["Properties"]
    assert ep_props["Role"] == {"!GetAtt": "EventProcessorFnRole.Arn"}
    assert ep_props["Events"]["SQSEvents"]["Properties"]["Queue"] == {"!GetAtt": "EventsQueue.Arn"}

    role_props = data["Resources"]["EventProcessorFnRole"]["Properties"]
    assert role_props["ManagedPolicyArns"] == [
        "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess",
    ]
    stmts = role_props["Policies"][0]["PolicyDocument"]["Statement"]
    sqs_stmts = [
        s
        for s in stmts
        if any(
            str(a).startswith("sqs:")
            for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        )
    ]
    assert sqs_stmts == [
        {
            "Effect": "Allow",
            "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
            "Resource": {"!GetAtt": "EventsQueue.Arn"},
        }
    ]


@pytest.mark.unit
def test_sqs_queues_enable_managed_sse() -> None:
    import yaml

    from scripts.validate_infra import _CFNSafeLoader

    data = yaml.load(Path("infra/template.yaml").read_text(encoding="utf-8"), Loader=_CFNSafeLoader)  # noqa: S506
    for q_name in ("EventsQueue", "EventsDLQ"):
        assert data["Resources"][q_name]["Properties"]["SqsManagedSseEnabled"] is True


@pytest.mark.unit
def test_validate_infra_catches_wildcard_actions_resources_env_and_agent_secrets(
    tmp_path: Path,
) -> None:
    bad_template = _write_tpl(
        tmp_path,
        "bad_iam.yaml",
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
    )
    errors = validate_template(bad_template)
    joined = "\n".join(errors)
    assert "REPOPILOT_UNKNOWN_FLAG" in joined
    assert "wildcard IAM Action 's3:*'" in joined
    assert "Secrets Manager access is forbidden" in joined
    assert "literal IAM Resource '*'" in joined


@pytest.mark.unit
def test_validate_infra_accepts_valid_log_group_and_sam_generated_name(tmp_path: Path) -> None:
    tpl = _write_tpl(
        tmp_path,
        "valid_sam_name.yaml",
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  DigestFnLogGroup:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName:
        Fn::Join:
          - ""
          - - "/aws/lambda/"
            - Ref: DigestFn
      RetentionInDays: 14
  DigestFn:
    Type: AWS::Serverless::Function
    Properties:
      Handler: functions.digest.handler.lambda_handler
      LoggingConfig:
        LogGroup: !Ref DigestFnLogGroup
      Policies:
        - Statement:
            Effect: Allow
            Action:
              - logs:CreateLogStream
              - logs:PutLogEvents
            Resource:
              Fn::Sub: "${DigestFnLogGroup.Arn}:*"
""",
    )
    assert validate_template(tpl) == []


@pytest.mark.unit
def test_validate_infra_catches_missing_and_mismatched_log_groups(tmp_path: Path) -> None:
    missing_tpl = _write_tpl(
        tmp_path,
        "missing_lg.yaml",
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  DigestFn:
    Type: AWS::Serverless::Function
    Properties:
      FunctionName: !Sub "repopilot-${Stage}-digest"
      Handler: functions.digest.handler.lambda_handler
""",
    )
    assert any("missing explicit AWS::Logs::LogGroup" in e for e in validate_template(missing_tpl))

    wrong_name_tpl = _write_tpl(
        tmp_path,
        "wrong_name.yaml",
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  DigestFnLogGroup:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: !Sub "/aws/lambda/repopilot-${Stage}-wrong"
      RetentionInDays: 14
  DigestFn:
    Type: AWS::Serverless::Function
    Properties:
      FunctionName: !Sub "repopilot-${Stage}-digest"
      Handler: functions.digest.handler.lambda_handler
      LoggingConfig:
        LogGroup: !Ref DigestFnLogGroup
      Policies:
        - Statement:
            Effect: Allow
            Action:
              - logs:CreateLogStream
              - logs:PutLogEvents
            Resource: !Sub "${DigestFnLogGroup.Arn}:*"
""",
    )
    assert any("does not match expected" in e for e in validate_template(wrong_name_tpl))


@pytest.mark.unit
def test_validate_infra_retention_rules_and_duplicate_orphan_checks(tmp_path: Path) -> None:
    tpl = _write_tpl(
        tmp_path,
        "retention_and_dupes.yaml",
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Parameters:
  BadRetention:
    Type: Number
    Default: 15
    AllowedValues: [14, 15]
Resources:
  MissingRetLG:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: "/aws/lambda/a"
  InvalidRetLG:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: "/aws/lambda/b"
      RetentionInDays: 10
  NonDevRetLG:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: "/aws/lambda/c"
      RetentionInDays: 30
  ParamRetLG:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: "/aws/lambda/d"
      RetentionInDays: !Ref BadRetention
  DupLG:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName: "/aws/lambda/a"
      RetentionInDays: 14
  DigestFn:
    Type: AWS::Serverless::Function
    Properties:
      FunctionName: "a"
      Handler: functions.digest.handler.lambda_handler
      LoggingConfig:
        LogGroup: !Ref MissingRetLG
      Policies:
        - Statement:
            Effect: Allow
            Action:
              - logs:CreateLogStream
              - logs:PutLogEvents
            Resource: "arn:aws:logs:*:*:*"
""",
    )
    joined = "\n".join(validate_template(tpl))
    assert "MissingRetLG: missing RetentionInDays" in joined
    assert "InvalidRetLG: RetentionInDays '10' is not a valid CloudWatch value" in joined
    assert "NonDevRetLG: dev RetentionInDays must be 14 (got 30)" in joined
    assert "invalid retention '15'" in joined
    assert "duplicate LogGroupName '/aws/lambda/a'" in joined
    assert "overly broad CloudWatch Logs resource" in joined
    assert "missing scoped logs:CreateLogStream/logs:PutLogEvents" in joined
    assert "orphaned AWS::Logs::LogGroup" in joined


@pytest.mark.unit
def test_validate_infra_handles_getatt_and_missing_log_permissions(tmp_path: Path) -> None:
    tpl = _write_tpl(
        tmp_path,
        "getatt_and_missing_perms.yaml",
        """
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  DigestFnLogGroup:
    Type: AWS::Logs::LogGroup
    Properties:
      LogGroupName:
        Fn::Sub:
          - "/aws/lambda/${Name}"
          - Name: !GetAtt DigestFn.Arn
      RetentionInDays: 14
  DigestFn:
    Type: AWS::Serverless::Function
    Properties:
      Handler: functions.digest.handler.lambda_handler
      LoggingConfig:
        LogGroup: !Ref DigestFnLogGroup
      Policies:
        - Statement:
            Effect: Allow
            Action:
              - logs:*
            Resource: !Sub "${DigestFnLogGroup.Arn}:*"
""",
    )
    joined = "\n".join(validate_template(tpl))
    assert "wildcard IAM Action 'logs:*'" in joined
    assert "missing scoped logs:CreateLogStream/logs:PutLogEvents" in joined
