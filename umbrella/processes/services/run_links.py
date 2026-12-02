"""
Run-to-run links: which run read or produced which.

    cdpp run007 ──input──►  aretomo3 run001
                ──output──► isonet2 run004

Seen from either end, so a row can say "uses aretomo3/run001" or "produced by cdpp/run007".
"""

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from typing import Dict, Iterable, List

from django.db.models import Q

from processes.models import LinkRole, ProcRun, ProcRunLink


class LinkDirection(StrEnum):
    """A link as seen from one of its runs."""

    USES = "uses"
    PRODUCES = "produces"
    USED_BY = "used_by"
    PRODUCED_BY = "produced_by"


# (role, is the viewed run the link's `run`?) -> direction
_DIRECTIONS = {
    (LinkRole.INPUT, True): LinkDirection.USES,
    (LinkRole.OUTPUT, True): LinkDirection.PRODUCES,
    (LinkRole.INPUT, False): LinkDirection.USED_BY,
    (LinkRole.OUTPUT, False): LinkDirection.PRODUCED_BY,
}


@dataclass(frozen=True)
class RunLinkView:
    direction: LinkDirection
    software: str
    run_name: str


def link_runs(run: ProcRun, role: LinkRole, linked_runs: Iterable[ProcRun]) -> None:
    """Record that `run` read (INPUT) or produced (OUTPUT) each of `linked_runs`. Idempotent."""
    for linked in linked_runs:
        ProcRunLink.objects.get_or_create(run=run, linked_run=linked, role=role)


def _run_folders(run_ids) -> Dict[int, str]:
    """
    run id -> the software folder it writes into, e.g. 12 -> "aretomo3".

    First step of its plan wins; dirname is storage_dirname or name, as in storage_tree.
    """
    software = "proc_plan__pipeinplan__pipe__software__"
    rows = (
        ProcRun.objects.filter(pk__in=run_ids)
        .order_by("pk", "proc_plan__pipeinplan__step")
        .values_list("pk", f"{software}storage_dirname", f"{software}name")
    )

    folders = {}
    for pk, dirname, name in rows:
        folders.setdefault(pk, dirname or name or "")
    return folders


def links_for(run_ids: Iterable[int]) -> Dict[int, List[RunLinkView]]:
    """Links of each run, from both ends, in one query plus one for folders."""
    ids = {pk for pk in run_ids if pk is not None}
    if not ids:
        return {}

    links = list(
        ProcRunLink.objects.filter(Q(run_id__in=ids) | Q(linked_run_id__in=ids))
        .select_related("run", "linked_run")
        .order_by("role", "id")
    )
    other_ids = {link.run_id for link in links} | {link.linked_run_id for link in links}
    folders = _run_folders(other_ids)

    views = defaultdict(list)
    for link in links:
        # A link appears under both of its runs when both are on the page.
        for viewed, other, is_source in ((link.run, link.linked_run, True), (link.linked_run, link.run, False)):
            if viewed.pk not in ids:
                continue

            direction = _DIRECTIONS[(link.role, is_source)]
            views[viewed.pk].append(RunLinkView(direction, folders.get(other.pk, ""), other.name))
    return dict(views)
