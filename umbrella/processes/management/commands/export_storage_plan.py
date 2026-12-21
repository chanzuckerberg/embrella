"""
Export the storage tree as a flat CSV: one row per run leaf, with its effective decision.

Resolution is the storage explorer's (longest prefix wins), so a session marked
delete lists every run, minus runs overridden by their own decision:

    aretomo3/24apr03a          delete    <- session decision
    aretomo3/24apr03a/run001   delete    (inherited)   -> listed
    aretomo3/24apr03a/run002   preserve  (own)         -> not listed

A leaf with an empty run_name is the session directory itself, standing only for
files directly in it. Its scope is files_only: deleting it recursively would
take the session's runs with it.

Such a delete leaf is dropped when any run under it is not delete, so a list
filtered to delete never holds a folder that contains preserved runs:

    aretomo3/25nov13a          delete    files_only   -> dropped
    aretomo3/25nov13a/run001   delete                 -> listed
    aretomo3/25nov13a/run005   preserve               -> kept, not deleted

--cross-owner keeps only leaves whose decision is inherited from someone else's
session-level call, for their owners to review:

    aretomo3/24aug16a          delete    by reza.paraan
    aretomo3/24aug16a/run003   owner rahel.woldeyes      -> listed
    aretomo3/24aug16a/run004   owner reza.paraan         -> not listed

Read-only: writes a CSV, never touches the cluster.
"""

import csv
import sys
from enum import Enum

from accounts.cluster_usernames import format_cluster_username_for_display
from django.core.management.base import BaseCommand, CommandError

from processes.models import StorageDecision, StorageRunSummary, current_survey
from processes.services.decisions import UNSET, decisions_for, effective_status

BYTES_PER_GIB = 1024**3
ALL_STATUSES = "all"
DELETE = "delete"

HEADER = [
    "path",
    "scope",
    "software",
    "session",
    "run",
    "size_gib",
    "file_count",
    "project",
    "status",
    "decision_source",
    "decided_at_prefix",
    "decided_by",
    "decided_at",
    "newest_file_mtime",
    "survey_id",
    "owner",
]


class Scope(Enum):
    """How much of `path` a leaf covers."""

    RECURSIVE = "recursive"
    FILES_ONLY = "files_only"


class Source(Enum):
    """Whether a leaf's decision is its own or inherited from an ancestor."""

    OWN = "own"
    INHERITED = "inherited"
    NONE = "none"


class Leaves(Enum):
    """Which leaves to export, after the status filter."""

    ALL = "all"
    CROSS_OWNER = "cross_owner"


class Command(BaseCommand):
    help = "Export run-level storage decisions for a cluster's latest survey as CSV."

    def add_arguments(self, parser):
        parser.add_argument("--cluster", required=True, help="e.g. bruno")
        parser.add_argument(
            "--status",
            default=DELETE,
            choices=[DELETE, "preserve", "review", UNSET, ALL_STATUSES],
            help="Effective status to export (default: delete)",
        )
        parser.add_argument("--output", help="CSV path (default: stdout)")
        parser.add_argument(
            "--cross-owner",
            action="store_true",
            help="Only leaves inheriting a decision someone else made on a folder above them",
        )

    def handle(self, *args, **options):
        cluster = options["cluster"]
        survey = current_survey(cluster)
        if survey is None:
            raise CommandError(f"{cluster}: no completed survey")

        leaves = Leaves.CROSS_OWNER if options["cross_owner"] else Leaves.ALL
        rows = self._rows(cluster, survey, options["status"], leaves)

        # Write to file or stdout; summary goes to stderr so it never lands in the CSV.
        if options["output"]:
            with open(options["output"], "w", newline="") as handle:
                self._write(handle, rows)
        else:
            self._write(sys.stdout, rows)

        total_gib = sum(row["size_gib"] for row in rows)
        self.stderr.write(f"Survey {survey.pk} ({cluster}): {len(rows)} leaves, {total_gib:,.2f} GiB")

    def _rows(self, cluster, survey, wanted, which):
        """Every leaf of the survey, resolved and filtered to `wanted` status and `which` leaves."""
        decisions = decisions_for(cluster)
        meta = {d.path_prefix: d for d in StorageDecision.objects.filter(cluster=cluster).select_related("decided_by")}

        leaves = (
            StorageRunSummary.objects.filter(survey=survey)
            .select_related("msi_session__project")
            .order_by("path_prefix")
        )

        resolved = [(leaf, *effective_status(leaf.path_prefix, decisions)) for leaf in leaves]
        mixed = self._mixed_folders(resolved)

        rows = []
        deciders = {}
        for leaf, status, prefix in resolved:
            if wanted != ALL_STATUSES and status != wanted:
                continue

            # Go by runs: a deleted session root would read as the whole folder
            if not leaf.run_name and status == DELETE and leaf.path_prefix in mixed:
                continue

            decision = meta.get(prefix)
            if which == Leaves.CROSS_OWNER and not self._cross_owner(leaf, decision, cluster, deciders):
                continue

            rows.append(self._row(leaf, status, meta.get(prefix), survey))

        return rows

    def _mixed_folders(self, resolved):
        """Session folders holding at least one run that is not delete, e.g. aretomo3/25nov13a."""
        mixed = set()
        for leaf, status, _ in resolved:
            if not leaf.run_name or status == DELETE:
                continue

            mixed.add(leaf.path_prefix[: -len(leaf.run_name) - 1])

        return mixed

    def _cross_owner(self, leaf, decision, cluster, deciders):
        """
        True when `leaf` inherits `decision` and is owned by someone other than its decider.

        Owners are cluster accounts, deciders Embrella users: compare on the
        decider's cluster username, else the local part of their login
        (josh.hutchings@czii.org -> josh.hutchings).
        """
        if not decision or decision.path_prefix == leaf.path_prefix or not decision.decided_by:
            return False

        if not leaf.owner_username:
            return False

        user = decision.decided_by
        if user.pk not in deciders:
            name = format_cluster_username_for_display(user, cluster)
            deciders[user.pk] = name or user.username.split("@")[0]

        return leaf.owner_username != deciders[user.pk]

    def _row(self, leaf, status, decision, survey):
        """One CSV row for a leaf and the decision that governs it."""
        scope = Scope.RECURSIVE if leaf.run_name else Scope.FILES_ONLY
        project = leaf.msi_session.project if leaf.msi_session else None

        source = Source.NONE
        if decision:
            source = Source.OWN if decision.path_prefix == leaf.path_prefix else Source.INHERITED

        return {
            "path": leaf.path_prefix,
            "scope": scope.value,
            "software": leaf.software,
            "session": leaf.session_name,
            "run": leaf.run_name,
            "size_gib": round(leaf.total_size_bytes / BYTES_PER_GIB, 2),
            "file_count": leaf.file_count,
            "project": project.name if project else "",
            "status": status,
            "decision_source": source.value,
            "decided_at_prefix": decision.path_prefix if decision else "",
            "decided_by": decision.decided_by.username if decision and decision.decided_by else "",
            "decided_at": decision.decided_at.isoformat() if decision else "",
            "newest_file_mtime": leaf.newest_file_mtime.isoformat() if leaf.newest_file_mtime else "",
            "survey_id": survey.pk,
            "owner": leaf.owner_username,
        }

    def _write(self, handle, rows):
        writer = csv.DictWriter(handle, fieldnames=HEADER)
        writer.writeheader()
        writer.writerows(rows)
