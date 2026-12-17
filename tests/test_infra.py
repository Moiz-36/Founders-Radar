"""Deployment files: checks that would otherwise only show up as a production outage."""

import re

import pytest

from backend.detection.change_detector import EMBEDDING_MODEL
from tests.conftest import REPO_ROOT


@pytest.mark.parametrize("dockerfile", ["infra/cloud_function/Dockerfile", "infra/api/Dockerfile"])
def test_embedding_model_is_baked_into_the_image(dockerfile):
    # find.md #19: without this, every cold start downloads the model from HuggingFace, and a
    # HuggingFace outage breaks every run and every chat.
    text = (REPO_ROOT / dockerfile).read_text(encoding="utf-8")
    download = re.search(rf"RUN .*SentenceTransformer\(['\"]{EMBEDDING_MODEL}['\"]\)", text)
    offline = re.search(r"ENV .*HF_HUB_OFFLINE=1", text)
    assert download, "the model must be downloaded during the build"
    assert offline and offline.start() > download.start(), "go offline only after the download"


def _seconds(value: str) -> int:
    return int(value.rstrip("s"))


def test_scheduled_pass_finishes_before_the_scheduler_gives_up_on_it():
    # find.md #21: with retries on, a pass still running past Cloud Scheduler's attempt deadline
    # counts as failed and a second pass starts alongside it. The pass stops starting new
    # companies after its budget; one company can take a few more minutes after that.
    import yaml

    from backend import main

    config = yaml.safe_load((REPO_ROOT / "infra/scheduler_config.yaml").read_text(encoding="utf-8"))
    deadline = _seconds(config["attempt_deadline"])
    assert deadline <= 1800  # Cloud Scheduler's maximum for HTTP targets
    assert config["retry_config"]["max_retry_attempts"] == 2
    one_company = 5 * 60
    assert main.SCHEDULED_TIME_BUDGET_SECONDS + one_company <= deadline


# --- CI: .github/workflows/ci.yml runs every suite on each push and pull request -----------

CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _ci():
    import yaml

    assert CI_WORKFLOW.exists(), "no CI workflow: nothing runs the tests when code is pushed"
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))


def _run_lines(job: dict) -> list[str]:
    return [line.strip() for step in job["steps"] for line in step.get("run", "").splitlines()]


def _index(lines: list[str], fragment: str) -> int:
    matches = [i for i, line in enumerate(lines) if fragment in line]
    assert matches, f"no step runs {fragment!r}"
    return matches[0]


def test_ci_runs_on_every_push_and_pull_request():
    ci = _ci()
    triggers = ci.get("on", ci.get(True))  # PyYAML reads the bare key `on` as True
    assert "push" in triggers and "pull_request" in triggers


def test_ci_downloads_the_embedding_model_before_the_offline_test_run():
    # conftest.py sets HF_HUB_OFFLINE=1 and blocks the network, so a fresh CI machine must
    # fetch the model first or every embedding test fails.
    lines = _run_lines(_ci()["jobs"]["backend"])
    download = _index(lines, f"SentenceTransformer('{EMBEDDING_MODEL}')")
    assert _index(lines, "python -m pytest") > download


def test_ci_checks_the_frontend_with_unit_tests_types_and_a_production_build():
    lines = _run_lines(_ci()["jobs"]["frontend"])
    for command in ("npm ci", "npm test", "npx tsc --noEmit", "npm run build"):
        _index(lines, command)


def test_ci_starts_local_supabase_and_the_repo_venv_before_the_e2e_run():
    # playwright.config.ts runs the backend from <repo>/.venv and needs local Supabase up.
    lines = _run_lines(_ci()["jobs"]["e2e"])
    e2e = _index(lines, "npm run e2e")
    assert _index(lines, "python -m venv .venv") < e2e
    assert _index(lines, "supabase start") < e2e


def test_ci_pins_the_supabase_cli_version():
    # "latest" makes setup-cli look the release up on GitHub's API, which is rate-limited on
    # shared runners and failed the first CI run.
    steps = _ci()["jobs"]["e2e"]["steps"]
    setup = [s for s in steps if s.get("uses", "").startswith("supabase/setup-cli")]
    assert setup and setup[0]["with"]["version"] not in ("latest", None)
