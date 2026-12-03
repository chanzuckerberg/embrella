"""API tests for the deposition CRUD endpoints."""

import itertools
import json
import os
import re
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from people.models import Person
from rest_framework.test import APIClient

from depositions.models import Dataset, Deposition
from depositions.services.exceptions import SubmissionValidationError
from depositions.services.launch import LaunchError
from depositions.validators import (
    ANNOTATION_OBJECT_VALIDATOR,
    ASSAY_ONTOLOGY_VALIDATOR,
    SAMPLE_ONTOLOGY_VALIDATORS,
)

DEPOSITIONS = "/depositions/v1/depositions/"
DATASETS = "/depositions/v1/datasets/"
SESSIONS = "/depositions/v1/sessions/"


@pytest.fixture(autouse=True)
def stub_reservation():
    """Deterministic, offline id reservation (no lambda / env dependence)."""
    svc = mock.Mock()
    svc.reserve_new_deposition.side_effect = itertools.count(10001)
    svc.reserve_new_dataset.side_effect = itertools.count(20001)
    with mock.patch("depositions.views.get_reservation_service", return_value=svc):
        yield


@pytest.fixture
def user(db):
    return User.objects.create_user(username="alice@example.com", password="pw")


@pytest.fixture
def auth_client(user):
    client = APIClient()
    client.force_login(user)
    return client


def _make_deposition(client, title="Test deposition"):
    r = client.post(DEPOSITIONS, {"title": title}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


def _make_dataset(client, deposition_id, title="Test dataset"):
    r = client.post(DATASETS, {"deposition": deposition_id, "title": title}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


class TestReservationFactory:
    """#1445: never hand out in-memory ids outside local dev."""

    def test_unconfigured_outside_dev_raises(self):
        from depositions.services.reservations import get_reservation_service

        with (
            mock.patch.dict(os.environ, {"RESERVATION_LAMBDA_URL": ""}),
            override_settings(DEBUG=False),
            pytest.raises(ImproperlyConfigured),
        ):
            get_reservation_service()

    def test_unconfigured_in_dev_returns_stub(self):
        from depositions.services.reservations import StubReservationService, get_reservation_service

        with mock.patch.dict(os.environ, {"RESERVATION_LAMBDA_URL": ""}), override_settings(DEBUG=True):
            assert isinstance(get_reservation_service(), StubReservationService)


@pytest.mark.django_db
class TestAuth:
    def test_list_requires_authentication(self):
        assert APIClient().get(DEPOSITIONS, HTTP_ACCEPT="application/json").status_code == 401


@pytest.mark.django_db
class TestDepositionCrud:
    def test_create_reserves_id_and_sets_submitter(self, auth_client, user):
        body = _make_deposition(auth_client)
        assert body["deposition_id"] is not None  # reserved on create
        assert body["submitter_username"] == user.username

    def test_create_does_not_swallow_a_misconfigured_reservation(self, auth_client):
        # #1445: a config error must surface, not become an id-less draft.
        with (
            mock.patch("depositions.views.get_reservation_service", side_effect=ImproperlyConfigured("no url")),
            pytest.raises(ImproperlyConfigured),
        ):
            auth_client.post(DEPOSITIONS, {"title": "x"}, format="json")

    def test_create_allows_blank_title_draft(self, auth_client):
        # The reservation modal creates blank drafts; title is enforced later, at prep.
        dep = _make_deposition(auth_client, title="")
        ds = _make_dataset(auth_client, dep["id"], title="")
        assert dep["title"] == "" and ds["title"] == ""

    def test_list_returns_envelope(self, auth_client):
        _make_deposition(auth_client)
        r = auth_client.get(DEPOSITIONS)
        assert r.status_code == 200
        data = r.json()
        assert {"submissions", "total_count"}.issubset(data)
        assert data["total_count"] == 1

    def test_patch_updates_fields(self, auth_client):
        dep = _make_deposition(auth_client)
        r = auth_client.patch(f"{DEPOSITIONS}{dep['id']}/", {"description": "updated"}, format="json")
        assert r.status_code == 200
        assert r.json()["description"] == "updated"

    def test_put_not_allowed(self, auth_client):
        dep = _make_deposition(auth_client)
        r = auth_client.put(f"{DEPOSITIONS}{dep['id']}/", {"title": "x"}, format="json")
        assert r.status_code == 405

    def test_delete(self, auth_client):
        dep = _make_deposition(auth_client)
        assert auth_client.delete(f"{DEPOSITIONS}{dep['id']}/").status_code == 204


@pytest.mark.django_db
class TestStartSubmission:
    def test_start_creates_deposition_and_dataset(self, auth_client, user):
        r = auth_client.post(f"{DEPOSITIONS}start/", {}, format="json")
        assert r.status_code == 201, r.content
        body = r.json()
        assert body["dataset_id"] is not None
        assert body["deposition_id"] is not None
        deposition = Deposition.objects.get(datasets__id=body["id"])
        assert deposition.submitter_user == user
        assert deposition.datasets.count() == 1

    def test_start_rolls_back_and_wastes_no_id_if_the_dataset_fails(self, auth_client):
        # Rows are created before reserving, so a rolled-back create never consumes an id (#1447).
        svc = mock.Mock()
        with (
            mock.patch("depositions.views.get_reservation_service", return_value=svc),
            mock.patch("depositions.views.Dataset.objects.create", side_effect=RuntimeError("boom")),
            pytest.raises(RuntimeError),
        ):
            auth_client.post(f"{DEPOSITIONS}start/", {}, format="json")
        assert Deposition.objects.count() == 0
        svc.reserve_new_deposition.assert_not_called()
        svc.reserve_new_dataset.assert_not_called()


@pytest.mark.django_db
class TestReserveIds:
    def test_reserve_ids_backfills_missing_ids(self, auth_client):
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        Deposition.objects.filter(pk=dep["id"]).update(deposition_id=None)
        Dataset.objects.filter(pk=ds["id"]).update(dataset_id=None)

        r = auth_client.post(f"{DATASETS}{ds['id']}/reserve-ids/", {}, format="json")
        assert r.status_code == 200, r.content
        body = r.json()
        assert body["dataset_id"] is not None
        assert body["deposition_id"] is not None

    def test_reserve_ids_keeps_already_reserved_ids_without_reserving_again(self, auth_client):
        # Recheck-after-lock: an id that's already set is never re-reserved (#1444).
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        svc = mock.Mock()
        with mock.patch("depositions.views.get_reservation_service", return_value=svc):
            r = auth_client.post(f"{DATASETS}{ds['id']}/reserve-ids/", {}, format="json")
        assert r.status_code == 200
        assert r.json()["dataset_id"] == ds["dataset_id"]
        svc.reserve_new_deposition.assert_not_called()
        svc.reserve_new_dataset.assert_not_called()

    def test_reserve_ids_keeps_the_first_id_when_the_second_reservation_fails(self, auth_client):
        # A failed dataset reservation must not discard the deposition id just reserved (#1447).
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        Deposition.objects.filter(pk=dep["id"]).update(deposition_id=None)
        Dataset.objects.filter(pk=ds["id"]).update(dataset_id=None)

        svc = mock.Mock()
        svc.reserve_new_deposition.return_value = 55555
        svc.reserve_new_dataset.side_effect = RuntimeError("reservation down")
        with mock.patch("depositions.views.get_reservation_service", return_value=svc):
            r = auth_client.post(f"{DATASETS}{ds['id']}/reserve-ids/", {}, format="json")

        assert r.status_code == 502
        assert Deposition.objects.get(pk=dep["id"]).deposition_id == 55555  # kept
        assert Dataset.objects.get(pk=ds["id"]).dataset_id is None  # still needs one


@pytest.mark.django_db
class TestScoping:
    def test_user_can_see_anothers_deposition(self, auth_client):
        other = User.objects.create_user(username="bob@example.com", password="pw")
        other_client = APIClient()
        other_client.force_login(other)
        dep = _make_deposition(other_client)
        assert auth_client.get(f"{DEPOSITIONS}{dep['id']}/").status_code == 200

    def test_scope_mine_excludes_others(self, auth_client):
        other = User.objects.create_user(username="carol@example.com", password="pw")
        other_client = APIClient()
        other_client.force_login(other)
        others_dep = _make_deposition(other_client)
        mine = _make_deposition(auth_client)
        body = auth_client.get(f"{DEPOSITIONS}?scope=mine").json()
        ids = {s["id"] for s in body["submissions"]}
        assert mine["id"] in ids
        assert others_dep["id"] not in ids

    def test_any_user_can_edit_anothers_deposition(self, auth_client):
        other = User.objects.create_user(username="dave@example.com", password="pw")
        other_client = APIClient()
        other_client.force_login(other)
        dep = _make_deposition(auth_client)  # created by alice
        r = other_client.patch(f"{DEPOSITIONS}{dep['id']}/", {"description": "collab edit"}, format="json")
        assert r.status_code == 200

    def test_any_user_can_delete_anothers_deposition(self, auth_client):
        other = User.objects.create_user(username="erin@example.com", password="pw")
        other_client = APIClient()
        other_client.force_login(other)
        dep = _make_deposition(auth_client)
        assert other_client.delete(f"{DEPOSITIONS}{dep['id']}/").status_code == 204

    def test_any_user_can_add_dataset_to_anothers_deposition(self, auth_client):
        other = User.objects.create_user(username="frank@example.com", password="pw")
        other_client = APIClient()
        other_client.force_login(other)
        dep = _make_deposition(auth_client)
        r = other_client.post(DATASETS, {"deposition": dep["id"], "title": "collab dataset"}, format="json")
        assert r.status_code == 201, r.content


@pytest.mark.django_db
class TestAuthorsJsonValidation:
    @pytest.mark.parametrize("dataset_level", [False, True])
    def test_valid_authors_json_accepted(self, auth_client, dataset_level):
        dep = _make_deposition(auth_client)
        person = Person.objects.create(given_name="Ada", family_name="Lovelace")
        target = f"{DEPOSITIONS}{dep['id']}/"
        if dataset_level:
            dataset = _make_dataset(auth_client, dep["id"])
            target = f"{DATASETS}{dataset['id']}/"
        r = auth_client.patch(
            target,
            {
                "authors_json": [
                    {"author_id": person.pk, "author_list_order": 1, "is_primary": True, "is_corresponding": False},
                ]
            },
            format="json",
        )
        assert r.status_code == 200
        assert r.json()["authors_json"] == [
            {"author_id": person.pk, "author_list_order": 1, "is_primary": True, "is_corresponding": False}
        ]

    @pytest.mark.parametrize("dataset_level", [False, True])
    @pytest.mark.parametrize(
        "entry",
        [
            {"full_name": "Test Author", "affiliation": "Example Institute", "orcid": "0000-0002-1825-0097"},
            {"author_id": 7, "full_name": "Inline override"},
            {"author_id": 7, "affiliation": "Inline affiliation"},
            {"author_id": 7, "orcid": "0000-0002-1825-0097"},
            {"author_id": 7, "identifier_type": "orcid"},
            {},
            {"is_primary": True},
            {"author_id": None},
            {"author_id": True},
            {"author_id": 0},
            {"author_id": -1},
            {"author_id": "seven"},
        ],
    )
    def test_inline_or_invalid_author_rejected(self, auth_client, dataset_level, entry):
        dep = _make_deposition(auth_client)
        target = f"{DEPOSITIONS}{dep['id']}/"
        if dataset_level:
            dataset = _make_dataset(auth_client, dep["id"])
            target = f"{DATASETS}{dataset['id']}/"
        r = auth_client.patch(
            target,
            {"authors_json": [entry]},
            format="json",
        )
        assert r.status_code == 400, r.content
        assert "authors_json" in r.json()
        assert auth_client.get(target).json()["authors_json"] == []

    def test_authors_json_wrong_field_type_rejected(self, auth_client):
        dep = _make_deposition(auth_client)
        r = auth_client.patch(
            f"{DEPOSITIONS}{dep['id']}/",
            {"authors_json": [{"author_id": "seven"}]},
            format="json",
        )
        assert r.status_code == 400
        assert "authors_json" in r.json()

    def test_authors_json_not_a_list_rejected(self, auth_client):
        dep = _make_deposition(auth_client)
        r = auth_client.patch(f"{DEPOSITIONS}{dep['id']}/", {"authors_json": "nope"}, format="json")
        assert r.status_code == 400


@pytest.mark.django_db
class TestDatasetFundingSync:
    def test_add_funding(self, auth_client):
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        r = auth_client.patch(
            f"{DATASETS}{ds['id']}/",
            {"funding": [{"funding_agency_name": "NIH", "grant_id": "G1"}]},
            format="json",
        )
        assert r.status_code == 200
        funding = r.json()["funding"]
        assert len(funding) == 1
        assert funding[0]["funding_agency_name"] == "NIH"

    def test_funding_replace_deletes_missing(self, auth_client):
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        r = auth_client.patch(
            f"{DATASETS}{ds['id']}/",
            {"funding": [{"funding_agency_name": "NIH"}, {"funding_agency_name": "NSF"}]},
            format="json",
        )
        keep_id = r.json()["funding"][0]["id"]

        r = auth_client.patch(
            f"{DATASETS}{ds['id']}/",
            {"funding": [{"id": keep_id, "funding_agency_name": "NIH-renamed"}]},
            format="json",
        )
        funding = r.json()["funding"]
        assert len(funding) == 1
        assert funding[0]["funding_agency_name"] == "NIH-renamed"

    def test_stray_funding_id_does_not_500(self, auth_client):
        """A funding id that isn't this dataset's must create a fresh row, not crash."""
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        r = auth_client.patch(
            f"{DATASETS}{ds['id']}/",
            {"funding": [{"id": 999999, "funding_agency_name": "Ghost"}]},
            format="json",
        )
        assert r.status_code == 200
        assert len(r.json()["funding"]) == 1


@pytest.mark.django_db
class TestDatasetSessionGuard:
    def test_duplicate_sessions_rejected_without_changing_saved_data(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation, TiltseriesMetadata

        metadata = TiltseriesMetadata.objects.create(session=owned_session, acceleration_voltage=300)
        annotation = DepositionAnnotation.objects.create(session=owned_session, copick_kind="picks", copick_ref="run1")
        response = auth_client.patch(
            f"{DATASETS}{owned_session.dataset_id}/",
            {
                "title": "Must not be saved",
                "sessions": [
                    {"msi_session": owned_session.msi_session_id, "aretomo_run_name": "run1"},
                    {"msi_session": owned_session.msi_session_id, "aretomo_run_name": "run2"},
                ],
            },
            format="json",
        )
        assert response.status_code == 400
        assert "sessions" in response.json()
        owned_session.refresh_from_db()
        owned_session.dataset.refresh_from_db()
        assert owned_session.aretomo_run_name == ""
        assert owned_session.dataset.title == "DS"
        assert TiltseriesMetadata.objects.filter(pk=metadata.pk).exists()
        assert DepositionAnnotation.objects.filter(pk=annotation.pk).exists()

    def test_session_without_msi_session_returns_400(self, auth_client):
        """Missing msi_session must be a clean 400, not a 500 KeyError."""
        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        r = auth_client.patch(
            f"{DATASETS}{ds['id']}/",
            {"sessions": [{"aretomo_run_name": "run1"}]},
            format="json",
        )
        assert r.status_code == 400
        assert "sessions" in r.json()

    def test_omitting_a_session_does_not_delete_it(self, auth_client, owned_session):
        """A dataset edit that omits a session must leave it (and its metadata) intact (#1457)."""
        from depositions.models import DepositionSession, TiltseriesMetadata

        metadata = TiltseriesMetadata.objects.create(session=owned_session, acceleration_voltage=300)
        r = auth_client.patch(f"{DATASETS}{owned_session.dataset_id}/", {"sessions": []}, format="json")
        assert r.status_code == 200, r.content
        assert DepositionSession.objects.filter(pk=owned_session.pk).exists()
        assert TiltseriesMetadata.objects.filter(pk=metadata.pk).exists()

    def test_delete_session_removes_it(self, auth_client, owned_session):
        from depositions.models import DepositionSession

        r = auth_client.delete(f"{SESSIONS}{owned_session.id}/")
        assert r.status_code == 204
        assert not DepositionSession.objects.filter(pk=owned_session.pk).exists()

    # A running job blocks; a failed one must be reset (Edit metadata) to pending before deleting.
    @pytest.mark.parametrize("state", ["prep_running", "failed"])
    def test_delete_session_blocked_until_reset(self, auth_client, owned_session, state):
        from depositions.models import DatasetJob, DepositionSession

        DatasetJob.objects.create(dataset=owned_session.dataset, state=state)
        r = auth_client.delete(f"{SESSIONS}{owned_session.id}/")
        assert r.status_code == 409
        assert DepositionSession.objects.filter(pk=owned_session.pk).exists()

    def _autofill(self, session):
        """Mark `session` auto-filled the way the auto-fill action does."""
        from django.utils import timezone

        from depositions.models import TiltseriesMetadata

        session.aretomo_run_name = "run1"
        session.last_autofill_at = timezone.now()
        session.last_autofill_duration_seconds = 12
        session.save()
        TiltseriesMetadata.objects.create(session=session, acceleration_voltage=300, autofill_metadata={"raw": 1})

    def test_changing_aretomo_run_resets_autofill(self, auth_client, owned_session):
        """A new AreTomo run makes the autofill stale; its markers clear so submit re-requires it (#1267)."""
        from depositions.services.dataprep_config import dataset_is_ready

        self._autofill(owned_session)
        r = auth_client.patch(
            f"{DATASETS}{owned_session.dataset_id}/",
            {"sessions": [{"msi_session": owned_session.msi_session_id, "aretomo_run_name": "run2"}]},
            format="json",
        )
        assert r.status_code == 200, r.content
        owned_session.refresh_from_db()
        assert owned_session.aretomo_run_name == "run2"
        assert owned_session.last_autofill_at is None
        assert owned_session.tiltseries_metadata.autofill_metadata == {}
        # The actual goal: the dataset is no longer submittable until auto-fill re-runs.
        assert dataset_is_ready(owned_session.dataset) is False

    def test_changing_aretomo_run_via_session_patch_resets_autofill(self, auth_client, owned_session):
        """The /sessions/<id>/ write path resets autofill too, not just the dataset save (#1267)."""
        self._autofill(owned_session)
        r = auth_client.patch(f"{SESSIONS}{owned_session.id}/", {"aretomo_run_name": "run2"}, format="json")
        assert r.status_code == 200, r.content
        owned_session.refresh_from_db()
        assert owned_session.last_autofill_at is None
        assert owned_session.tiltseries_metadata.autofill_metadata == {}

    def test_resaving_same_aretomo_run_keeps_autofill(self, auth_client, owned_session):
        """Saving the session without changing the run must NOT wipe a valid autofill (#1267)."""
        self._autofill(owned_session)
        r = auth_client.patch(
            f"{DATASETS}{owned_session.dataset_id}/",
            {"sessions": [{"msi_session": owned_session.msi_session_id, "aretomo_run_name": "run1"}]},
            format="json",
        )
        assert r.status_code == 200, r.content
        owned_session.refresh_from_db()
        assert owned_session.last_autofill_at is not None
        assert owned_session.tiltseries_metadata.autofill_metadata == {"raw": 1}

    def test_client_cannot_write_autofill_metadata(self, auth_client, owned_session):
        """autofill_metadata is read-only: a stale client autosave must not re-populate it (#1267)."""
        self._autofill(owned_session)
        owned_session.clear_autofill()
        r = auth_client.patch(
            f"{SESSIONS}{owned_session.id}/",
            {"tiltseries_metadata": {"autofill_metadata": {"stale": 1}}},
            format="json",
        )
        assert r.status_code == 200, r.content
        owned_session.refresh_from_db()
        assert owned_session.tiltseries_metadata.autofill_metadata == {}


@pytest.fixture
def owned_session(user):
    """A DepositionSession under a deposition owned by `user` (the auth_client user)."""
    from tem.models import Camera, ImagingWorkflow, Microscope, MsiSession, SessionPlan, Software

    from depositions.models import Dataset, Deposition, DepositionSession

    dep = Deposition.objects.create(submitter_user=user, title="Dep")
    ds = Dataset.objects.create(deposition=dep, title="DS")
    session_plan = SessionPlan.objects.create(
        scope=Microscope.objects.create(name="TestScope", cs=2.7),
        camera=Camera.objects.create(name="TestCamera", root_dir="/r", frame_format="eer", initial_frame_base_dir="/f"),
        imaging_workflow=ImagingWorkflow.objects.create(imaging_mode="tem", workflow="tomo"),
        software=Software.objects.create(name="SW"),
    )
    msi = MsiSession.objects.create(name="24nov10", session_plan=session_plan)
    return DepositionSession.objects.create(dataset=ds, msi_session=msi)


@pytest.mark.django_db
def test_dataset_deposition_cannot_be_reassigned_via_patch(auth_client, owned_session):
    """A dataset's parent deposition is fixed; a PATCH can't move it into another deposition."""
    from depositions.models import Deposition

    other = Deposition.objects.create(title="Someone else's")
    dataset = owned_session.dataset
    original = dataset.deposition_id
    r = auth_client.patch(f"{DATASETS}{dataset.id}/", {"deposition": other.id}, format="json")
    assert r.status_code == 200, r.content
    dataset.refresh_from_db()
    assert dataset.deposition_id == original


@pytest.mark.django_db
def test_session_msi_session_cannot_be_reassigned_via_patch(auth_client, owned_session):
    """A session's msi_session is fixed when it's added; a PATCH can't repoint it."""
    from tem.models import MsiSession

    other = MsiSession.objects.create(name="99zzz99", session_plan=owned_session.msi_session.session_plan)
    original = owned_session.msi_session_id
    r = auth_client.patch(f"{SESSIONS}{owned_session.id}/", {"msi_session": other.id}, format="json")
    assert r.status_code == 200, r.content
    owned_session.refresh_from_db()
    assert owned_session.msi_session_id == original


@pytest.mark.django_db
def test_traversal_run_name_via_dataset_sessions_is_rejected(auth_client, owned_session):
    """A run name can't traverse out of cluster paths, even through the nested sessions list."""
    from depositions.validators import RUN_NAME_MESSAGE

    r = auth_client.patch(
        f"{DATASETS}{owned_session.dataset_id}/",
        {"sessions": [{"msi_session": owned_session.msi_session_id, "aretomo_run_name": "../../etc"}]},
        format="json",
    )
    assert r.status_code == 400, r.content
    assert str(r.data["sessions"][0]["aretomo_run_name"][0]) == RUN_NAME_MESSAGE


@pytest.mark.django_db
def test_auto_fill_rejects_unsafe_stored_run_name(auth_client, owned_session):
    """A run name saved past the serializer (admin/legacy) is caught before any cluster work in auto-fill."""
    owned_session.aretomo_run_name = "a/b"
    owned_session.save(update_fields=["aretomo_run_name"])
    with mock.patch("depositions.services.autofill.resolve_review_path") as resolve:
        r = auth_client.post(f"{SESSIONS}{owned_session.id}/auto-fill/")
    assert r.status_code == 400, r.content
    assert "Invalid run name" in r.data["detail"]
    resolve.assert_not_called()


@pytest.mark.django_db
class TestSubsetUpload:
    """POST /sessions/<id>/subset-csv/ parses + stores the selection in the DB."""

    def _url(self, session):
        return f"{SESSIONS}{session.id}/subset-csv/"

    def test_upload_json_stores_selection_and_clears_path(self, auth_client, owned_session):
        owned_session.subset_csv_path = "/old/path.csv"
        owned_session.save(update_fields=["subset_csv_path"])
        payload = {"Selected positions": ["Position_1", "Position_2"], "Filter type": "AND"}
        upload = SimpleUploadedFile("Metadata.json", json.dumps(payload).encode(), content_type="application/json")
        r = auth_client.post(self._url(owned_session), {"file": upload}, format="multipart")
        assert r.status_code == 200, r.content
        assert r.json()["subset_selection"] == payload
        assert r.json()["subset_filename"] == "Metadata.json"
        owned_session.refresh_from_db()
        assert owned_session.subset_selection == payload
        assert owned_session.subset_filename == "Metadata.json"
        assert owned_session.subset_csv_path == ""  # upload clears any cluster path

    def test_missing_file_returns_400(self, auth_client, owned_session):
        r = auth_client.post(self._url(owned_session), {}, format="multipart")
        assert r.status_code == 400

    def test_unsupported_extension_returns_400(self, auth_client, owned_session):
        upload = SimpleUploadedFile("subset.txt", b"nope", content_type="text/plain")
        r = auth_client.post(self._url(owned_session), {"file": upload}, format="multipart")
        assert r.status_code == 400

    def test_malformed_json_returns_400(self, auth_client, owned_session):
        upload = SimpleUploadedFile("Metadata.json", b"{not json", content_type="application/json")
        r = auth_client.post(self._url(owned_session), {"file": upload}, format="multipart")
        assert r.status_code == 400

    def test_any_user_can_upload(self, owned_session):
        other = User.objects.create_user(username="grace@example.com", password="pw")
        client = APIClient()
        client.force_login(other)
        payload = {"Selected positions": ["Position_1"], "Filter type": "AND"}
        upload = SimpleUploadedFile("Metadata.json", json.dumps(payload).encode(), content_type="application/json")
        r = client.post(self._url(owned_session), {"file": upload}, format="multipart")
        assert r.status_code == 200, r.content


@pytest.mark.django_db
class TestAutoFill:
    """POST /sessions/<id>/auto-fill/ runs cryoetportalprep init and populates metadata."""

    def _url(self, session):
        return f"{SESSIONS}{session.id}/auto-fill/"

    def _patch_cluster(self):
        """Isolate the SSH/path plumbing so tests exercise the view, not the cluster."""
        return (
            mock.patch("depositions.services.autofill.deposition_cluster_id", return_value="cluster-a"),
            mock.patch("depositions.services.autofill.Cluster"),
            mock.patch(
                "depositions.services.autofill.resolve_review_path", return_value="/test/aretomo3/24nov10/run001"
            ),
        )

    def test_requires_an_aretomo_run(self, auth_client, owned_session):
        # owned_session has a blank aretomo_run_name
        r = auth_client.post(self._url(owned_session))
        assert r.status_code == 400

    def test_discards_result_when_run_changes_during_the_cluster_read(self, auth_client, owned_session):
        """TOCTOU: a run switched while auto-fill waits on the cluster must not save the old run's metadata."""
        from depositions.models import DepositionSession, TiltseriesMetadata

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        def switch_run_mid_fill(*args, **kwargs):
            # The user picks a different run while the (slow) cluster read is in flight.
            DepositionSession.objects.filter(pk=owned_session.pk).update(aretomo_run_name="run002")
            return {"filled": True, "session": {"acquisition": {}}, "reason": None}

        c1, c2, c3 = self._patch_cluster()
        with c1, c2, c3, mock.patch("depositions.services.autofill.run_autofill_init", side_effect=switch_run_mid_fill):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 400, r.content
        assert "run changed" in r.json()["detail"].lower()
        assert not TiltseriesMetadata.objects.filter(session=owned_session).exists()
        owned_session.refresh_from_db()
        assert owned_session.last_autofill_at is None

    def test_populates_instrument_from_tem(self, auth_client, owned_session):
        """Facility-record fields come from the session's Microscope/Camera."""
        from tem.models import AcquisitionSettings

        from depositions.models import TiltseriesMetadata

        plan = owned_session.msi_session.session_plan
        plan.scope.manufacturer = "TFS"
        plan.scope.model = "Krios G4"
        plan.scope.energy_filter = "Selectris X"
        plan.scope.phase_plate = "Volta"
        plan.scope.image_correctors = ["Cs corrector"]
        plan.scope.save()
        plan.camera.manufacturer = "Gatan"
        plan.camera.model = "K3"
        plan.camera.save()

        owned_session.msi_session.acquisition = AcquisitionSettings.objects.create(
            phase_plate_used=True, energy_filter_used=True
        )
        owned_session.msi_session.save(update_fields=["acquisition"])

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": {"acquisition": {}}, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.microscope_manufacturer == "TFS"
        assert ts.microscope_model == "Krios G4"
        assert ts.microscope_energy_filter == "Selectris X"
        assert ts.microscope_phase_plate == "Volta"
        assert ts.microscope_image_corrector == "Cs corrector"
        assert ts.camera_manufacturer == "Gatan"
        assert ts.camera_model == "K3"

    def test_installed_but_unused_phase_plate_is_not_asserted(self, auth_client, owned_session):
        """An installed phase plate that wasn't operated this session must not populate the record."""
        from depositions.models import TiltseriesMetadata

        plan = owned_session.msi_session.session_plan
        plan.scope.phase_plate = "Volta"
        plan.scope.save()
        # No acquisition record → usage unknown → the installed phase plate is not asserted.

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": {"acquisition": {}}, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.microscope_phase_plate == ""

    def test_rerun_clears_phase_plate_when_flipped_to_not_used(self, auth_client, owned_session):
        """used=True writes the phase plate; flipping to used=False and re-running must clear it."""
        from tem.models import AcquisitionSettings

        from depositions.models import TiltseriesMetadata

        plan = owned_session.msi_session.session_plan
        plan.scope.phase_plate = "Volta"
        plan.scope.save()
        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        msi = owned_session.msi_session
        msi.acquisition = AcquisitionSettings.objects.create(phase_plate_used=True)
        msi.save(update_fields=["acquisition"])

        init = {"filled": True, "session": {"acquisition": {}}, "reason": None}

        c1, c2, c3 = self._patch_cluster()
        with c1, c2, c3, mock.patch("depositions.services.autofill.run_autofill_init", return_value=init):
            auth_client.post(self._url(owned_session))
        assert TiltseriesMetadata.objects.get(session=owned_session).microscope_phase_plate == "Volta"

        # Operator marks it not used and re-runs auto-fill → the stale value must be cleared.
        msi.acquisition.phase_plate_used = False
        msi.acquisition.save(update_fields=["phase_plate_used"])

        c1, c2, c3 = self._patch_cluster()
        with c1, c2, c3, mock.patch("depositions.services.autofill.run_autofill_init", return_value=init):
            auth_client.post(self._url(owned_session))
        assert TiltseriesMetadata.objects.get(session=owned_session).microscope_phase_plate == ""

    @pytest.mark.parametrize("installed", [True, False])
    def test_rerun_preserves_manual_values_for_unknown_phase_plate_or_blank_instrument(
        self, auth_client, owned_session, installed
    ):
        """Unknown phase plate usage stays unasserted; the installed energy filter is assumed used."""
        from tem.models import AcquisitionSettings

        from depositions.models import TiltseriesMetadata

        msi = owned_session.msi_session
        msi.acquisition = AcquisitionSettings.objects.create(phase_plate_used=None, energy_filter_used=None)
        msi.save(update_fields=["acquisition"])
        msi.session_plan.scope.phase_plate = "Volta" if installed else ""
        msi.session_plan.scope.energy_filter = "Selectris X" if installed else ""
        msi.session_plan.scope.save()
        TiltseriesMetadata.objects.create(
            session=owned_session,
            microscope_phase_plate="Volta (manual)",
            microscope_energy_filter="Selectris X (manual)",
        )
        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": {"acquisition": {}}, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.microscope_phase_plate == "Volta (manual)"
        assert ts.microscope_energy_filter == ("Selectris X" if installed else "Selectris X (manual)")

    def test_populated_tem_overwrites_existing_value(self, auth_client, owned_session):
        """The other half of the contract: a populated tem value wins over an existing row value."""
        from depositions.models import TiltseriesMetadata

        TiltseriesMetadata.objects.create(session=owned_session, microscope_manufacturer="OldCorp")
        plan = owned_session.msi_session.session_plan
        plan.scope.manufacturer = "TFS"
        plan.scope.save()
        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": {"acquisition": {}}, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.microscope_manufacturer == "TFS"  # tem value overwrote the old one

    def test_populates_metadata_and_stamps(self, auth_client, owned_session):
        from depositions.models import TiltseriesMetadata, TomogramMetadata

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])

        raw = {
            "total_dose": 120.0,
            "tilt_axis_angle": None,
            "acquisition": {
                "pixel_spacing": 1.54,
                "acceleration_voltage_kv": 300.0,
                "spherical_aberration_constant": 2.7,
                "aretomo_version": "AreTomo3 2.1.0",
                "binned_voxel_ratio": 8,
            },
        }
        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": raw, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.pixel_spacing == 1.54
        assert ts.acceleration_voltage == 300.0
        assert ts.total_flux == 120.0
        assert ts.tilt_axis is None
        assert ts.data_acquisition_software == "SW"
        assert ts.autofill_metadata == raw
        assert ts.is_aligned is False
        assert ts.aligned_tiltseries_binning == 1
        assert ts.binning_from_frames is None
        tomos = {t.flavor: t for t in TomogramMetadata.objects.filter(session=owned_session)}
        assert set(tomos) == {"denoised", "filtered"}
        assert tomos["denoised"].reconstruction_software == "AreTomo3 2.1.0"
        assert tomos["denoised"].voxel_spacing == 12.32
        assert tomos["denoised"].processing_software == "DenoisET"
        assert tomos["denoised"].is_visualization_default is True
        assert tomos["filtered"].processing_software == "AreTomo3 2.1.0"
        assert tomos["filtered"].is_visualization_default is False
        assert tomos["denoised"].autofill_metadata == raw
        owned_session.refresh_from_db()
        assert owned_session.last_autofill_at is not None
        assert owned_session.last_autofill_duration_seconds is not None

    def _run_autofill(self, auth_client, session, raw):
        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": raw, "reason": None},
            ),
        ):
            return auth_client.post(self._url(session))

    def test_rerun_preserves_manual_binning_that_differs_from_volume_binning(self, auth_client, owned_session):
        """binning_from_frames is manual; the mapper never sets it, so a re-run keeps the stored value."""
        from depositions.models import TiltseriesMetadata

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])
        TiltseriesMetadata.objects.create(session=owned_session, binning_from_frames=2)

        r = self._run_autofill(auth_client, owned_session, {"acquisition": {"binned_voxel_ratio": 8}})

        assert r.status_code == 200, r.content
        assert TiltseriesMetadata.objects.get(session=owned_session).binning_from_frames == 2

    def test_rerun_preserves_manual_binning_that_matches_volume_binning(self, auth_client, owned_session):
        """A deliberate value equal to volume binning must survive — equality does not prove it was auto-set."""
        from depositions.models import TiltseriesMetadata

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])
        TiltseriesMetadata.objects.create(session=owned_session, binning_from_frames=8)

        r = self._run_autofill(auth_client, owned_session, {"acquisition": {"binned_voxel_ratio": 8}})

        assert r.status_code == 200, r.content
        assert TiltseriesMetadata.objects.get(session=owned_session).binning_from_frames == 8

    def test_prunes_stale_flavor_rows(self, auth_client, owned_session):
        """Re-running auto-fill drops a leftover pre-migration flavor="" row."""
        from depositions.models import TomogramMetadata

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])
        TomogramMetadata.objects.create(session=owned_session, flavor="", reconstruction_software="old")

        raw = {"acquisition": {"aretomo_version": "AreTomo3 2.1.0", "pixel_spacing": 1.5, "binned_voxel_ratio": 8}}
        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": raw, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))

        assert r.status_code == 200, r.content
        flavors = {t.flavor for t in TomogramMetadata.objects.filter(session=owned_session)}
        assert flavors == {"denoised", "filtered"}  # stale "" row pruned

    def test_unprefixed_run_is_normalized_to_run_dir(self, auth_client, owned_session):
        # Runs are stored as "001" but the cluster dir is "run001" - the view must prefix it.
        owned_session.aretomo_run_name = "001"
        owned_session.save(update_fields=["aretomo_run_name"])
        resolve = mock.patch(
            "depositions.services.autofill.resolve_review_path", return_value="/test/aretomo3/x/run001"
        )
        with (
            mock.patch("depositions.services.autofill.deposition_cluster_id", return_value="cluster-a"),
            mock.patch("depositions.services.autofill.Cluster"),
            resolve as resolve_mock,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": True, "session": {"acquisition": {}}, "reason": None},
            ),
        ):
            r = auth_client.post(self._url(owned_session))
        assert r.status_code == 200, r.content
        assert resolve_mock.call_args.kwargs["proc_run"] == "run001"

    @pytest.mark.parametrize(
        "reason, expected",
        [
            ("Metrics file not found", "Check the AreTomo run on the Sources step."),
            ("environment_unavailable", "Auto-fill is unavailable on this cluster."),
            ("dataportal_env_unconfigured", "Auto-fill is unavailable on this cluster."),
        ],
    )
    def test_init_failure_returns_502(self, auth_client, owned_session, reason, expected):
        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])
        c1, c2, c3 = self._patch_cluster()
        with (
            c1,
            c2,
            c3,
            mock.patch(
                "depositions.services.autofill.run_autofill_init",
                return_value={"filled": False, "session": None, "reason": reason},
            ),
        ):
            r = auth_client.post(self._url(owned_session))
        assert r.status_code == 502
        detail = r.json()["detail"]
        assert "Metrics file not found" not in detail
        assert detail == expected

    def test_path_resolution_failure_returns_public_502(self, auth_client, owned_session):
        from stores.models import Cluster, PathType

        owned_session.aretomo_run_name = "run001"
        owned_session.save(update_fields=["aretomo_run_name"])
        with (
            mock.patch("depositions.services.autofill.deposition_cluster_id", return_value="cluster-a"),
            mock.patch.object(Cluster.objects, "get"),
            mock.patch("depositions.services.autofill.resolve_review_path", side_effect=PathType.DoesNotExist("path")),
            mock.patch("depositions.services.autofill.run_autofill_init") as init,
        ):
            response = auth_client.post(self._url(owned_session))

        assert response.status_code == 502
        assert response.json() == {"detail": "Couldn't reach the cluster to auto-fill. Please try again."}
        init.assert_not_called()


@pytest.mark.django_db
class TestTomogramFlavorValidation:
    """PATCH /sessions/<id> tomogram_metadata must carry valid, unique flavors."""

    def _patch(self, auth_client, session, tomos):
        return auth_client.patch(f"{SESSIONS}{session.id}/", {"tomogram_metadata": tomos}, format="json")

    def test_accepts_denoised_and_filtered(self, auth_client, owned_session):
        from depositions.models import TomogramMetadata

        r = self._patch(
            auth_client,
            owned_session,
            [{"flavor": "denoised", "voxel_spacing": 7.84}, {"flavor": "filtered", "voxel_spacing": 7.84}],
        )
        assert r.status_code == 200, r.content
        assert {t.flavor for t in TomogramMetadata.objects.filter(session=owned_session)} == {"denoised", "filtered"}

    def test_rejects_invalid_flavor(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, [{"flavor": "raw", "voxel_spacing": 7.84}])
        assert r.status_code == 400

    def test_rejects_blank_flavor(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, [{"flavor": "", "voxel_spacing": 7.84}])
        assert r.status_code == 400

    def test_rejects_missing_flavor(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, [{"voxel_spacing": 7.84}])
        assert r.status_code == 400

    def test_rejects_duplicate_flavor(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, [{"flavor": "denoised"}, {"flavor": "denoised"}])
        assert r.status_code == 400


@pytest.mark.django_db
class TestManualSaveStampsAlignment:
    def _patch(self, auth_client, session, tiltseries):
        return auth_client.patch(f"{SESSIONS}{session.id}/", {"tiltseries_metadata": tiltseries}, format="json")

    def test_manual_tiltseries_save_sets_alignment_values(self, auth_client, owned_session):
        from depositions.models import TiltseriesMetadata

        r = self._patch(auth_client, owned_session, {"acceleration_voltage": 300, "pixel_spacing": 1.54})
        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.is_aligned is False
        assert ts.aligned_tiltseries_binning == 1

    def test_fixed_pair_wins_over_any_client_supplied_values(self, auth_client, owned_session):
        from depositions.models import TiltseriesMetadata

        r = self._patch(auth_client, owned_session, {"is_aligned": True, "aligned_tiltseries_binning": 4})
        assert r.status_code == 200, r.content
        ts = TiltseriesMetadata.objects.get(session=owned_session)
        assert ts.is_aligned is False
        assert ts.aligned_tiltseries_binning == 1


@pytest.mark.django_db
class TestDatasetLoadsSessionMetadata:
    """Dataset GET must return saved session metadata so the wizard reloads edits on reopen"""

    @pytest.mark.parametrize("method", ["get", "patch"])
    def test_dataset_response_query_count_stays_flat_as_sessions_grow(self, auth_client, owned_session, method):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from tem.models import MsiSession

        from depositions.models import DepositionSession

        url = f"{DATASETS}{owned_session.dataset_id}/"

        def read_response():
            if method == "patch":
                return auth_client.patch(url, {"title": "Updated"}, format="json")
            return auth_client.get(url)

        with CaptureQueriesContext(connection) as few:
            response = read_response()
        assert response.status_code == 200
        assert len(response.json()["sessions"]) == 1

        names = {owned_session.msi_session.name}
        for i in range(5):
            session = MsiSession.objects.create(
                name=f"extra-session-{i}", session_plan_id=owned_session.msi_session.session_plan_id
            )
            DepositionSession.objects.create(dataset_id=owned_session.dataset_id, msi_session=session)
            names.add(session.name)

        with CaptureQueriesContext(connection) as many:
            response = read_response()
        assert response.status_code == 200
        assert {session["msi_session_name"] for session in response.json()["sessions"]} == names
        assert len(many) == len(few), f"query count grew with session count: {len(few)} -> {len(many)}"

    def test_dataset_get_includes_saved_metadata(self, auth_client, owned_session):
        from django.utils import timezone

        from depositions.models import TiltseriesMetadata, TomogramMetadata

        TiltseriesMetadata.objects.create(session=owned_session, acceleration_voltage=302)
        TomogramMetadata.objects.create(session=owned_session, flavor="denoised", voxel_spacing=7.84)
        owned_session.last_autofill_at = timezone.now()
        owned_session.save(update_fields=["last_autofill_at"])

        r = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert r.status_code == 200, r.content
        sess = next(s for s in r.json()["sessions"] if s["id"] == owned_session.id)
        assert sess["tiltseries_metadata"]["acceleration_voltage"] == 302
        assert sess["tomogram_metadata"][0]["flavor"] == "denoised"
        assert sess["tomogram_metadata"][0]["voxel_spacing"] == 7.84
        # last_autofill_at must load too, else the wizard shows "Auto-fill" (not "Re-run") on reopen
        # and skips the overwrite confirm.
        assert sess["last_autofill_at"] is not None

    def test_dataset_get_without_metadata_does_not_error(self, auth_client, owned_session):
        r = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert r.status_code == 200, r.content
        sess = next(s for s in r.json()["sessions"] if s["id"] == owned_session.id)
        assert sess.get("tiltseries_metadata") is None
        assert sess["tomogram_metadata"] == []


@pytest.mark.django_db
@pytest.mark.parametrize("target", ["sample", "assay", "annotation"])
def test_invalid_ontology_ids_reject_the_entire_save(auth_client, owned_session, target):
    dataset = owned_session.dataset
    if target == "annotation":
        url = f"{SESSIONS}{owned_session.id}/"
        payload = {
            "denoise_run_name": "run999",
            "annotations": [
                {"copick_kind": "picks", "copick_ref": "valid", "object_id": "GO:0005840"},
                {"copick_kind": "picks", "copick_ref": "invalid", "object_id": "GO:1"},
            ],
        }
        error_field = "annotations"
    else:
        url = f"{DATASETS}{dataset.id}/"
        field = {"sample": {"sample": {"tissue_id": "UBERON:1"}}, "assay": {"assay_ontology_id": "EFO:1"}}
        payload = {"title": "Must not save", **field[target]}
        error_field = "sample" if target == "sample" else "assay_ontology_id"
    response = auth_client.patch(url, payload, format="json")
    assert response.status_code == 400, response.content
    assert error_field in response.json()
    original_denoise = owned_session.denoise_run_name
    owned_session.refresh_from_db()
    dataset.refresh_from_db()
    assert owned_session.denoise_run_name == original_denoise
    assert not owned_session.annotations.exists()
    assert dataset.title != "Must not save"
    assert dataset.sample_id is None


@pytest.mark.django_db
class TestAnnotationPersistence:
    """PATCH /sessions/<id>/ upserts annotations by (copick_kind, copick_ref) with full-replace."""

    def _url(self, session):
        return f"{SESSIONS}{session.id}/"

    def _ann(self, ref, **over):
        return {"copick_kind": "picks", "copick_ref": ref, "object_name": "ribosome", **over}

    def _patch(self, client, session, annotations):
        return client.patch(self._url(session), {"annotations": annotations}, format="json")

    def test_creates_annotations(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        r = self._patch(
            auth_client, owned_session, [self._ann("ribosome-0"), self._ann("mito-0", copick_kind="segmentations")]
        )
        assert r.status_code == 200, r.content
        assert DepositionAnnotation.objects.filter(session=owned_session).count() == 2

    def test_upserts_by_kind_and_ref(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        self._patch(auth_client, owned_session, [self._ann("ribosome-0", object_count=100)])
        r = self._patch(auth_client, owned_session, [self._ann("ribosome-0", object_count=250)])
        assert r.status_code == 200, r.content
        qs = DepositionAnnotation.objects.filter(session=owned_session)
        assert qs.count() == 1
        assert qs.first().object_count == 250

    def test_full_replace_drops_omitted(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        self._patch(auth_client, owned_session, [self._ann("a"), self._ann("b")])
        r = self._patch(auth_client, owned_session, [self._ann("a")])
        assert r.status_code == 200, r.content
        refs = set(DepositionAnnotation.objects.filter(session=owned_session).values_list("copick_ref", flat=True))
        assert refs == {"a"}

    def test_empty_list_clears_all(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        self._patch(auth_client, owned_session, [self._ann("a")])
        r = self._patch(auth_client, owned_session, [])
        assert r.status_code == 200, r.content
        assert DepositionAnnotation.objects.filter(session=owned_session).count() == 0

    def test_omitting_annotations_key_leaves_them_untouched(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        self._patch(auth_client, owned_session, [self._ann("a")])
        r = auth_client.patch(self._url(owned_session), {"tiltseries_metadata": {"pixel_spacing": 1.5}}, format="json")
        assert r.status_code == 200, r.content
        assert DepositionAnnotation.objects.filter(session=owned_session).count() == 1

    def test_get_returns_annotations(self, auth_client, owned_session):
        self._patch(auth_client, owned_session, [self._ann("a")])
        r = auth_client.get(self._url(owned_session))
        assert r.status_code == 200
        assert [a["copick_ref"] for a in r.json()["annotations"]] == ["a"]

    def test_any_user_can_patch(self, owned_session):
        other = User.objects.create_user(username="mallory@example.com", password="pw")
        client = APIClient()
        client.force_login(other)
        r = self._patch(client, owned_session, [self._ann("a")])
        assert r.status_code == 200

    def test_creates_nested_method_links(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        links = [
            {"link_type": "source_code", "link": "https://github.com/x/y"},
            {"link_type": "website", "link": "https://example.org", "custom_name": "Project"},
        ]
        r = self._patch(auth_client, owned_session, [self._ann("a", method_links=links)])
        assert r.status_code == 200, r.content
        ann = DepositionAnnotation.objects.get(session=owned_session, copick_ref="a")
        assert ann.method_links.count() == 2
        assert set(ann.method_links.values_list("link_type", flat=True)) == {"source_code", "website"}

    def test_upserts_and_drops_method_links_by_id(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        r = self._patch(
            auth_client,
            owned_session,
            [self._ann("a", method_links=[{"link_type": "website", "link": "https://a.org"}])],
        )
        link = DepositionAnnotation.objects.get(session=owned_session, copick_ref="a").method_links.get()
        # Re-patch with the id present (edit) - should update in place, not duplicate.
        r = self._patch(
            auth_client,
            owned_session,
            [self._ann("a", method_links=[{"id": link.id, "link_type": "website", "link": "https://b.org"}])],
        )
        assert r.status_code == 200, r.content
        ann = DepositionAnnotation.objects.get(session=owned_session, copick_ref="a")
        assert ann.method_links.count() == 1
        assert ann.method_links.get().link == "https://b.org"
        # Re-patch with an empty list - should drop the link.
        self._patch(auth_client, owned_session, [self._ann("a", method_links=[])])
        assert ann.method_links.count() == 0

    def test_stale_link_id_creates_new_row_not_integrity_error(self, auth_client, owned_session):
        from depositions.models import DepositionAnnotation

        # An id that doesn't belong to this annotation must NOT crash - it's treated as a new row.
        r = self._patch(
            auth_client,
            owned_session,
            [self._ann("a", method_links=[{"id": 999999, "link_type": "website", "link": "https://a.org"}])],
        )
        assert r.status_code == 200, r.content
        ann = DepositionAnnotation.objects.get(session=owned_session, copick_ref="a")
        assert ann.method_links.count() == 1
        assert ann.method_links.get().id != 999999

    def test_get_returns_nested_method_links(self, auth_client, owned_session):
        self._patch(
            auth_client,
            owned_session,
            [self._ann("a", method_links=[{"link_type": "website", "link": "https://a.org"}])],
        )
        r = auth_client.get(self._url(owned_session))
        assert r.status_code == 200
        links = r.json()["annotations"][0]["method_links"]
        assert links[0]["link"] == "https://a.org"
        assert "id" in links[0]

    def test_dataset_payload_reloads_annotations_with_method_links(self, auth_client, owned_session):
        """The wizard seeds from GET /datasets/<id> — its nested sessions must carry annotations back."""
        self._patch(
            auth_client,
            owned_session,
            [self._ann("a", object_id="GO:0005840", method_links=[{"link_type": "website", "link": "https://a.org"}])],
        )
        r = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert r.status_code == 200, r.content
        session = r.json()["sessions"][0]
        assert [a["copick_ref"] for a in session["annotations"]] == ["a"]
        assert session["annotations"][0]["object_id"] == "GO:0005840"
        assert session["annotations"][0]["method_links"][0]["link"] == "https://a.org"

    def test_dataset_payload_annotations_do_not_n_plus_1(self, auth_client, owned_session):
        """GET /datasets/<id> query count must not grow with annotation count."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        url = f"{DATASETS}{owned_session.dataset_id}/"
        links = [{"link_type": "website", "link": f"https://l{i}.org"} for i in range(3)]

        self._patch(auth_client, owned_session, [self._ann(f"a{i}", method_links=links) for i in range(2)])
        with CaptureQueriesContext(connection) as few:
            assert auth_client.get(url).status_code == 200

        self._patch(auth_client, owned_session, [self._ann(f"a{i}", method_links=links) for i in range(20)])
        with CaptureQueriesContext(connection) as many:
            r = auth_client.get(url)
        assert r.status_code == 200, r.content
        anns = r.json()["sessions"][0]["annotations"]
        assert len(anns) == 20
        assert len(anns[0]["method_links"]) == 3  # else a flat count would pass with the link nesting gone
        assert len(many) == len(few), f"query count grew with annotation count: {len(few)} -> {len(many)}"

    def test_deposition_payload_annotations_do_not_n_plus_1(self, auth_client, owned_session):
        """GET /depositions/<id> nests the same annotations -> method_links; query count must stay flat."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        url = f"{DEPOSITIONS}{owned_session.dataset.deposition_id}/"
        links = [{"link_type": "website", "link": f"https://l{i}.org"} for i in range(3)]

        self._patch(auth_client, owned_session, [self._ann(f"a{i}", method_links=links) for i in range(2)])
        with CaptureQueriesContext(connection) as few:
            assert auth_client.get(url).status_code == 200

        self._patch(auth_client, owned_session, [self._ann(f"a{i}", method_links=links) for i in range(20)])
        with CaptureQueriesContext(connection) as many:
            r = auth_client.get(url)
        assert r.status_code == 200
        # Check the links are actually there, so a flat query count can't pass with the nesting gone.
        anns = r.json()["datasets"][0]["sessions"][0]["annotations"]
        assert len(anns) == 20
        assert len(anns[0]["method_links"]) == 3
        assert len(many) == len(few), f"query count grew with annotation count: {len(few)} -> {len(many)}"

    def test_patch_response_reflects_written_links(self, auth_client, owned_session):
        """The PATCH body itself must serialize freshly-written annotations + links (not a stale prefetch)."""
        r = self._patch(
            auth_client,
            owned_session,
            [self._ann("a", method_links=[{"link_type": "website", "link": "https://fresh.org"}])],
        )
        assert r.status_code == 200, r.content
        anns = r.json()["annotations"]
        assert [a["copick_ref"] for a in anns] == ["a"]
        link = anns[0]["method_links"][0]
        assert link["link"] == "https://fresh.org"
        assert isinstance(link.get("id"), int)


@pytest.mark.django_db
class TestSelectedCopickRunsShape:
    """selected_copick_runs must be a list of unique, non-empty run-name strings."""

    def _url(self, session):
        return f"{SESSIONS}{session.id}/"

    def _patch(self, client, session, runs):
        return client.patch(self._url(session), {"selected_copick_runs": runs}, format="json")

    def test_accepts_list_of_run_names(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, ["run001", "run003"])
        assert r.status_code == 200, r.content
        owned_session.refresh_from_db()
        assert owned_session.selected_copick_runs == ["run001", "run003"]

    def test_accepts_empty_list(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, [])
        assert r.status_code == 200, r.content

    def test_rejects_non_list(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, "run001")
        assert r.status_code == 400
        assert "selected_copick_runs" in r.json()

    def test_rejects_non_string_entry(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, ["run001", 123])
        assert r.status_code == 400

    def test_rejects_empty_string_entry(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, ["run001", "  "])
        assert r.status_code == 400

    def test_rejects_duplicates(self, auth_client, owned_session):
        r = self._patch(auth_client, owned_session, ["run001", "run001"])
        assert r.status_code == 400

    def test_dataset_nested_session_also_validates(self, auth_client, owned_session):
        r = auth_client.patch(
            f"{DATASETS}{owned_session.dataset_id}/",
            {"sessions": [{"msi_session": owned_session.msi_session_id, "selected_copick_runs": [123]}]},
            format="json",
        )
        assert r.status_code == 400


@pytest.mark.django_db
class TestPreparationSources:
    def test_offers_selected_grid_notes_without_writing_dataset(self, auth_client, owned_session):
        from cryo_grids.models import CryoGrid, PlungeFreezingDevice, PlungeFreezingSession, Sample, Site, Specimen

        sample = Sample.objects.create(name="Source cells", organism_name="Human", organism_taxid=9606)
        specimen = Specimen.objects.create(notes="Cultured and washed")
        specimen.samples.add(sample)
        device = PlungeFreezingDevice.objects.create(name="Freezer", site=Site.objects.create(name="Test site"))
        freezing = PlungeFreezingSession.objects.create(device=device, device_temperature=4, humidity=90)
        grid = CryoGrid.objects.create(
            name="grid1", specimen=specimen, notes="Glow discharged", blot_time=3, freezing_session=freezing
        )
        msi = owned_session.msi_session
        msi.grid = grid
        msi.save(update_fields=["grid"])
        response = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert response.status_code == 200
        sources = response.json()["preparation_sources"]
        assert len(sources) == 1
        assert sources[0]["sample_preparation"] == "Cultured and washed"
        assert "Glow discharged" in sources[0]["grid_preparation"]
        assert "3 s" in sources[0]["grid_preparation"]
        assert "Freezer" in sources[0]["grid_preparation"]
        assert "4 °C; humidity 90%" in sources[0]["grid_preparation"]
        assert sources[0]["sample"]["organism_taxid"] == 9606
        owned_session.dataset.refresh_from_db()
        assert owned_session.dataset.sample_preparation == ""
        assert owned_session.dataset.sample_id is None

    def test_default_grid_omits_placeholder_freezing_values(self, auth_client, owned_session):
        """A 'default grid' placeholder must not offer its default freezing/blot values as 'recorded'."""
        from cryo_grids.models import CryoGrid, PlungeFreezingDevice, PlungeFreezingSession, Sample, Site, Specimen

        specimen = Specimen.objects.create()
        specimen.samples.add(Sample.objects.create(name="unknown"))
        device = PlungeFreezingDevice.objects.create(name="GP2", site=Site.objects.create(name="Default site"))
        freezing = PlungeFreezingSession.objects.create(device=device, device_temperature=4, humidity=95)
        grid = CryoGrid.objects.create(
            name="default grid",
            specimen=specimen,
            notes="This is a default grid when no corresponding grid information available in the database.",
            blot_time=6,
            freezing_session=freezing,
            is_placeholder=True,
        )
        msi = owned_session.msi_session
        msi.grid = grid
        msi.save(update_fields=["grid"])

        response = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert response.status_code == 200
        grid_prep = response.json()["preparation_sources"][0]["grid_preparation"]
        assert "default grid" in grid_prep.lower()  # the disclaimer note is kept
        assert "Recorded freezing settings" not in grid_prep  # placeholder values not offered as recorded
        assert "Recorded blot time" not in grid_prep

    def test_no_grid_has_no_sources(self, auth_client, owned_session):
        response = auth_client.get(f"{DATASETS}{owned_session.dataset_id}/")
        assert response.status_code == 200
        assert response.json()["preparation_sources"] == []


@pytest.mark.django_db
class TestSubmitEndpoint:
    """View-layer behaviour of POST .../submit/ (service logic is covered in test_submit.py)."""

    SERVICE = "depositions.services.submit.submit_dataset_prep"

    def _owned_dataset(self, client):
        dep = _make_deposition(client)
        return _make_dataset(client, dep["id"])

    def test_submit_returns_202_with_state(self, auth_client):
        ds = self._owned_dataset(auth_client)
        job = SimpleNamespace(state="prep_submitted", dataset_status="syncing")
        with mock.patch(self.SERVICE, return_value=job) as m:
            r = auth_client.post(f"{DATASETS}{ds['id']}/submit/")
        assert r.status_code == 202, r.content
        assert r.json() == {"state": "prep_submitted", "dataset_status": "syncing"}
        m.assert_called_once()

    def test_validation_error_maps_to_400(self, auth_client):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=SubmissionValidationError("not ready")):
            r = auth_client.post(f"{DATASETS}{ds['id']}/submit/")
        assert r.status_code == 400
        assert r.json()["detail"] == "not ready"

    @pytest.mark.parametrize("error_type", [OSError, ValueError, LaunchError])
    def test_unexpected_error_maps_to_generic_502(self, auth_client, error_type):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=error_type("sensitive cluster diagnostics")):
            r = auth_client.post(f"{DATASETS}{ds['id']}/submit/")
        assert r.status_code == 502
        assert r.json() == {"detail": "Couldn't reach the cluster to submit. Please try again."}

    def test_any_user_can_submit(self, auth_client, db):
        ds = self._owned_dataset(auth_client)
        other = User.objects.create_user(username="bob@example.com", password="pw")
        client = APIClient()
        client.force_login(other)
        job = SimpleNamespace(state="prep_submitted", dataset_status="syncing")
        with mock.patch(self.SERVICE, return_value=job) as m:
            r = client.post(f"{DATASETS}{ds['id']}/submit/")
        assert r.status_code == 202, r.content
        m.assert_called_once()  # any authenticated user can submit


@pytest.mark.django_db
class TestPushEndpoint:
    """View-layer behaviour of POST .../push/ (service logic is covered in test_submit.py)."""

    SERVICE = "depositions.services.submit.submit_dataset_push"

    def _owned_dataset(self, client):
        dep = _make_deposition(client)
        return _make_dataset(client, dep["id"])

    def test_push_returns_202_with_state(self, auth_client):
        ds = self._owned_dataset(auth_client)
        job = SimpleNamespace(state="push_submitted", dataset_status="syncing")
        with mock.patch(self.SERVICE, return_value=job) as m:
            r = auth_client.post(f"{DATASETS}{ds['id']}/push/")
        assert r.status_code == 202, r.content
        assert r.json() == {"state": "push_submitted", "dataset_status": "syncing"}
        m.assert_called_once()

    def test_push_validation_error_maps_to_400(self, auth_client):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=SubmissionValidationError("push can only start from prep_completed")):
            r = auth_client.post(f"{DATASETS}{ds['id']}/push/")
        assert r.status_code == 400
        assert r.json() == {"detail": "push can only start from prep_completed"}

    @pytest.mark.parametrize("error_type", [OSError, ValueError, LaunchError])
    def test_push_unexpected_error_maps_to_generic_502(self, auth_client, error_type):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=error_type("sensitive cluster diagnostics")):
            r = auth_client.post(f"{DATASETS}{ds['id']}/push/")
        assert r.status_code == 502
        assert r.json() == {"detail": "Couldn't reach the cluster to push. Please try again."}

    def test_any_user_can_push(self, auth_client, db):
        ds = self._owned_dataset(auth_client)
        other = User.objects.create_user(username="grace@example.com", password="pw")
        client = APIClient()
        client.force_login(other)
        job = SimpleNamespace(state="push_submitted", dataset_status="syncing")
        with mock.patch(self.SERVICE, return_value=job) as m:
            r = client.post(f"{DATASETS}{ds['id']}/push/")
        assert r.status_code == 202, r.content
        m.assert_called_once()  # any authenticated user can push


@pytest.mark.django_db
class TestJobStatusEndpoint:
    """GET .../job-status/ reads the DatasetJob row."""

    def _owned_dataset(self, client):
        dep = _make_deposition(client)
        return _make_dataset(client, dep["id"])

    def test_404_before_any_submission(self, auth_client):
        ds = self._owned_dataset(auth_client)
        r = auth_client.get(f"{DATASETS}{ds['id']}/job-status/")
        assert r.status_code == 404

    def test_returns_job_state(self, auth_client):
        from depositions.models import Dataset, DatasetJob

        ds = self._owned_dataset(auth_client)
        DatasetJob.objects.create(dataset=Dataset.objects.get(pk=ds["id"]), state="prep_running")
        r = auth_client.get(f"{DATASETS}{ds['id']}/job-status/")
        assert r.status_code == 200, r.content
        body = r.json()
        assert body["state"] == "prep_running"
        assert body["dataset"] == ds["id"]


@pytest.mark.django_db
class TestLogsEndpoint:
    """GET .../logs/ — live tail is covered in test_logs.py; here we check the view wiring."""

    @pytest.fixture(autouse=True)
    def _clear_log_cache(self):
        # The live-read cooldown uses the process-wide cache; isolate it from other tests.
        cache.clear()
        yield
        cache.clear()

    def _owned_dataset(self, client):
        dep = _make_deposition(client)
        return _make_dataset(client, dep["id"])

    def test_no_job_returns_empty(self, auth_client):
        ds = self._owned_dataset(auth_client)
        r = auth_client.get(f"{DATASETS}{ds['id']}/logs/")
        assert r.status_code == 200, r.content
        assert r.json() == {"logs": "", "state": None, "source": "none"}

    def test_falls_back_to_stored_excerpt_without_a_slurm_id(self, auth_client):
        from depositions.models import Dataset, DatasetJob

        ds = self._owned_dataset(auth_client)
        DatasetJob.objects.create(dataset=Dataset.objects.get(pk=ds["id"]), state="pending", log_excerpt="line1\nline2")
        r = auth_client.get(f"{DATASETS}{ds['id']}/logs/")
        assert r.status_code == 200, r.content
        assert r.json() == {"logs": "line1\nline2", "state": "pending", "phase": "prep", "source": "stored"}

    def _running_job(self, ds):
        from depositions.models import Dataset, DatasetJob

        return DatasetJob.objects.create(
            dataset=Dataset.objects.get(pk=ds["id"]),
            state="prep_running",
            prep_slurm_job_id="123",
            cluster_id="cluster-a",
            log_excerpt="stored tail",
        )

    def test_owner_gets_a_live_read(self, auth_client):
        ds = self._owned_dataset(auth_client)
        self._running_job(ds)
        with (
            mock.patch("depositions.services.logs.clusterio.get_auth_service_user", return_value={"username": "svc"}),
            mock.patch("depositions.services.logs.read_slurm_tail", return_value="live!") as read,
        ):
            r = auth_client.get(f"{DATASETS}{ds['id']}/logs/")
        assert r.json()["source"] == "live"
        read.assert_called_once()

    def test_any_user_gets_a_live_read(self, auth_client):
        # Depositions are open to all, so any logged-in user triggers the read.
        ds = self._owned_dataset(auth_client)
        self._running_job(ds)
        other = User.objects.create_user(username="nonowner@example.com", password="pw")
        client = APIClient()
        client.force_login(other)
        with (
            mock.patch("depositions.services.logs.clusterio.get_auth_service_user", return_value={"username": "svc"}),
            mock.patch("depositions.services.logs.read_slurm_tail", return_value="live!") as read,
        ):
            r = client.get(f"{DATASETS}{ds['id']}/logs/")
        assert r.status_code == 200, r.content
        assert r.json()["source"] == "live"
        read.assert_called_once()

    def test_invalid_log_phase_is_rejected(self, auth_client):
        ds = self._owned_dataset(auth_client)
        response = auth_client.get(f"{DATASETS}{ds['id']}/logs/?phase=validation")
        assert response.status_code == 400

    def test_owner_can_read_prep_log_during_push(self, auth_client):
        ds = self._owned_dataset(auth_client)
        job = self._running_job(ds)
        job.state = "push_running"
        job.push_slurm_job_id = "456"
        job.save()
        auth = {"username": "svc"}
        with (
            mock.patch("depositions.services.logs.clusterio.get_auth_service_user", return_value=auth),
            mock.patch("depositions.services.logs.read_slurm_tail", return_value="prep output") as read,
        ):
            response = auth_client.get(f"{DATASETS}{ds['id']}/logs/?phase=prep")
        assert response.status_code == 200
        assert response.json()["phase"] == "prep"
        assert response.json()["logs"] == "prep output"
        read.assert_called_once_with("cluster-a", auth, "prep", "123")

    def test_requested_push_without_an_attempt_does_not_show_prep_excerpt(self, auth_client):
        from depositions.models import Dataset, DatasetJob

        ds = self._owned_dataset(auth_client)
        DatasetJob.objects.create(dataset=Dataset.objects.get(pk=ds["id"]), state="prep_completed", log_excerpt="prep")
        response = auth_client.get(f"{DATASETS}{ds['id']}/logs/?phase=push")
        assert response.status_code == 200
        assert response.json()["phase"] == "push"
        assert response.json()["logs"] == ""


@pytest.mark.django_db
class TestRawLogPrivacy:
    @pytest.mark.parametrize("is_owner", [True, False])
    @pytest.mark.parametrize("endpoint", ["deposition_list", "deposition", "dataset_list", "dataset", "job_status"])
    def test_general_payloads_exclude_raw_logs(self, auth_client, is_owner, endpoint):
        from depositions.models import Dataset, DatasetJob

        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        raw_log = "private cluster failure /srv/user-data/private-run"
        DatasetJob.objects.create(dataset=Dataset.objects.get(pk=ds["id"]), state="failed", log_excerpt=raw_log)
        if not is_owner:
            other = User.objects.create_user(username="viewer@example.com", password="pw")
            auth_client.force_login(other)
        endpoints = {
            "deposition_list": DEPOSITIONS,
            "deposition": f"{DEPOSITIONS}{dep['id']}/",
            "dataset_list": DATASETS,
            "dataset": f"{DATASETS}{ds['id']}/",
            "job_status": f"{DATASETS}{ds['id']}/job-status/",
        }
        response = auth_client.get(endpoints[endpoint])
        assert response.status_code == 200, response.content
        payload = json.dumps(response.json())
        assert "log_excerpt" not in payload
        assert raw_log not in payload

    @pytest.mark.parametrize("phase", ["prep", "push"])
    def test_saved_failure_logs_visible_to_any_user(self, auth_client, phase):
        from depositions.models import Dataset, DatasetJob

        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        DatasetJob.objects.create(
            dataset=Dataset.objects.get(pk=ds["id"]),
            state="failed",
            prep_slurm_job_id="123",
            push_slurm_job_id="456" if phase == "push" else "",
            cluster_id="cluster-a",
            log_excerpt="private failure tail",
        )
        url = f"{DATASETS}{ds['id']}/logs/?phase={phase}"
        other = User.objects.create_user(username="viewer@example.com", password="pw")
        auth_client.force_login(other)
        with mock.patch(
            "depositions.services.logs.clusterio.get_auth_service_user", side_effect=RuntimeError("offline")
        ):
            response = auth_client.get(url)
        assert response.status_code == 200
        assert response.json()["logs"] == "private failure tail"  # any user now sees the saved tail


@pytest.mark.django_db
class TestConfigYamlEndpoint:
    """GET .../config.yaml/ streams the built dataprep config as a download."""

    SERVICE = "depositions.services.submit.preview_config_yaml"

    def _owned_dataset(self, client):
        dep = _make_deposition(client)
        return _make_dataset(client, dep["id"])

    def test_downloads_yaml(self, auth_client):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, return_value="output_dir: /x\n"):
            r = auth_client.get(f"{DATASETS}{ds['id']}/config.yaml/")
        assert r.status_code == 200, r.content
        assert r["Content-Type"] == "application/x-yaml"
        assert r["Content-Disposition"] == 'attachment; filename="dataprep_config.yaml"'
        assert r.content == b"output_dir: /x\n"

    def test_accepts_the_advertised_yaml_media_type(self, auth_client):
        # The YAML type must not 406.
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, return_value="output_dir: /x\n"):
            r = auth_client.get(f"{DATASETS}{ds['id']}/config.yaml/", HTTP_ACCEPT="application/x-yaml")
        assert r.status_code == 200, r.content
        assert r["Content-Type"] == "application/x-yaml"
        assert r.content == b"output_dir: /x\n"

    def test_validation_error_maps_to_400(self, auth_client):
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=SubmissionValidationError("Reserve the deposition_id first.")):
            r = auth_client.get(f"{DATASETS}{ds['id']}/config.yaml/")
        assert r.status_code == 400
        assert r.json() == {"detail": "Reserve the deposition_id first."}

    def test_path_resolution_error_maps_to_502_not_500(self, auth_client):
        # A missing PathType / unresolved placeholder must not surface as a 500.
        ds = self._owned_dataset(auth_client)
        with mock.patch(self.SERVICE, side_effect=RuntimeError("no deposition_staging PathType")):
            r = auth_client.get(f"{DATASETS}{ds['id']}/config.yaml/")
        assert r.status_code == 502
        assert r.json() == {"detail": "Couldn't build the config. Please try again."}


@pytest.mark.django_db
class TestResetPreparationEndpoint:
    def test_reset_and_payload(self, auth_client):
        from depositions.models import DatasetJob

        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        job = DatasetJob.objects.create(
            dataset_id=ds["id"],
            state="prep_completed",
            prep_slurm_job_id="42",
            validation={"status": "failed", "attempt": "42", "warnings": [], "blocking_issues": [{"message": "fix"}]},
        )
        before = auth_client.get(f"{DATASETS}{ds['id']}/job-status/").json()
        assert before["validation"]["status"] == "failed"
        response = auth_client.post(f"{DATASETS}{ds['id']}/reset-preparation/")
        assert response.status_code == 200
        assert response.json()["state"] == "pending"
        assert response.json()["validation"] is None  # null means not_run to the UI
        job.refresh_from_db()
        assert job.dataset.status == "draft"

    def test_missing_job_returns_public_error(self, auth_client):
        ds = _make_dataset(auth_client, _make_deposition(auth_client)["id"])
        response = auth_client.post(f"{DATASETS}{ds['id']}/reset-preparation/")
        assert response.status_code == 400
        assert response.json() == {"detail": "This dataset hasn't been prepared yet."}

    def test_any_user_can_reset(self, auth_client):
        from depositions.models import DatasetJob

        dep = _make_deposition(auth_client)
        ds = _make_dataset(auth_client, dep["id"])
        DatasetJob.objects.create(dataset_id=ds["id"], state="prep_completed", prep_slurm_job_id="42")
        client = APIClient()
        client.force_login(User.objects.create_user(username="reset-other", password="pw"))
        response = client.post(f"{DATASETS}{ds['id']}/reset-preparation/")
        assert response.status_code == 200, response.content
        assert response.json()["state"] == "pending"


@pytest.mark.django_db
@pytest.mark.parametrize("endpoint", ["deposition", "dataset_list", "dataset", "job_status"])
def test_validation_diagnostics_visible_to_any_user(auth_client, endpoint):
    from depositions.models import DatasetJob

    dep = _make_deposition(auth_client)
    ds = _make_dataset(auth_client, dep["id"])
    warning = "WARNING private diagnostic /srv/private/warning"
    issue = "ERROR private diagnostic /srv/private/failure"
    path = "/private/source/path"
    DatasetJob.objects.create(
        dataset_id=ds["id"],
        state="prep_completed",
        prep_slurm_job_id="42",
        validation={
            "status": "failed",
            "attempt": "42",
            "duration_seconds": 12,
            "warnings": [{"message": warning, "path": path}],
            "blocking_issues": [{"message": issue, "path": path}],
        },
    )
    # Diagnostics are no longer owner-gated
    auth_client.force_login(User.objects.create_user(username="diagnostic-viewer", password="pw"))
    endpoints = {
        "deposition": f"{DEPOSITIONS}{dep['id']}/",
        "dataset_list": DATASETS,
        "dataset": f"{DATASETS}{ds['id']}/",
        "job_status": f"{DATASETS}{ds['id']}/job-status/",
    }
    response = auth_client.get(endpoints[endpoint])
    assert response.status_code == 200
    payload = json.dumps(response.json())
    for raw in (warning, issue, path):
        assert raw in payload
    if endpoint == "job_status":
        validation = response.json()["validation"]
        assert validation["status"] == "failed" and validation["attempt"] == "42"
        assert validation["duration_seconds"] == 12
        assert len(validation["warnings"]) == len(validation["blocking_issues"]) == 1


@pytest.mark.django_db
class TestMetadataLock:
    @pytest.mark.parametrize(
        "state",
        ["prep_running", "prep_completed", "failed", "completed"],
    )
    @pytest.mark.parametrize(
        "target", ["dataset", "deposition", "session", "subset", "autofill", "delete_dataset", "delete_deposition"]
    )
    def test_rejects_writes_without_mutating_staged_metadata(self, auth_client, owned_session, state, target):
        from depositions.models import DatasetJob, DepositionAnnotation

        session = owned_session
        dataset = session.dataset
        deposition = dataset.deposition
        annotation = DepositionAnnotation.objects.create(session=session, copick_kind="picks", copick_ref="keep")
        DatasetJob.objects.create(dataset=dataset, state=state)
        if target == "dataset":
            response = auth_client.patch(
                f"{DATASETS}{dataset.pk}/",
                {"title": "changed", "sessions": [], "funding": [], "sample": {"organism_name": "changed"}},
                format="json",
            )
        elif target == "deposition":
            response = auth_client.patch(f"{DEPOSITIONS}{deposition.pk}/", {"title": "changed"}, format="json")
        elif target == "session":
            response = auth_client.patch(
                f"{SESSIONS}{session.pk}/", {"aretomo_run_name": "changed", "annotations": []}, format="json"
            )
        elif target == "subset":
            response = auth_client.post(
                f"{SESSIONS}{session.pk}/subset-csv/",
                {"file": SimpleUploadedFile("subset.csv", b"name\nchanged\n")},
                format="multipart",
            )
        elif target == "autofill":
            with mock.patch("depositions.services.autofill.run_autofill_init") as autofill:
                response = auth_client.post(f"{SESSIONS}{session.pk}/auto-fill/")
                autofill.assert_not_called()
        else:
            endpoint, pk = (DATASETS, dataset.pk) if target == "delete_dataset" else (DEPOSITIONS, deposition.pk)
            response = auth_client.delete(f"{endpoint}{pk}/")
        assert response.status_code == 409, response.content
        detail = response.json()["detail"]
        if target.startswith("delete_"):
            assert detail.startswith("Deletion is locked.")
            assert "before deleting" in detail
            assert "Edit metadata" not in detail
        else:
            assert "Edit metadata" in detail
        dataset.refresh_from_db()
        session.refresh_from_db()
        deposition.refresh_from_db()
        assert dataset.title == "DS" and dataset.sample_id is None
        assert deposition.title == "Dep"
        assert session.aretomo_run_name == "" and session.subset_selection is None
        assert DepositionAnnotation.objects.filter(pk=annotation.pk).exists()

    @pytest.mark.parametrize("state", ["prep_completed", "failed"])
    def test_reset_is_required_before_dataset_and_annotation_edits(self, auth_client, owned_session, state):
        from depositions.models import DatasetJob

        dataset = owned_session.dataset
        job = DatasetJob.objects.create(
            dataset=dataset,
            state=state,
            prep_slurm_job_id="42",
            validation={"status": "passed", "attempt": "42", "warnings": [], "blocking_issues": []},
        )
        response = auth_client.post(f"{DATASETS}{dataset.pk}/reset-preparation/")
        assert response.status_code == 200, response.content
        assert auth_client.patch(f"{DATASETS}{dataset.pk}/", {"title": "fixed"}, format="json").status_code == 200
        assert (
            auth_client.patch(
                f"{SESSIONS}{owned_session.pk}/",
                {"annotations": [{"copick_kind": "picks", "copick_ref": "new"}]},
                format="json",
            ).status_code
            == 200
        )
        job.refresh_from_db()
        assert job.state == "pending" and job.validation is None
        assert owned_session.annotations.get().copick_ref == "new"

    def test_shared_deposition_metadata_stays_locked_until_all_attempts_are_reset(self, auth_client, owned_session):
        from depositions.models import Dataset, DatasetJob

        dataset = owned_session.dataset
        DatasetJob.objects.create(dataset=dataset, state="prep_completed")
        sibling = Dataset.objects.create(deposition=dataset.deposition, title="sibling")
        DatasetJob.objects.create(dataset=sibling, state="prep_completed")
        assert auth_client.post(f"{DATASETS}{dataset.pk}/reset-preparation/").status_code == 200
        endpoint = f"{DEPOSITIONS}{dataset.deposition_id}/"
        assert auth_client.patch(endpoint, {"title": "changed"}, format="json").status_code == 409
        assert auth_client.post(f"{DATASETS}{sibling.pk}/reset-preparation/").status_code == 200
        assert auth_client.patch(endpoint, {"title": "changed"}, format="json").status_code == 200

    def test_autofill_rechecks_lock_after_cluster_work(self, auth_client, owned_session):
        from stores.models import Cluster

        from depositions.models import DatasetJob

        session = owned_session
        session.aretomo_run_name = "run1"
        session.save()
        Cluster.objects.create(cluster_id="lock-test", name="Lock test", is_active=True)

        def finish_after_prep_starts(*args):
            DatasetJob.objects.create(dataset=session.dataset, state="prep_submitted")
            return {"filled": True, "session": {}}

        with (
            mock.patch("depositions.services.autofill.deposition_cluster_id", return_value="lock-test"),
            mock.patch("depositions.services.autofill.resolve_review_path", return_value="/tmp/run"),
            mock.patch("depositions.services.autofill.run_autofill_init", side_effect=finish_after_prep_starts),
        ):
            response = auth_client.post(f"{SESSIONS}{session.pk}/auto-fill/")
        assert response.status_code == 409
        session.refresh_from_db()
        assert session.last_autofill_at is None


@pytest.mark.django_db
def test_dataset_response_reports_preparation_issues_without_preventing_draft_saves(auth_client):
    deposition = _make_deposition(auth_client)
    author = Person.objects.create(given_name="Test", family_name="Author")
    dataset = _make_dataset(auth_client, deposition["id"])
    assert "Dataset description is required." in dataset["metadata_issues"]
    response = auth_client.patch(
        f"{DATASETS}{dataset['id']}/",
        {
            "description": "Reviewed description",
            "sample": {"sample_type": "in_vitro"},
            "is_authors_same_as_deposition": False,
            "authors_json": [{"author_id": author.pk, "is_primary": True, "is_corresponding": True}],
        },
        format="json",
    )
    assert response.status_code == 200, response.content
    assert response.json()["metadata_issues"] == []
    # A partial optional term remains saveable, with the same requirement used by submit.
    response = auth_client.patch(f"{DATASETS}{dataset['id']}/", {"assay_label": "Microscopy"}, format="json")
    assert response.status_code == 200
    assert response.json()["metadata_issues"] == ["Assay needs both a name and an ontology ID."]


@pytest.mark.django_db
def test_dataset_exposes_ontology_patterns_used_by_its_validators(auth_client, owned_session):
    url = f"{DATASETS}{owned_session.dataset_id}/"
    response = auth_client.get(url)
    assert response.status_code == 200
    rules = response.json()["ontology_patterns"]
    fields = {**SAMPLE_ONTOLOGY_VALIDATORS, "assay_ontology_id": ASSAY_ONTOLOGY_VALIDATOR}
    assert set(rules["fields"]) == set(fields)
    assert set(rules["annotation_objects"]) == {"GO", "UBERON", "CHEBI", "UniProtKB", "CDPO", "EMDB", "PDB"}
    for name, rule in rules["fields"].items():
        fields[name](rule["example"])
        assert re.search(rule["pattern"], rule["example"])
        assert not re.search(rule["pattern"], f"prefix-{rule['example']}")
        assert not re.search(rule["pattern"], f"{rule['example']}\n")
    for rule in rules["annotation_objects"].values():
        ANNOTATION_OBJECT_VALIDATOR(rule["example"])
        assert re.search(rule["pattern"], rule["example"])
        assert not re.search(rule["pattern"], f"prefix-{rule['example']}")
        assert not re.search(rule["pattern"], f"{rule['example']}\n")


@pytest.mark.django_db
def test_dataset_responses_advertise_the_rules_used_for_sample_validation(auth_client, owned_session):
    from cryo_grids.models import SAMPLE_TYPE_CHOICES

    url = f"{DATASETS}{owned_session.dataset_id}/"
    response = auth_client.get(url)
    assert response.status_code == 200
    requirements = response.json()["sample_type_requirements"]
    assert set(requirements) == set(dict(SAMPLE_TYPE_CHOICES))
    assert requirements["in_vitro"] == {"organism_required": False, "required_bio_field": None}
    assert requirements["cell_line"] == {"organism_required": True, "required_bio_field": "cell_strain"}

    response = auth_client.patch(url, {"sample": {"sample_type": "cell_line"}}, format="json")
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["sample_type_requirements"] == requirements
    assert "Organism name and a positive NCBI Taxonomy ID are required." in data["metadata_issues"]
    assert "Cell strain needs both a name and an ontology ID." in data["metadata_issues"]
