"""Static validator for infra/template.yaml (Lambda handlers, env vars, IAM hygiene)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import yaml

from core.config import RuntimeSettings

_TEMPLATE_PATH = Path("infra/template.yaml")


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


def validate_template(path: Path = _TEMPLATE_PATH) -> list[str]:
    """Validate SAM template handlers, REPOPILOT_* env vars, and wildcard IAM actions."""
    errors: list[str] = []
    if not path.is_file():
        return [f"Template not found: {path}"]

    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_CFNSafeLoader)  # noqa: S506
    if not isinstance(data, dict):
        return ["Template YAML must decode to a mapping"]

    # 1. Validate all Lambda Handler references, env vars, and IAM hygiene
    valid_fields = {f"REPOPILOT_{name.upper()}" for name in RuntimeSettings.model_fields}
    resources = data.get("Resources") or {}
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

        # 2. Validate per-function REPOPILOT_* env vars
        fn_env = (props.get("Environment") or {}).get("Variables") or {}
        for env_key in fn_env:
            if env_key.startswith("REPOPILOT_") and env_key not in valid_fields:
                errors.append(f"{logical_id}: unknown REPOPILOT env var '{env_key}'")

        # 3. Check IAM policies for wildcard actions, Resource: "*", and AgentRunner secrets
        for policy in props.get("Policies") or []:
            if not isinstance(policy, dict) or "Statement" not in policy:
                continue
            stmts = policy["Statement"]
            if isinstance(stmts, dict):
                stmts = [stmts]
            for stmt in stmts:
                actions = stmt.get("Action")
                action_list = [actions] if isinstance(actions, str) else list(actions or [])
                for act in action_list:
                    act_str = str(act)
                    if act_str == "*" or act_str.endswith(":*"):
                        errors.append(f"{logical_id}: wildcard IAM Action '{act_str}' is forbidden")
                    if logical_id == "AgentRunnerFn" and act_str.lower().startswith(
                        "secretsmanager:"
                    ):
                        errors.append(
                            "AgentRunnerFn: Secrets Manager access is forbidden by architecture"
                        )
                raw_res = stmt.get("Resource")
                res_list = [raw_res] if isinstance(raw_res, str) else list(raw_res or [])
                if any(str(r).strip() == "*" for r in res_list):
                    errors.append(f"{logical_id}: literal IAM Resource '*' is forbidden")

    if fn_count == 0:
        errors.append("No AWS::Serverless::Function resources found in template")

    # 4. Validate global REPOPILOT_* env vars match RuntimeSettings fields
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
    print("infra/template.yaml static validation passed (handlers, env vars, IAM hygiene).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
