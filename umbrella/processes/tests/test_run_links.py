"""
Tests for run-to-run links
"""

import pytest
from tem.models import MsiSession

from processes.models import LinkRole, Pipe, PipeInPlan, ProcPlan, ProcRun, ProcSoftware
from processes.services.run_links import LinkDirection, RunLinkView, link_runs, links_for


@pytest.fixture
def session(db, session_plan):
    return MsiSession.objects.create(name="26nov03a", session_plan=session_plan)


@pytest.fixture
def make_run(session):
    def _make(software_name, name, *, dirname=""):
        software, _ = ProcSoftware.objects.get_or_create(
            name=software_name, defaults={"version": "test", "storage_dirname": dirname}
        )
        plan, created = ProcPlan.objects.get_or_create(name=f"plan-{software_name}")
        if created:
            pipe = Pipe.objects.create(name=f"{software_name}_j1", software=software)
            PipeInPlan.objects.create(name="step", plan=plan, step=1, pipe=pipe)
        return ProcRun.objects.create(name=name, proc_plan=plan, msi_session=session)

    return _make


@pytest.mark.django_db
class TestLinksFor:
    def test_directions_from_both_ends(self, make_run):
        cdpp = make_run("cdpp", "run007")
        aretomo = make_run("aretomo3", "run001")
        isonet = make_run("isonet2", "run004")
        link_runs(cdpp, LinkRole.INPUT, [aretomo])
        link_runs(cdpp, LinkRole.OUTPUT, [isonet])

        links = links_for([cdpp.pk, aretomo.pk, isonet.pk])

        assert links[cdpp.pk] == [
            RunLinkView(LinkDirection.USES, "aretomo3", "run001"),
            RunLinkView(LinkDirection.PRODUCES, "isonet2", "run004"),
        ]
        assert links[aretomo.pk] == [RunLinkView(LinkDirection.USED_BY, "cdpp", "run007")]
        assert links[isonet.pk] == [RunLinkView(LinkDirection.PRODUCED_BY, "cdpp", "run007")]

    def test_reused_tree_lists_every_producer(self, make_run):
        tree = make_run("miss_alignment", "run002")
        for name in ("run003", "run007"):
            link_runs(make_run("cdpp", name), LinkRole.OUTPUT, [tree])

        assert links_for([tree.pk])[tree.pk] == [
            RunLinkView(LinkDirection.PRODUCED_BY, "cdpp", "run003"),
            RunLinkView(LinkDirection.PRODUCED_BY, "cdpp", "run007"),
        ]

    def test_software_is_the_storage_dirname(self, make_run):
        importer = make_run("copick-import", "run001", dirname="copick")
        cdpp = make_run("cdpp", "run001")
        link_runs(cdpp, LinkRole.OUTPUT, [importer])

        assert links_for([cdpp.pk])[cdpp.pk][0].software == "copick"

    def test_link_runs_is_idempotent(self, make_run):
        cdpp = make_run("cdpp", "run001")
        aretomo = make_run("aretomo3", "run001")

        link_runs(cdpp, LinkRole.INPUT, [aretomo])
        link_runs(cdpp, LinkRole.INPUT, [aretomo])

        assert cdpp.links.count() == 1

    def test_no_ids_means_no_query(self, django_assert_num_queries):
        with django_assert_num_queries(0):
            assert links_for([None]) == {}
