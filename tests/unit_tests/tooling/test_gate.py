# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Contracts of the pull request gate and the checks that it starts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.tooling import gate, model_check, mutation


def _steps(**options: bool) -> list[str]:
    changed = ["rpent/utils/streaming.py"]
    return [step.name for step in gate.plan("origin/main", changed, **options)]


def test_each_mode_runs_the_steps_that_it_promises() -> None:
    checks = ["rules", "lint", "manifests", "minimal install", "models", "mutation"]
    assert _steps(quick=False) == [*checks, "unit tests"]
    assert _steps(quick=False, unit_tests=False) == [*checks, "tests of the checks"]
    assert _steps(quick=True) == ["rules", "related tests"]


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["rpent/utils/streaming.py"], ["tests/unit_tests/rpent/utils"]),
        (["tests/tooling/gate.py"], ["tests/unit_tests/tooling"]),
        ([".agents/skills/code/check.py"], ["tests/unit_tests/skills"]),
        (
            ["components/infra/quality/component.toml"],
            ["tests/unit_tests/installs"],
        ),
        # The tests that read a data file sit above it.
        (
            ["tests/unit_tests/robots/fixtures/tool_schemas.json"],
            ["tests/unit_tests/robots"],
        ),
        # A shared conftest can change every test below it.
        (
            ["tests/unit_tests/conftest.py", "rpent/utils/streaming.py"],
            ["tests/unit_tests"],
        ),
        (["README.md", "docs/source-en/index.rst"], []),
    ],
)
def test_related_tests_mirror_the_changed_files(
    changed: list[str], expected: list[str]
) -> None:
    assert gate.related_tests(changed) == expected


@pytest.mark.parametrize(
    ("script", "outcome"),
    [
        ("print('fine')", "passed"),
        ("raise SystemExit(3)", "failed (exit 3)"),
        ("print('skipped: ruff')", "incomplete (a check was skipped)"),
    ],
)
def test_a_step_passes_only_if_it_ran_completely(script: str, outcome: str) -> None:
    result = gate.run(gate.Step("step", (sys.executable, "-c", script)))
    assert result.outcome == outcome
    assert result.passed == (outcome == "passed")


def test_gate_refuses_to_run_without_its_tools(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate, "MODULES", ("no_such_module",))
    assert gate.main(["--base", "HEAD"]) == 2
    assert "expected no_such_module" in capsys.readouterr().err


def test_only_a_test_or_mypy_catches_a_mutant() -> None:
    caught = ["a: killed", "b: timeout", "c: caught by type check"]
    not_caught = ["d: survived", "e: no tests", "f: segfault", "g: not checked"]
    results = "".join(f"    {line}\n" for line in caught + not_caught)
    assert mutation.missed(results) == (not_caught, 7)
    with pytest.raises(ValueError, match="expected at least one mutant"):
        mutation.missed("\n")


def test_model_checker_rejects_a_download_with_another_checksum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "other.jar").write_bytes(b"not TLC")
    monkeypatch.setattr(model_check, "TLC_URL", (tmp_path / "other.jar").as_uri())
    cache = tmp_path / "cache"
    with pytest.raises(RuntimeError, match="expected SHA-256"):
        model_check.fetch_tlc(cache)
    assert not cache.exists()


def test_a_model_without_a_case_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "forgotten.tla").write_text("not TLA+", encoding="utf-8")
    monkeypatch.setattr(model_check, "MODELS", tmp_path)
    monkeypatch.setattr(model_check, "CASES", ())
    monkeypatch.setattr(model_check, "fetch_tlc", lambda cache: cache)
    assert model_check.main() == 1
    assert "forgotten: expected a case" in capsys.readouterr().out


def test_each_model_rule_is_also_shown_to_fail() -> None:
    held = {(c.model, c.invariant) for c in model_check.CASES if c.holds}
    violated = {(c.model, c.invariant) for c in model_check.CASES if not c.holds}
    assert held == violated
