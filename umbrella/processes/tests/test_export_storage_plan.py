"""
Tests for the export_storage_plan management command.
"""

import csv
import io

import pytest
from django.core.management import call_command

from processes.models import DirectorySummary, FilesystemSurvey, ProcSoftware, StorageDecision
from processes.services.storage_tree import build_storage_tree

BASE = "/hpc/projects/group.czii/krios1.processing"
SESSION = f"{BASE}/aretomo3/24aug16a"


@pytest.fixture
def shared_session(db, django_user_model):
    """
    reza marks a session delete; it holds reza's run001 and rahel's run002.
    """
    ProcSoftware.objects.all().delete()
    ProcSoftware.objects.create(name="aretomo3", version="test", storage_dirname="aretomo3")

    survey = FilesystemSurvey.objects.create(
        cluster="czii", base_path=f"{BASE}/", status="completed", completed_at="2026-08-01T00:00:00Z"
    )
    for run, owner in [("run001", "reza.paraan"), ("run002", "rahel.woldeyes")]:
        DirectorySummary.objects.create(
            survey=survey,
            cluster="czii",
            path=f"{SESSION}/{run}",
            depth=3,
            total_size_bytes=1000,
            file_count=10,
            owner_username=owner,
        )
    build_storage_tree(survey)

    # Login carries a domain, the cluster owner does not
    reza = django_user_model.objects.create_user(username="reza.paraan@czii.org")
    StorageDecision.objects.create(cluster="czii", path_prefix=SESSION, status="delete", decided_by=reza)
    return survey


@pytest.fixture
def export(tmp_path):
    """Run the command into a file: it writes the CSV to sys.stdout, which call_command does not capture."""

    def _export(*flags):
        output = tmp_path / "plan.csv"
        call_command("export_storage_plan", "--cluster", "czii", "--output", str(output), *flags, stderr=io.StringIO())
        with open(output, newline="") as handle:
            return list(csv.DictReader(handle))

    return _export


@pytest.mark.django_db
class TestExportStoragePlan:
    def test_session_decision_lists_every_run(self, shared_session, export):
        rows = export()

        assert [row["run"] for row in rows] == ["run001", "run002"]
        assert {row["decision_source"] for row in rows} == {"inherited"}

    def test_cross_owner_lists_only_others_runs(self, shared_session, export):
        rows = export("--cross-owner")

        assert [(row["run"], row["owner"]) for row in rows] == [("run002", "rahel.woldeyes")]

    def test_cross_owner_skips_runs_with_their_own_decision(self, shared_session, export):
        StorageDecision.objects.create(cluster="czii", path_prefix=f"{SESSION}/run002", status="delete")

        assert export("--cross-owner") == []

    def test_deleted_session_root_dropped_when_a_run_is_preserved(self, shared_session, export):
        """A files_only root over a preserved run would read as the whole folder once filtered."""
        add_root(shared_session)
        StorageDecision.objects.create(cluster="czii", path_prefix=f"{SESSION}/run002", status="preserve")

        assert [row["run"] for row in export()] == ["run001"]

    def test_deleted_session_root_kept_when_every_run_is_deleted(self, shared_session, export):
        add_root(shared_session)

        assert [(row["run"], row["scope"]) for row in export()] == [
            ("", "files_only"),
            ("run001", "recursive"),
            ("run002", "recursive"),
        ]


def add_root(survey):
    """Files sitting directly in the session folder, rebuilt into a session-root leaf."""
    DirectorySummary.objects.create(
        survey=survey,
        cluster="czii",
        path=SESSION,
        depth=2,
        total_size_bytes=500,
        file_count=5,
        owner_username="reza.paraan",
    )
    build_storage_tree(survey)
