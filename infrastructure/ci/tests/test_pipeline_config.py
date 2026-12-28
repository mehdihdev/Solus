"""Pipeline policy checks; GitLab CI Lint remains the authoritative YAML validator."""

import fnmatch
import re
import shlex
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
#: No Python test job: the user removed `test:python` on 2026-09-12 (infrastructure/ci/README.md);
#: it came back on 2026-11-19 without that decision being shown and left again on 2026-11-21.
PYTHON_JOBS = {"lint:python", "typecheck:python"}
NODE_JOBS = {"lint:node", "typecheck:node", "test:node"}
SCAN = {"security:gitleaks"}
#: Frees the runner's disk before the other jobs of the same pipeline.
CLEAN = {"clean:runner"}
DEPLOY = {"build:api-image", "deploy:staging"}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _job(name: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    parents = CONFIG[name].get("extends", [])
    for parent in [parents] if isinstance(parents, str) else parents:
        result = _merge(result, _job(parent))
    return _merge(result, CONFIG[name])


def _included(rules: list[dict[str, Any]], variables: dict[str, str], changes: list[str]) -> bool:
    # Deliberately limited to this file's rules grammar. Unsupported expressions
    # fail loudly instead of pretending to implement GitLab's entire evaluator.
    for rule in rules:
        match = re.fullmatch(r'\$(\w+)(?: == "([^"]*)")?', rule["if"])
        assert match, f"Extend the policy check for this expression: {rule['if']}"
        actual = variables.get(match[1], "")
        if not (actual == match[2] if match[2] is not None else bool(actual)):
            continue
        if "changes" in rule and not any(
            fnmatch.fnmatchcase(path, pattern)
            or fnmatch.fnmatchcase(path, pattern.replace("/**/", "/"))
            for path in changes
            for pattern in rule["changes"]
        ):
            continue
        return rule.get("when") != "never"
    return False


def _jobs(source: str, branch: str = "", tag: str = "", change: str = "") -> set[str]:
    variables = {
        "CI_PIPELINE_SOURCE": source,
        "CI_COMMIT_BRANCH": branch,
        "CI_COMMIT_TAG": tag,
    }
    if not _included(CONFIG["workflow"]["rules"], variables, [change]):
        return set()
    result = set()
    for name in CONFIG:
        if name.startswith(".") or "stage" not in CONFIG[name]:
            continue
        rules = _job(name).get("rules")
        if rules is None:
            included = source != "merge_request_event"
        else:
            included = _included(rules, variables, [change])
        if included:
            result.add(name)
    return result


@pytest.mark.parametrize("source", ["push", "web", "schedule"])
def test_main_contains_only_image_build_and_staging_deploy(source: str) -> None:
    assert _jobs(source, branch="main") == DEPLOY


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("packages/api/src/solus_api/main.py", PYTHON_JOBS | SCAN),
        ("packages/api/pyproject.toml", PYTHON_JOBS | SCAN),
        ("libs/solus-telemetry/python/src/solus_telemetry/__init__.py", PYTHON_JOBS | SCAN),
        ("libs/solus-telemetry/python/tests/test_emitter.py", PYTHON_JOBS | SCAN),
        ("apps/desktop/src/renderer/main.tsx", NODE_JOBS | SCAN),
        (".gitlab-ci.yml", PYTHON_JOBS | NODE_JOBS | SCAN),
        ("integrations/mcp/code/solus/confine.py", PYTHON_JOBS | SCAN),
        ("uv.lock", PYTHON_JOBS | SCAN),
        ("docs/example.md", SCAN),
        ("infrastructure/ci/scan-secrets.sh", PYTHON_JOBS | SCAN),
        (".dockerignore", PYTHON_JOBS | SCAN),
        ("scripts/seed-provider-keys.py", PYTHON_JOBS | NODE_JOBS | SCAN),
        ("vitest.config.ts", NODE_JOBS | SCAN),
    ],
)
def test_merge_requests_keep_relevant_validation(change: str, expected: set[str]) -> None:
    assert _jobs("merge_request_event", change=change) == expected | CLEAN


def test_tags_keep_validation_without_deploying_staging() -> None:
    assert _jobs("push", tag="v1.0.0") == PYTHON_JOBS | NODE_JOBS | SCAN | CLEAN


def test_feature_push_does_not_duplicate_the_merge_request_pipeline() -> None:
    assert _jobs("push", branch="feature") == set()


def test_deployment_requires_a_successful_build_and_is_not_auto_interrupted() -> None:
    deploy = _job("deploy:staging")
    assert deploy["needs"] == ["build:api-image"]
    assert deploy["interruptible"] is False
    assert deploy.get("when", "on_success") == "on_success"


def test_the_runner_is_cleaned_before_every_other_job_and_never_blocks_them() -> None:
    """`needs: []` jobs queue in stage order on the one runner: the first stage goes first."""
    clean = _job("clean:runner")
    assert CONFIG["stages"][0] == clean["stage"]
    assert CLEAN == {
        name for name, job in CONFIG.items() if "stage" in job and job["stage"] == clean["stage"]
    }
    assert clean["needs"] == []
    assert clean["allow_failure"] is True
    assert "cache" not in clean


def test_the_runner_cleanup_keeps_recent_caches_and_images() -> None:
    script = "\n".join(_job("clean:runner")["script"])
    assert "find /cache -type f -mtime +7 -delete" in script
    assert "docker image prune -af --filter until=72h" in script
    assert "docker system prune" not in script  # would also drop the image build's layer cache
    assert "volume prune -a" not in script  # would also drop the named volume of live caches


def test_only_one_job_per_toolchain_uploads_dependency_cache() -> None:
    for jobs in [PYTHON_JOBS, NODE_JOBS]:
        writers = [
            name
            for name in jobs
            if _job(name).get("cache", {}).get("policy") in {"push", "pull-push"}
        ]
        assert len(writers) == 1
        for name in jobs - set(writers):
            assert _job(name).get("cache", {}).get("policy", "pull") == "pull"


def test_python_lint_uses_only_the_lockfile_pinned_ruff_image() -> None:
    with (ROOT / "uv.lock").open("rb") as stream:
        lock = tomllib.load(stream)
    version = next(p["version"] for p in lock["package"] if p["name"] == "ruff")
    lint = _job("lint:python")
    assert lint["image"]["name"] == f"ghcr.io/astral-sh/ruff:{version}-alpine"
    assert not lint.get("before_script")


def test_python_installation_is_locked_and_execution_does_not_resync() -> None:
    assert CONFIG[".python-base"]["before_script"] == ["uv sync --all-packages --locked"]
    for name in ("typecheck:python",):
        script = _job(name)["script"]
        for line in [script] if isinstance(script, str) else script:
            if line.startswith("uv run "):
                assert "--no-sync" in shlex.split(line)


def test_no_job_runs_pytest_in_ci() -> None:
    """CI runs no Python tests (the user's decisions of 2026-09-12 and 2026-11-21). The whole suite
    runs locally before a push, and the local stop gate requires the code fork's real-sandbox
    tests on Linux when a session changed the fork (it sets SOLUS_REQUIRE_SANDBOX=1)."""
    runners = {
        name
        for name in CONFIG
        if not name.startswith(".")
        and isinstance(CONFIG[name], dict)
        and "pytest" in str(_job(name).get("script", ""))
    }
    assert runners == set()
    assert "test:python" not in CONFIG and "test:sandbox" not in CONFIG
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)
    assert "infrastructure/ci/tests" in project["tool"]["pytest"]["ini_options"]["testpaths"]


def test_deployment_keeps_durable_database_settings() -> None:
    for setting in ["fsync=off", "synchronous_commit=off", "full_page_writes=off"]:
        for name in DEPLOY:
            assert setting not in str(_job(name))


def test_secret_scan_uses_complete_history_for_range_validation() -> None:
    scan = _job("security:gitleaks")
    assert str(scan["variables"]["GIT_DEPTH"]) == "0"
    assert scan["script"] == "sh infrastructure/ci/scan-secrets.sh"
