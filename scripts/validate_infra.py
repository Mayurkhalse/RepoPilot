"""Static validator for infra/template.yaml (Lambda handlers, env vars, logs, IAM hygiene)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import yaml

from core.config import RuntimeSettings

_TEMPLATE_PATH = Path("infra/template.yaml")

VALID_LOG_RETENTION_DAYS: frozenset[int] = frozenset(
    {
        1,
        3,
        5,
        7,
        14,
        30,
        60,
        90,
        120,
        150,
        180,
        365,
        400,
        545,
        731,
        1096,
        1827,
        2192,
        2557,
        2922,
        3288,
        3653,
    }
)
EXPECTED_DEV_LOG_RETENTION_DAYS = 14


class _CFNSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass supporting CloudFormation intrinsic tags."""


def _cfn_tag_constructor(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return {f"!{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"!{tag_suffix}": loader.construct_sequence(node)}
    if isinstance(node, yaml.MappingNode):
        return {f"!{tag_suffix}": loader.construct_mapping(node)}
    return None


_CFNSafeLoader.add_multi_constructor("!", _cfn_tag_constructor)


def _extract_intrinsic(val: Any, names: tuple[str, ...]) -> Any | None:
    if isinstance(val, dict):
        for name in names:
            if name in val:
                return val[name]
    return None


def _normalize_cfn_expr(val: Any) -> str | None:
    """Normalize a CloudFormation string/intrinsic expression into a canonical string."""
    if isinstance(val, str):
        return val
    sub = _extract_intrinsic(val, ("!Sub", "Fn::Sub"))
    if isinstance(sub, str):
        return sub
    if isinstance(sub, list) and len(sub) >= 1 and isinstance(sub[0], str):
        return sub[0]
    ref = _extract_intrinsic(val, ("!Ref", "Ref"))
    if isinstance(ref, str):
        return f"${{{ref}}}"
    getatt = _extract_intrinsic(val, ("!GetAtt", "Fn::GetAtt"))
    if isinstance(getatt, str):
        return f"${{{getatt}}}"
    if isinstance(getatt, list) and len(getatt) == 2:
        return f"${{{getatt[0]}.{getatt[1]}}}"
    join = _extract_intrinsic(val, ("!Join", "Fn::Join"))
    if isinstance(join, list) and len(join) == 2 and isinstance(join[1], list):
        sep = str(join[0])
        parts: list[str] = []
        for item in join[1]:
            norm = _normalize_cfn_expr(item)
            if norm is None:
                return None
            parts.append(norm)
        return sep.join(parts)
    return None


def _resolve_retention_days(raw: Any, parameters: dict[str, Any]) -> tuple[int | None, str | None]:
    """Return `(resolved_days, error_message)` for a LogGroup RetentionInDays value."""
    if isinstance(raw, bool):
        return None, "RetentionInDays must be an integer, not boolean"
    if isinstance(raw, int):
        return raw, None
    ref = _extract_intrinsic(raw, ("!Ref", "Ref"))
    if isinstance(ref, str):
        param = parameters.get(ref)
        if not isinstance(param, dict):
            return None, f"RetentionInDays references unknown parameter '{ref}'"
        allowed = param.get("AllowedValues")
        if isinstance(allowed, list):
            for val in allowed:
                if isinstance(val, bool) or not isinstance(val, int):
                    return None, f"parameter '{ref}' AllowedValues contains non-integer '{val}'"
                if val not in VALID_LOG_RETENTION_DAYS:
                    return (
                        None,
                        f"parameter '{ref}' AllowedValues contains invalid retention '{val}'",
                    )
        default = param.get("Default")
        if isinstance(default, bool) or not isinstance(default, int):
            return None, f"parameter '{ref}' must define an integer Default retention"
        return default, None
    return None, f"unsupported RetentionInDays expression '{raw}'"


def _statement_log_resources(stmt: dict[str, Any]) -> list[str]:
    raw_res = stmt.get("Resource")
    res_list = raw_res if isinstance(raw_res, list) else ([raw_res] if raw_res is not None else [])
    out: list[str] = []
    for item in res_list:
        expr = _normalize_cfn_expr(item)
        if expr is not None:
            out.append(expr)
    return out


def validate_template(path: Path = _TEMPLATE_PATH) -> list[str]:
    """Validate SAM template handlers, env vars, CloudWatch log groups, and IAM hygiene."""
    errors: list[str] = []
    if not path.is_file():
        return [f"Template not found: {path}"]

    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_CFNSafeLoader)  # noqa: S506
    if not isinstance(data, dict):
        return ["Template YAML must decode to a mapping"]

    parameters = data.get("Parameters") or {}
    if not isinstance(parameters, dict):
        parameters = {}
    valid_fields = {f"REPOPILOT_{name.upper()}" for name in RuntimeSettings.model_fields}
    resources = data.get("Resources") or {}
    if not isinstance(resources, dict):
        return ["Template Resources must decode to a mapping"]

    # Collect CloudWatch LogGroup resources first
    log_groups: dict[str, str] = {}
    log_group_by_name: dict[str, str] = {}
    for logical_id, res in resources.items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::Logs::LogGroup":
            continue
        props = res.get("Properties") or {}
        raw_name = props.get("LogGroupName")
        norm_name = _normalize_cfn_expr(raw_name)
        if not norm_name:
            errors.append(f"{logical_id}: missing or unsupported LogGroupName")
            continue
        if norm_name in log_group_by_name:
            errors.append(
                f"{logical_id}: duplicate LogGroupName '{norm_name}' "
                f"(already used by {log_group_by_name[norm_name]})"
            )
        else:
            log_group_by_name[norm_name] = logical_id
        log_groups[logical_id] = norm_name

        if "RetentionInDays" not in props:
            errors.append(f"{logical_id}: missing RetentionInDays")
        else:
            days, err = _resolve_retention_days(props.get("RetentionInDays"), parameters)
            if err:
                errors.append(f"{logical_id}: {err}")
            elif days is not None:
                if days not in VALID_LOG_RETENTION_DAYS:
                    errors.append(
                        f"{logical_id}: RetentionInDays '{days}' is not a valid CloudWatch value"
                    )
                elif days != EXPECTED_DEV_LOG_RETENTION_DAYS:
                    errors.append(
                        f"{logical_id}: dev RetentionInDays must be "
                        f"{EXPECTED_DEV_LOG_RETENTION_DAYS} (got {days})"
                    )

    matched_log_groups: set[str] = set()
    fn_count = 0

    for logical_id, res in resources.items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::Serverless::Function":
            continue
        fn_count += 1
        props = res.get("Properties") or {}
        handler = str(props.get("Handler") or "")
        if not handler or "." not in handler:
            errors.append(f"{logical_id}: invalid or missing Handler '{handler}'")
            continue
        mod_path, attr = handler.rsplit(".", 1)
        try:
            mod = importlib.import_module(mod_path)
            target = getattr(mod, attr, None)
            if not callable(target):
                errors.append(f"{logical_id}: handler '{handler}' is missing or not callable")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{logical_id}: failed to import '{mod_path}': {exc}")

        # Validate per-function REPOPILOT_* env vars
        fn_env = (props.get("Environment") or {}).get("Variables") or {}
        for env_key in fn_env:
            if env_key.startswith("REPOPILOT_") and env_key not in valid_fields:
                errors.append(f"{logical_id}: unknown REPOPILOT env var '{env_key}'")

        # Match Lambda to explicit CloudWatch LogGroup
        fn_name_expr = _normalize_cfn_expr(props.get("FunctionName")) or f"${{{logical_id}}}"
        expected_lg_name = f"/aws/lambda/{fn_name_expr}"
        logging_cfg = props.get("LoggingConfig") or {}
        lg_ref = _extract_intrinsic(logging_cfg.get("LogGroup"), ("!Ref", "Ref"))
        if isinstance(lg_ref, str) and lg_ref in log_groups:
            matched_lg_id: str | None = lg_ref
            if log_groups[lg_ref] != expected_lg_name:
                errors.append(
                    f"{logical_id}: LogGroup '{lg_ref}' name '{log_groups[lg_ref]}' "
                    f"does not match expected '{expected_lg_name}'"
                )
        elif expected_lg_name in log_group_by_name:
            matched_lg_id = log_group_by_name[expected_lg_name]
        else:
            matched_lg_id = None
            errors.append(
                f"{logical_id}: missing explicit AWS::Logs::LogGroup for '{expected_lg_name}'"
            )

        if matched_lg_id is not None:
            matched_log_groups.add(matched_lg_id)

        # Check IAM policies (inline or explicit AWS::IAM::Role) for wildcards & scoped logs
        has_create_stream = False
        has_put_events = False
        policy_statements: list[dict[str, Any]] = []
        for policy in props.get("Policies") or []:
            if not isinstance(policy, dict) or "Statement" not in policy:
                continue
            stmts = policy["Statement"]
            policy_statements.extend([stmts] if isinstance(stmts, dict) else list(stmts or []))

        role_ref = _extract_intrinsic(props.get("Role"), ("!GetAtt", "Fn::GetAtt"))
        role_id = (
            role_ref.split(".", 1)[0]
            if isinstance(role_ref, str)
            else (str(role_ref[0]) if isinstance(role_ref, list) and len(role_ref) >= 1 else None)
        )
        if role_id and role_id in resources:
            role_props = (resources[role_id] or {}).get("Properties") or {}
            for r_pol in role_props.get("Policies") or []:
                if not isinstance(r_pol, dict):
                    continue
                doc = r_pol.get("PolicyDocument") or {}
                r_stmts = doc.get("Statement")
                policy_statements.extend(
                    [r_stmts] if isinstance(r_stmts, dict) else list(r_stmts or [])
                )

        for stmt in policy_statements:
            actions = stmt.get("Action")
            action_list = [actions] if isinstance(actions, str) else list(actions or [])
            log_resources = _statement_log_resources(stmt)
            for act in action_list:
                act_str = str(act)
                if act_str == "*" or act_str.endswith(":*"):
                    errors.append(f"{logical_id}: wildcard IAM Action '{act_str}' is forbidden")
                if logical_id == "AgentRunnerFn" and act_str.lower().startswith("secretsmanager:"):
                    errors.append(
                        "AgentRunnerFn: Secrets Manager access is forbidden by architecture"
                    )
                if act_str in {"logs:CreateLogStream", "logs:PutLogEvents"}:
                    if matched_lg_id is not None:
                        expected_arn_prefix = f"${{{matched_lg_id}.Arn}}"
                        if any(
                            r.startswith("arn:aws:logs:*") or r.endswith(":*:*")
                            for r in log_resources
                        ):
                            errors.append(
                                f"{logical_id}: overly broad CloudWatch Logs resource "
                                f"for '{act_str}'"
                            )
                        elif any(expected_arn_prefix in r for r in log_resources):
                            if act_str == "logs:CreateLogStream":
                                has_create_stream = True
                            else:
                                has_put_events = True
            raw_res = stmt.get("Resource")
            res_list = (
                raw_res if isinstance(raw_res, list) else ([raw_res] if raw_res is not None else [])
            )
            if any(str(r).strip() == "*" for r in res_list):
                errors.append(f"{logical_id}: literal IAM Resource '*' is forbidden")

        if matched_lg_id is not None and not (has_create_stream and has_put_events):
            errors.append(
                f"{logical_id}: missing scoped logs:CreateLogStream/logs:PutLogEvents "
                f"permission targeting {matched_lg_id}"
            )

    # Check for orphaned log groups not associated with any Lambda
    for lg_id in sorted(set(log_groups) - matched_log_groups):
        errors.append(f"{lg_id}: orphaned AWS::Logs::LogGroup not referenced by any Lambda")

    if fn_count == 0:
        errors.append("No AWS::Serverless::Function resources found in template")

    # Validate global REPOPILOT_* env vars match RuntimeSettings fields
    globals_env = (
        ((data.get("Globals") or {}).get("Function") or {}).get("Environment") or {}
    ).get("Variables") or {}
    for env_key in globals_env:
        if env_key.startswith("REPOPILOT_") and env_key not in valid_fields:
            errors.append(f"Unknown REPOPILOT env var in Globals: '{env_key}'")

    return errors


def main() -> int:
    errors = validate_template()
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(
        "infra/template.yaml static validation passed "
        "(handlers, env vars, CloudWatch log groups, IAM hygiene)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
