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
