"""Tests for the deposition completion syncer task."""

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from depositions import tasks
from depositions.models import Dataset, DatasetJob, Deposition

DATASETS = "/depositions/v1/datasets/"


class FakeSyncer:
    info = {"state": "COMPLETED", "exit_code": "0:0"}
    terminal = True
    raises = False
    last_auth = None

    def __init__(self, job_id, cluster_id, auth=None):
        self.job_id = job_id
        self.cluster_id = cluster_id
        self.auth = auth
        type(self).last_auth = auth

    def get_job_info_from_sacct(self):
        if type(self).raises:
            raise RuntimeError("ssh down")
        return type(self).info

    def is_job_terminal(self, info):
        return type(self).terminal


def _job(state, **fields):
    dep = Deposition.objects.create(title="Dep", deposition_id=1)
    ds = Dataset.objects.create(deposition=dep, title="DS", dataset_id=2)
    return DatasetJob.objects.create(dataset=ds, state=state, **fields)


@pytest.fixture(autouse=True)
def patched(monkeypatch):
    import workflow.syncers

    monkeypatch.setattr(tasks.clusterio, "get_auth_service_user", lambda: {"username": "service-user"})

    FakeSyncer.info = {"state": "COMPLETED", "exit_code": "0:0"}
    FakeSyncer.terminal = True
    FakeSyncer.raises = False
    FakeSyncer.last_auth = None
    monkeypatch.setattr(workflow.syncers, "JobStatusSyncer", FakeSyncer)
    import depositions.services.launch as launch_mod

    monkeypatch.setattr(launch_mod, "cancel_deposition_job", lambda **kw: None)
    # Don't open SSH in unit tests; a failure captures this stub tail onto the row.
    monkeypatch.setattr(tasks.logs, "capture_failure_tail", lambda *a: "captured tail")
    monkeypatch.setattr(tasks.progress, "collect", lambda *a: None)
    monkeypatch.setattr(tasks.logs, "read_slurm_tail", lambda *a: "")
    reschedules = []
    monkeypatch.setattr(tasks, "_reschedule", lambda *a: reschedules.append(a))
    return reschedules


@pytest.mark.django_db
class TestRunDepositionJobSyncer:
    def test_scheduler_confirmation_records_cancelled_upload(self, patched):
        job = _job("push_running", push_slurm_job_id="123")
        FakeSyncer.info = {"state": "CANCELLED", "exit_code": "0:15"}
        result = tasks.run_deposition_job_syncer(job.id, "push", "cluster-a", "123")
        job.refresh_from_db()
        assert result["status"] == "terminal" and not result["success"]
        assert job.state == "failed" and job.error_message == "Upload cancelled."
        assert patched == []

    def test_terminal_success_completes_prep(self, patched):
        job = _job("prep_running", prep_slurm_job_id="123")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert result["status"] == "terminal" and result["success"]
        assert job.state == "prep_completed"
        assert job.prep_completed_at is not None
        assert patched == []  # terminal: no reschedule

    def test_terminal_success_captures_validation(self, patched, monkeypatch):
        import json

        marker = tasks.validation.MARKER + json.dumps(
            {"status": "passed", "attempt": "123", "dataset_id": 2, "warnings": [], "blocking_issues": []}
        )
        monkeypatch.setattr(tasks.logs, "read_slurm_tail", lambda *a: f"sync done\n{marker}\n")
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert job.state == "prep_completed"
        assert job.validation["status"] == "passed"

    def test_poll_uses_service_account_auth(self, patched):
        # sacct is queried as the service account.
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        assert FakeSyncer.last_auth == {"username": "service-user"}

    def test_terminal_failure_fails_push(self, patched):
        FakeSyncer.info = {"state": "FAILED", "exit_code": "1:0"}
        job = _job("push_running", push_slurm_job_id="99")
        tasks.run_deposition_job_syncer(job.id, "push", "cluster-a", "99")
        job.refresh_from_db()
        assert job.state == "failed"
        assert "FAILED" in job.error_message
        assert job.log_excerpt == "captured tail"

    def test_terminal_failure_captures_tail_with_poll_auth(self, patched, monkeypatch):
        captured = {}
        monkeypatch.setattr(
            tasks.logs,
            "capture_failure_tail",
            lambda cluster_id, auth, phase, job_id: captured.update(args=(cluster_id, auth, phase, job_id)) or "tail",
        )
        FakeSyncer.info = {"state": "FAILED", "exit_code": "1:0"}
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        assert captured["args"] == ("cluster-a", {"username": "service-user"}, "prep", "123")

    def test_terminal_success_does_not_capture_a_tail(self, patched, monkeypatch):
        monkeypatch.setattr(tasks.logs, "capture_failure_tail", lambda *a: pytest.fail("no tail read on success"))
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert job.state == "prep_completed"

    def test_completed_with_nonzero_exit_is_a_failure(self, patched):
        FakeSyncer.info = {"state": "COMPLETED", "exit_code": "1:0"}
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert job.state == "failed"
        assert "exit 1:0" in job.error_message

    def test_running_reschedules_without_touching_state(self, patched):
        FakeSyncer.info = {"state": "RUNNING"}
        FakeSyncer.terminal = False
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert job.state == "prep_running"
        assert len(patched) == 1

    def test_running_promotes_submitted_to_running(self, patched):
        FakeSyncer.info = {"state": "RUNNING"}
        FakeSyncer.terminal = False
        job = _job("prep_submitted", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        job.refresh_from_db()
        assert job.state == "prep_running"
        assert len(patched) == 1

    def test_not_in_sacct_yet_reschedules(self, patched):
        FakeSyncer.info = None
        job = _job("prep_running", prep_slurm_job_id="123")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        assert result["status"] == "waiting"
        assert len(patched) == 1

    def test_waits_for_id_before_querying_sacct(self, patched):
        job = _job("prep_running", prep_slurm_job_id="")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123")
        assert result["status"] == "waiting_id"
        assert len(patched) == 1

    def test_superseded_attempt_stops_without_touching_state(self, patched):
        job = _job("prep_running", prep_slurm_job_id="new")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "old")
        job.refresh_from_db()
        assert result["status"] == "superseded"
        assert job.validation is None
        assert job.state == "prep_running"
        assert patched == []

    def test_missing_job_stops(self, patched):
        result = tasks.run_deposition_job_syncer(999999, "prep", "cluster-a", "x")
        assert result["status"] == "gone"
        assert patched == []

    def test_gives_up_after_max_waiting_in_sacct(self, patched):
        FakeSyncer.info = None  # never appears in sacct
        job = _job("prep_submitted", prep_slurm_job_id="123")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123", attempts=tasks.MAX_WAIT_ATTEMPTS)
        job.refresh_from_db()
        assert result["status"] == "gave_up"
        assert job.state == "failed"
        assert "never started" in job.error_message
        assert patched == []  # no further reschedule once we give up

    def test_running_resets_the_wait_counter(self, patched):
        FakeSyncer.info = {"state": "RUNNING"}
        FakeSyncer.terminal = False
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123", attempts=5)
        assert patched[0][4] == 0  # attempts arg reset to 0 while the job is live

    def test_blank_id_at_limit_stops_without_failing(self, patched):
        # An old poller must never fail a row whose id was reset by a newer claim.
        job = _job("prep_submitted", prep_slurm_job_id="")
        result = tasks.run_deposition_job_syncer(
            job.id, "prep", "cluster-a", "old-attempt", attempts=tasks.MAX_WAIT_ATTEMPTS
        )
        job.refresh_from_db()
        assert result == {"status": "gave_up", "reason": "no_id"}
        assert job.state == "prep_submitted"  # left for the new attempt's poller, not failed
        assert patched == []

    def test_error_give_up_cancels_then_fails(self, patched, monkeypatch):
        import depositions.services.launch as launch_mod

        cancelled = {}
        monkeypatch.setattr(
            launch_mod,
            "cancel_deposition_job",
            lambda *, cluster_id, job_id, auth: cancelled.update(id=job_id, cluster=cluster_id, auth=auth),
        )
        FakeSyncer.raises = True
        job = _job("prep_running", prep_slurm_job_id="123")
        result = tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123", attempts=tasks.MAX_WAIT_ATTEMPTS)
        job.refresh_from_db()
        assert result == {"status": "gave_up", "reason": "error"}
        assert cancelled == {
            "id": "123",
            "cluster": "cluster-a",
            "auth": {"username": "service-user"},
        }  # cancelled before failing, as the service account
        assert job.state == "failed"

    def test_push_gives_up_and_fails_with_stored_id(self, patched):
        # A push give-up has a stored id, so on_push_complete (require_attempt=True) still matches it.
        FakeSyncer.info = None
        job = _job("push_running", push_slurm_job_id="99")
        result = tasks.run_deposition_job_syncer(job.id, "push", "cluster-a", "99", attempts=tasks.MAX_WAIT_ATTEMPTS)
        job.refresh_from_db()
        assert result["status"] == "gave_up"
        assert job.state == "failed"

    def test_never_started_give_up_skips_log_capture(self, patched, monkeypatch):
        calls = []
        monkeypatch.setattr(tasks.logs, "capture_failure_tail", lambda *a: calls.append(a))
        FakeSyncer.info = None  # never appears in sacct
        job = _job("prep_submitted", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123", attempts=tasks.MAX_WAIT_ATTEMPTS)
        job.refresh_from_db()
        assert job.state == "failed"
        assert calls == []  # no SSH read for a job that never started

    def test_error_give_up_leaves_row_if_cancel_fails(self, patched, monkeypatch):
        import depositions.services.launch as launch_mod

        def cancel_boom(*, cluster_id, job_id, auth):
            raise OSError("scancel failed")

        monkeypatch.setattr(launch_mod, "cancel_deposition_job", cancel_boom)
        FakeSyncer.raises = True
        job = _job("prep_running", prep_slurm_job_id="123")
        tasks.run_deposition_job_syncer(job.id, "prep", "cluster-a", "123", attempts=tasks.MAX_WAIT_ATTEMPTS)
        job.refresh_from_db()
        # Can't confirm the job stopped, so don't make it retryable into a double-run.
        assert job.state == "prep_running"


@pytest.mark.django_db
def test_give_up_cancels_with_service_account(patched, monkeypatch):
    import depositions.services.launch as launch_mod

    job = _job("prep_running", prep_slurm_job_id="123")
    cancelled = []
    monkeypatch.setattr(launch_mod, "cancel_deposition_job", lambda **kwargs: cancelled.append(kwargs))
    assert tasks._give_up(job, "prep", "cluster-a", "123", "test")
    assert cancelled == [{"cluster_id": "cluster-a", "job_id": "123", "auth": {"username": "service-user"}}]


def _raise_no_creds():
    raise RuntimeError("service credentials unavailable")


@pytest.mark.django_db
def test_give_up_snapshots_log_tail_and_reason(patched):
    job = _job("prep_running", prep_slurm_job_id="123")
    assert tasks._give_up(job, "prep", "cluster-a", "123", "boom reason")
    job.refresh_from_db()
    assert job.state == "failed"
    assert job.error_message == "boom reason"
    assert job.log_excerpt == "captured tail"


@pytest.mark.django_db
def test_give_up_without_credentials_leaves_job_for_operator(patched, monkeypatch):
    import depositions.services.launch as launch_mod

    job = _job("prep_running", prep_slurm_job_id="123")
    cancelled = []
    monkeypatch.setattr(tasks.clusterio, "get_auth_service_user", _raise_no_creds)
    monkeypatch.setattr(launch_mod, "cancel_deposition_job", lambda **kwargs: cancelled.append(kwargs))
    assert not tasks._give_up(job, "prep", "cluster-a", "123", "test")
    job.refresh_from_db()
    assert job.state == "prep_running"
    assert cancelled == []


def test_job_auth_returns_none_when_service_creds_unavailable(monkeypatch):
    # The poller/cancel path treats unresolved creds as "no auth" (then reschedules/leaves the row).
    monkeypatch.setattr(tasks.clusterio, "get_auth_service_user", _raise_no_creds)
    assert tasks._job_auth() is None


@pytest.mark.django_db
def test_failed_prep_does_not_read_validation(patched, monkeypatch):
    FakeSyncer.info = {"state": "FAILED", "exit_code": "1:0"}
    monkeypatch.setattr(tasks.logs, "read_slurm_tail", lambda *a: pytest.fail("validation read on failure"))
    job = _job("prep_running", prep_slurm_job_id="123", validation={"status": "passed"})
    tasks.run_deposition_job_syncer(job.pk, "prep", "cluster-a", "123")
    job.refresh_from_db()
    assert job.state == "failed" and job.validation is None


@pytest.mark.django_db
def test_restart_syncer_advances_a_stuck_job_without_resubmitting(patched, monkeypatch):
    # POST .../restart-syncer/ on a prep job whose cluster job already COMPLETED but whose chain died.
    job = _job("prep_running", prep_slurm_job_id="555", cluster_id="cluster-a")
    polled = []

    def run_inline(_path, *args, **kwargs):
        polled.append(args)
        return tasks.run_deposition_job_syncer(*args)

    # Run the restarted poller inline instead of enqueuing it to Django-Q.
    monkeypatch.setattr(tasks, "async_task", run_inline)

    client = APIClient()
    client.force_login(User.objects.create_user(username="alice@example.com", password="pw"))
    resp = client.post(f"{DATASETS}{job.dataset_id}/restart-syncer/")

    assert resp.status_code == 200, resp.content
    job.refresh_from_db()
    assert job.state == "prep_completed"
    # Re-polled the existing attempt; no new SLURM job was submitted.
    assert polled == [(job.id, "prep", "cluster-a", "555")]
    assert job.prep_slurm_job_id == "555"
