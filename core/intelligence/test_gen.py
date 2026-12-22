"""AI-Generated Tests & Validation (F13).

Always writes proposals to dedicated `rp_generated_*` paths so existing repository tests
are never silently overwritten. Validates Python syntax and runs inside `SandboxRunner`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.intelligence.sandbox import SandboxRunner


@dataclass(frozen=True)
class GeneratedTestProposal:
    file_path: str
    test_code: str
    rationale: str
    status: str  # syntax_valid | syntax_invalid | passed | failed
    sandbox_output: str = ""


def _safe_generated_path(source_path: str) -> str:
    stem = Path(source_path).stem
    safe_stem = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in stem).strip("_") or "mod"
    return f"tests/generated/test_rp_generated_{safe_stem}.py"


def validate_python_test_syntax(code: str) -> tuple[bool, str]:
    try:
        ast.parse(code)
        return True, ""
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"


def generate_test_proposal(
    *,
    source_path: str,
    source_code: str,
    existing_test_paths: set[str] | None = None,
    llm_client: Any | None = None,
    run_in_sandbox: bool = False,
    execution_enabled: bool = False,
) -> GeneratedTestProposal:
    """Produce a validated, non-destructive test proposal for a changed source file.

    Distinguishes AST/`py_compile` syntax validation (`status="syntax_valid"`) from
    actual test execution (never executed unless `execution_enabled=True`).
    """
    target_path = _safe_generated_path(source_path)
    if existing_test_paths and target_path in existing_test_paths:
        target_path = target_path.replace(".py", "_new.py")

    rationale = f"Boundary/regression test coverage proposal for {source_path}"
    test_code = ""

    if llm_client is not None and hasattr(llm_client, "invoke_json"):
        prompt = (
            "Generate focused pytest unit tests for the following Python file. "
            "Respond strictly as JSON with keys 'test_code' (string) and 'rationale' (string). "
            "Do not import secrets or access the network.\n\n"
            f"File: {source_path}\n```python\n{source_code[:4000]}\n```"
        )
        try:
            resp = llm_client.invoke_json(prompt)
            if isinstance(resp, dict) and isinstance(resp.get("test_code"), str):
                test_code = resp["test_code"].strip()
                if isinstance(resp.get("rationale"), str) and resp["rationale"].strip():
                    rationale = resp["rationale"].strip()[:300]
        except Exception:  # noqa: BLE001 - fall back to deterministic skeleton
            test_code = ""

    if not test_code:
        module_label = Path(source_path).stem
        test_code = (
            f'"""Auto-generated test proposal for `{source_path}` (review first)."""\n\n'
            "from __future__ import annotations\n\n\n"
            f"def test_{module_label}_boundary_placeholder() -> None:\n"
            '    """Replace with concrete assertions for edge cases and regressions."""\n'
            "    assert True\n"
        )

    valid, err = validate_python_test_syntax(test_code)
    if not valid:
        return GeneratedTestProposal(
            file_path=target_path,
            test_code=test_code,
            rationale=rationale,
            status="syntax_invalid",
            sandbox_output=err,
        )

    if run_in_sandbox:
        runner = SandboxRunner()
        res = runner.run(
            language="python",
            check_name="syntax",
            files={target_path: test_code},
            timeout_seconds=15,
            execution_enabled=execution_enabled,
        )
        return GeneratedTestProposal(
            file_path=target_path,
            test_code=test_code,
            rationale=rationale,
            status="syntax_valid" if res.status == "passed" else "failed",
            sandbox_output=res.output_excerpt,
        )

    return GeneratedTestProposal(
        file_path=target_path,
        test_code=test_code,
        rationale=rationale,
        status="syntax_valid",
    )
