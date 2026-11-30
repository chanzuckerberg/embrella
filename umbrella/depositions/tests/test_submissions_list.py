"""Submissions list endpoint."""

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APIClient

from depositions.models import Dataset, DatasetJob, Deposition, DepositionSession

URL = "/depositions/v1/submissions/"
COUNTS_URL = "/depositions/v1/submissions/counts/"

# Status comes from the job's state; no job means draft.
_STATE_FOR_STATUS = {"syncing": "prep_running", "pushed": "completed", "failed": "failed"}


@pytest.fixture
def client(db):
    c = APIClient()
    c.force_login(User.objects.create_user(username="u", password="pw"))
    return c


def _dep(title, *statuses, deposition_id=None):
    dep = Deposition.objects.create(title=title, deposition_id=deposition_id)
    for i, st in enumerate(statuses):
        ds = Dataset.objects.create(deposition=dep, title=f"{title}-ds{i}")
        state = _STATE_FOR_STATUS.get(st)
        if state:
            DatasetJob.objects.create(dataset=ds, state=state)
    return dep


def _q(**entries):
    return {"q": json.dumps([{"category": k, "value": v} for k, v in entries.items()])}


@pytest.mark.django_db
def test_returns_entitytable_shape_with_nested_datasets(client):
    _dep("Dep A", "draft", "pushed")
    body = client.get(URL).json()
    assert set(body) == {"result", "pagination", "sortBy"}
    assert body["pagination"]["totalResults"] == 1  # one deposition row
    assert len(body["result"][0]["datasets"]) == 2


@pytest.mark.django_db
def test_hides_depositions_with_no_datasets(client):
    _dep("Has one", "draft")
    Deposition.objects.create(title="Empty")
    body = client.get(URL).json()
    titles = [r["title"] for r in body["result"]]
    assert titles == ["Has one"]


@pytest.mark.django_db
def test_status_tab_filters_depositions_and_nested_datasets(client):
    _dep("Mixed", "draft", "pushed")
    _dep("Only draft", "draft")
    body = client.get(URL, _q(status=["pushed"])).json()
    titles = [r["title"] for r in body["result"]]
    assert titles == ["Mixed"]  # "Only draft" dropped
    assert [d["status"] for d in body["result"][0]["datasets"]] == ["pushed"]


@pytest.mark.django_db
def test_pagination_limits_to_page_size(client):
    for i in range(14):
        _dep(f"Dep {i:02d}", "draft")
    body = client.get(URL).json()
    assert body["pagination"]["totalResults"] == 14
    assert body["pagination"]["totalPages"] == 2
    assert len(body["result"]) == 10  # default page size


@pytest.mark.django_db
def test_scope_mine_filters_to_the_requesting_user(client):
    other = User.objects.create_user(username="other")
    Deposition.objects.create(title="Theirs", submitter_user=other).datasets.create(title="x")
    body = client.get(URL, _q(scope=["mine"])).json()
    assert body["result"] == []


@pytest.mark.django_db
def test_counts_endpoint_reports_global_status_totals(client):
    _dep("A", "draft", "pushed")
    _dep("B", "draft")
    body = client.get(COUNTS_URL).json()
    assert body["all"] == 3
    assert body["by_status"]["draft"] == 2
    assert body["by_status"]["pushed"] == 1
    assert body["deposition_count"] == 2


@pytest.mark.django_db
def test_search_on_deposition_title_shows_all_its_datasets(client):
    dep = Deposition.objects.create(title="Alpha study")
    Dataset.objects.create(deposition=dep, title="one")  # titles don't contain "alpha"
    Dataset.objects.create(deposition=dep, title="two")
    Deposition.objects.create(title="Beta").datasets.create(title="three")
    body = client.get(URL, _q(search=["alpha"])).json()
    assert [r["title"] for r in body["result"]] == ["Alpha study"]
    assert len(body["result"][0]["datasets"]) == 2  # deposition matched -> all datasets


@pytest.mark.django_db
def test_search_on_dataset_shows_only_matching_datasets(client):
    dep = Deposition.objects.create(title="Gamma")
    Dataset.objects.create(deposition=dep, title="needle-one")
    Dataset.objects.create(deposition=dep, title="other-two")
    body = client.get(URL, _q(search=["needle"])).json()
    assert [r["title"] for r in body["result"]] == ["Gamma"]
    assert [d["title"] for d in body["result"][0]["datasets"]] == ["needle-one"]


@pytest.mark.django_db
def test_search_matches_cdp_and_ds_ids(client):
    dep = Deposition.objects.create(title="X", deposition_id=10008)
    Dataset.objects.create(deposition=dep, title="a", dataset_id=20016)
    assert [r["deposition_id"] for r in client.get(URL, _q(search=["cdp-10008"])).json()["result"]] == [10008]
    assert [r["deposition_id"] for r in client.get(URL, _q(search=["ds-20016"])).json()["result"]] == [10008]


@pytest.mark.django_db
def test_sort_orders_groups_and_nested_datasets_by_direction(client):
    a = _dep("A", "draft")  # one dataset, oldest
    b = Deposition.objects.create(title="B")
    older = Dataset.objects.create(deposition=b, title="older")
    newer = Dataset.objects.create(deposition=b, title="newer")
    Dataset.objects.filter(deposition=a).update(updated_at=timezone.now() - timedelta(days=2))
    Dataset.objects.filter(pk=older.pk).update(updated_at=timezone.now() - timedelta(days=1))
    Dataset.objects.filter(pk=newer.pk).update(updated_at=timezone.now())

    recent = client.get(URL, _q(sort=["updated"], asc=[False])).json()["result"]
    assert [r["title"] for r in recent] == ["B", "A"]  # group order
    assert [d["title"] for d in recent[0]["datasets"]] == ["newer", "older"]  # within-group follows direction

    oldest = client.get(URL, _q(sort=["updated"], asc=[True])).json()["result"]
    assert [r["title"] for r in oldest] == ["A", "B"]
    assert [d["title"] for d in oldest[1]["datasets"]] == ["older", "newer"]


@pytest.mark.django_db
def test_syncing_status_tab_filters_in_progress_datasets(client):
    _dep("S", "syncing", "draft")
    body = client.get(URL, _q(status=["syncing"])).json()
    assert [r["title"] for r in body["result"]] == ["S"]
    assert [d["status"] for d in body["result"][0]["datasets"]] == ["syncing"]


@pytest.mark.django_db
def test_list_query_count_is_bounded(client, test_msi_session, django_assert_max_num_queries):
    # Give datasets sessions so the per-session queries run; that's where an N+1 would hide.
    for i in range(5):
        dep = _dep(f"D{i}", "draft", "pushed", "failed")
        for ds in dep.datasets.all():
            DepositionSession.objects.create(dataset=ds, msi_session=test_msi_session, aretomo_run_name="run001")
    with django_assert_max_num_queries(15):  # constant, not growing per dataset/session (catches N+1)
        client.get(URL)
