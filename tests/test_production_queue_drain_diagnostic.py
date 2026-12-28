import pytest

from scripts.production_queue_drain_diagnostic import (
    build_report,
    parse_args,
)


def sample(groups, *, new=None, at="2026-12-28T00:00:00+00:00"):
    return {
        "sampled_at_utc": at,
        "groups": groups,
        "new_enqueues_since_first_sample_by_domain": new or {
            "inbound": 0, "outreach": 0, "scheduling": 0,
            "escalation": 0, "analytics": 0,
        },
    }


def test_report_marks_active_queue_and_new_enqueues_without_claiming_provider_drain():
    active = [{"domain": "outreach", "status": "retrying", "count": 2,
               "oldest_task_age_seconds": 900,
               "oldest_running_age_seconds": None, "stale_running_count": 0}]
    reports = [sample(active), sample(active), sample(
        active, new={"inbound": 0, "outreach": 1, "scheduling": 0,
                     "escalation": 0, "analytics": 0})]
    report = build_report(reports)
    assert report["active_queue_counts_by_sample"] == [2, 2, 2]
    assert report["new_enqueues_since_first_sample"] == 1
    assert report["queue_only_quiescence_observed"] is False
    assert report["provider_call_drain_verified"] is False
    assert report["upstream_producers_paused_verified"] is False
    assert "payload" not in str(report).lower()
    assert "tenant_id" not in str(report).lower()


def test_report_only_calls_queue_empty_when_all_active_status_counts_are_zero():
    empty = sample([])
    report = build_report([empty, empty, empty])
    assert report["queue_empty_in_all_samples"] is True
    assert report["no_new_enqueues_observed"] is True
    assert report["queue_only_quiescence_observed"] is True
    assert report["provider_call_drain_verified"] is False


def test_report_counts_stale_running_rows_from_latest_sample():
    running = [{"domain": "inbound", "status": "running", "count": 3,
                "oldest_task_age_seconds": 1200,
                "oldest_running_age_seconds": 700, "stale_running_count": 2}]
    report = build_report([sample(running), sample(running), sample(running)])
    assert report["latest_stale_running_count"] == 2


def test_report_requires_at_least_three_samples():
    with pytest.raises(ValueError):
        build_report([sample([]), sample([])])


@pytest.mark.parametrize("args", [
    ["--samples", "2"],
    ["--samples", "7"],
    ["--interval-seconds", "4"],
    ["--interval-seconds", "31"],
    ["--stale-running-seconds", "59"],
    ["--stale-running-seconds", "3601"],
])
def test_cli_rejects_out_of_range_sampling_parameters(args):
    with pytest.raises(SystemExit):
        parse_args(args)


def test_cli_accepts_bounded_sampling_parameters():
    args = parse_args([
        "--samples", "4", "--interval-seconds", "15",
        "--stale-running-seconds", "300",
    ])
    assert args.samples == 4
    assert args.interval_seconds == 15
    assert args.stale_running_seconds == 300

def test_report_detects_queue_status_count_changes_between_samples():
    pending = [{"domain": "outreach", "status": "pending", "count": 2,
                "oldest_task_age_seconds": 60,
                "oldest_running_age_seconds": None, "stale_running_count": 0}]
    running = [{"domain": "outreach", "status": "running", "count": 1,
                "oldest_task_age_seconds": 90,
                "oldest_running_age_seconds": 30, "stale_running_count": 0}]
    report = build_report([sample(pending), sample(running), sample(running)])
    assert report["queue_counts_changed_between_samples"] is True
    assert report["queue_group_counts_by_sample"][0] != report["queue_group_counts_by_sample"][1]


def test_diagnostic_source_uses_read_only_transactions_and_aggregate_columns_only():
    from pathlib import Path
    source = Path("scripts/production_queue_drain_diagnostic.py").read_text()
    assert "SET TRANSACTION READ ONLY" in source
    assert "COUNT(*)" in source
    assert "MIN(created_at)" in source
    assert "MIN(started_at)" in source
    assert "payload" not in source.lower()
    assert "tenant_id" not in source.lower()
    assert "DELETE FROM" not in source.upper()
    assert "UPDATE queue_task_records" not in source.upper()
    assert "INSERT INTO" not in source.upper()
