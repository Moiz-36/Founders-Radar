"""The test harness itself: a test Postgres left behind by a crashed run must not block the next one."""

import subprocess

import pytest

from tests.conftest import database_uri, start_pg_server


def test_a_stuck_leftover_cluster_is_stopped_wiped_and_started_again(tmp_path):
    data_dir = tmp_path / "pg"
    (data_dir / "log").parent.mkdir(parents=True)
    (data_dir / "log").write_text("old server's log")
    calls = []

    def get_server(path):
        calls.append(("start", path))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("pg_ctl", 10)
        return "server"

    def stop_leftovers(path):
        calls.append(("stop", path))

    assert start_pg_server(data_dir, get_server, stop_leftovers) == "server"
    assert calls == [("start", str(data_dir)), ("stop", data_dir), ("start", str(data_dir))]
    assert not (data_dir / "log").exists()


def test_a_healthy_cluster_is_reused(tmp_path):
    stops = []
    assert start_pg_server(tmp_path, lambda path: "server", stops.append) == "server"
    assert stops == []


def test_a_second_failure_is_raised(tmp_path):
    def get_server(path):
        raise subprocess.TimeoutExpired("pg_ctl", 10)

    with pytest.raises(subprocess.TimeoutExpired):
        start_pg_server(tmp_path, get_server, lambda path: None)


@pytest.mark.parametrize(
    "admin_uri, expected",
    [
        # Windows: pgserver listens on TCP.
        ("postgresql://postgres:@127.0.0.1:5432/postgres", "postgresql://postgres:@127.0.0.1:5432/app_test"),
        # Linux: pgserver listens on a Unix socket named in the query string, whose path has slashes.
        (
            "postgresql://postgres:@/postgres?host=/tmp/founders_radar_pytest_pg",
            "postgresql://postgres:@/app_test?host=/tmp/founders_radar_pytest_pg",
        ),
    ],
)
def test_the_test_database_uri_only_swaps_the_database_name(admin_uri, expected):
    assert database_uri(admin_uri, "app_test") == expected
