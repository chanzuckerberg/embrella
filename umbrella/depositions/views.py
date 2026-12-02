import csv
import io
import json
import logging
import os
import time

from django.db import transaction
from django.db.models import CharField, Count, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Cast, Concat
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from stores.models import Cluster, resolve_review_path
from umbrella.table_api import EntityTablePagination, TableQueryFilter, parse_table_query

from . import schemas
from .models import (
    Dataset,
    DatasetJob,
    Deposition,
    DepositionSession,
    TiltseriesMetadata,
    TomogramMetadata,
)
from .serializers import (
    DatasetJobSerializer,
    DatasetSerializer,
    DepositionSerializer,
    DepositionSessionSerializer,
    SubmissionDepositionSerializer,
)
from .services import get_reservation_service
from .services.autofill import (
    map_session_plan_to_instrument_metadata,
    map_session_to_metadata,
    run_autofill_init,
)
from .services.cluster import deposition_cluster_id
from .services.exceptions import SubmissionValidationError
from .services.metadata import metadata_edit
from .validators import ensure_safe_run_name

logger = logging.getLogger(__name__)

# Wizard autosaves via PATCH only — no PUT full-replace.
HTTP_METHODS_NO_PUT = ["get", "post", "patch", "delete", "head", "options"]


class ConfigYamlRenderer(BaseRenderer):
    """Lets content negotiation accept `application/x-yaml` (the config download's advertised type);
    the action writes the YAML body itself, so this only renders the JSON error responses."""

    media_type = "application/x-yaml"
    format = "yaml"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return JSONRenderer().render(data)


def _reserve_id(reserve_fn, label):
    """Reserve an ID, or log and return None so a transient outage leaves a re-reservable draft."""
    try:
        return reserve_fn()
    except Exception:
        logger.exception("Failed to reserve %s id; saving draft without one", label)
        return None


def _claim_id(model, pk, id_field, reserve_fn):
    """Lock the row and recheck before reserving, so concurrent retries can't both allocate and an
    id already committed survives a later failure. An already-filled id is left untouched."""
    with transaction.atomic():
        obj = model.objects.select_for_update().get(pk=pk)
        if getattr(obj, id_field) is not None:
            return
        setattr(obj, id_field, reserve_fn())
        obj.save(update_fields=[id_field])


class MetadataLockedMixin:
    def perform_update(self, serializer):
        with metadata_edit(serializer.instance):
            serializer.instance.refresh_from_db()
            serializer.save()

    def perform_destroy(self, instance):
        with metadata_edit(instance, deleting=True):
            instance.delete()


@extend_schema_view(
    list=extend_schema(
        summary="List draft and submitted depositions",
        parameters=[OpenApiParameter("scope", str, enum=["mine"], description="Return only your depositions.")],
        responses=schemas.DepositionSubmissionListSerializer,
    ),
    create=extend_schema(
        summary="Create a deposition",
        description="Creates a deposition draft. `deposition_id` is reserved server-side; "
        "`submitter_user` is set from the request — don't send them.",
        examples=[
            OpenApiExample(
                "New deposition",
                request_only=True,
                value={
                    "title": "In situ cryo-ET of bacterial cells",
                    "description": "Tomograms of whole cells imaged by cryo-ET.",
                    "deposition_publications": "https://doi.org/10.1234/example",
                    "related_database_entries": "EMPIAR-12345, EMD-67890",
                    "authors_json": [
                        {"author_id": 1, "author_list_order": 1, "is_primary": True, "is_corresponding": True},
                        {"author_id": 2, "author_list_order": 2, "is_primary": False, "is_corresponding": False},
                    ],
                    "release_date": "2026-12-01",
                },
            )
        ],
    ),
    partial_update=extend_schema(
        summary="Update a deposition",
        examples=[
            OpenApiExample(
                "Patch fields",
                request_only=True,
                value={"description": "Updated description.", "release_date": "2027-01-15"},
            )
        ],
    ),
)
class DepositionViewSet(MetadataLockedMixin, viewsets.ModelViewSet):
    """Container CRUD; list nests datasets (My Submissions)."""

    permission_classes = [IsAuthenticated]
    http_method_names = HTTP_METHODS_NO_PUT
    serializer_class = DepositionSerializer
    queryset = Deposition.objects.all().prefetch_related(
        "datasets", "datasets__funding", "datasets__sessions", "datasets__job"
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("scope") == "mine":
            qs = qs.filter(submitter_user=self.request.user)
        if self.action == "retrieve":
            qs = qs.prefetch_related("datasets__sessions__annotations__method_links")
        return qs

    def perform_create(self, serializer):
        deposition_id = _reserve_id(get_reservation_service().reserve_new_deposition, "deposition")
        serializer.save(submitter_user=self.request.user, deposition_id=deposition_id)

    @extend_schema(
        summary="Start a deposition and its first dataset",
        description="Creates both drafts together and returns the dataset. Reserved IDs may be blank after a "
        "reservation failure. Use the reserve-ids action to retry.",
        request=None,
        responses={201: DatasetSerializer},
    )
    @action(detail=False, methods=["post"])
    def start(self, request):
        """Create a deposition and its first dataset together, so a failed dataset can't orphan the deposition."""
        service = get_reservation_service()  # fail loud on misconfig before creating anything
        with transaction.atomic():
            deposition = Deposition.objects.create(submitter_user=request.user)
            dataset = Dataset.objects.create(deposition=deposition)
        # Reserve after the rows exist, so a rolled-back create never consumes an id. A reservation
        # outage just leaves a recoverable draft the user can Reserve ID on.
        try:
            _claim_id(Deposition, deposition.pk, "deposition_id", service.reserve_new_deposition)
            _claim_id(Dataset, dataset.pk, "dataset_id", service.reserve_new_dataset)
        except Exception:
            logger.exception(
                "Reservation failed while starting draft %s; it can be recovered via Reserve ID", dataset.pk
            )
        dataset = Dataset.objects.select_related("deposition").get(pk=dataset.pk)
        serializer = DatasetSerializer(dataset, context=self.get_serializer_context())
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def list(self, request, *args, **kwargs):
        # Lean list rows; prefetch sessions/annotations to avoid N+1.
        queryset = self.filter_queryset(self.get_queryset()).prefetch_related(
            "datasets__job",  # Dataset.status derives from it
            "datasets__sessions__msi_session",
            "datasets__sessions__annotations",
            "datasets__sessions__tiltseries_metadata",
            "datasets__sessions__tomogram_metadata",
        )
        serializer = SubmissionDepositionSerializer(queryset, many=True, context=self.get_serializer_context())
        return Response({"submissions": serializer.data, "total_count": queryset.count()})


_DATASET_ROW_PREFETCHES = (
    "sessions__msi_session",
    "sessions__annotations",
    "sessions__tiltseries_metadata",
    "sessions__tomogram_metadata",
)
SUBMISSION_STATUSES = sorted(set(DatasetJob.DATASET_STATUS.values()))
# IDs are shown as "cdp-123" / "ds-45" but stored as bare numbers, so search the displayed form.
_DEP_ID_TEXT = Concat(Value("cdp-"), Cast("deposition__deposition_id", output_field=CharField()))
_DS_ID_TEXT = Concat(Value("ds-"), Cast("dataset_id", output_field=CharField()))
# Which dataset field each sort option uses; asc/desc comes from the table.
_SORT_FIELD = {"updated": "updated_at", "datasetId": "dataset_id"}


def _status_q(statuses):
    """A dataset with no job yet counts as a draft."""
    states = [state for state, status in DatasetJob.DATASET_STATUS.items() if status in statuses]
    q = Q()
    if states:
        q |= Q(job__state__in=states)
    if "draft" in statuses:
        q |= Q(job__isnull=True)
    return q


def _search_q(terms):
    """Match a dataset by its own fields or its deposition's. If the deposition matches, all its datasets show."""
    q = Q()
    for term in terms:
        q &= (
            Q(ds_id_text__icontains=term)
            | Q(title__icontains=term)
            | Q(sessions__msi_session__name__icontains=term)
            | Q(dep_id_text__icontains=term)
            | Q(deposition__title__icontains=term)
        )
    return q


@extend_schema_view(
    list=extend_schema(
        summary="List submissions (depositions with nested datasets)",
        description="Paginated table with one row per deposition. `q` filter categories — "
        "`scope`: `mine`; `status`: `draft`, `syncing`, `pushed`, `failed`.",
    ),
)
class SubmissionsViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Submissions list: one row per deposition, with its datasets inside."""

    permission_classes = [IsAuthenticated]
    serializer_class = SubmissionDepositionSerializer
    pagination_class = EntityTablePagination
    filter_backends = [TableQueryFilter]

    # Filtering happens in get_queryset; the filter backend only handles ordering.
    table_sort_fields = dict.fromkeys(_SORT_FIELD, "group_sort")
    table_default_sort = ("updated", False)  # most recently updated first

    def _scoped(self):
        qs = Deposition.objects.all()
        # "Only Mine" comes in through the q param like any other filter.
        if "mine" in parse_table_query(self.request).filters.get("scope", []):
            qs = qs.filter(submitter_user=self.request.user)
        return qs

    def get_queryset(self):
        table_query = parse_table_query(self.request)
        visible = Dataset.objects.filter(deposition__in=self._scoped()).annotate(
            ds_id_text=_DS_ID_TEXT, dep_id_text=_DEP_ID_TEXT
        )
        if table_query.filters.get("status"):
            visible = visible.filter(_status_q(table_query.filters["status"]))
        if table_query.search:
            visible = visible.filter(_search_q(table_query.search)).distinct()

        # A deposition sorts by its first matching dataset; datasets inside use the same order.
        field = _SORT_FIELD.get(table_query.sort, "updated_at")
        asc = table_query.asc if table_query.asc is not None else False
        order = field if asc else f"-{field}"
        rows = visible.select_related("job").prefetch_related(*_DATASET_ROW_PREFETCHES).order_by(order, "-id")
        group_sort = Subquery(visible.filter(deposition=OuterRef("pk")).order_by(order).values(field)[:1])
        return (
            self._scoped()
            .filter(pk__in=visible.values("deposition_id"))  # only depositions with a visible dataset
            .prefetch_related(Prefetch("datasets", queryset=rows, to_attr="table_datasets"))
            .annotate(group_sort=group_sort)
        )

    @extend_schema(
        summary="Submissions status counts",
        parameters=[
            OpenApiParameter(
                "q", str, description='Use `[{"category":"scope","value":["mine"]}]` to count only your depositions.'
            )
        ],
        description="Counts datasets by status across the selected scope. Search and status filters are ignored.",
        responses=schemas.SUBMISSION_COUNTS,
    )
    @action(detail=False, methods=["get"])
    def counts(self, request):
        """Status counts for the headline and tabs. Ignores search and the active tab."""
        by_status = dict.fromkeys(SUBMISSION_STATUSES, 0)
        rows = Dataset.objects.filter(deposition__in=self._scoped()).values("job__state").annotate(n=Count("id"))
        for row in rows:
            by_status[DatasetJob.DATASET_STATUS.get(row["job__state"], "draft")] += row["n"]  # no job -> draft
        return Response(
            {
                "all": sum(by_status.values()),
                "by_status": by_status,
                "deposition_count": self._scoped().filter(datasets__isnull=False).distinct().count(),
            }
        )


@extend_schema_view(
    list=extend_schema(
        summary="List datasets",
        parameters=[OpenApiParameter("deposition", int, description="Filter by the parent deposition's internal ID.")],
    ),
    create=extend_schema(
        summary="Create a dataset",
        description="Create a dataset under a deposition. Pass the deposition's `id` (from its "
        "create response) as `deposition` — not the `deposition_id`. `dataset_id` "
        "and `status` are set for you.",
        examples=[
            OpenApiExample(
                "New dataset",
                request_only=True,
                value={
                    "deposition": 1,
                    "title": "Dataset 1 — strain ABC",
                    "description": "Single-axis tilt series, 3.0 A/px.",
                    "sample_preparation": "Plunge-frozen on Quantifoil grids.",
                    "grid_preparation": "Glow-discharged 30 s.",
                    "assay_label": "cryo-electron tomography",
                    "assay_ontology_id": "EFO:0010961",
                },
            )
        ],
    ),
    partial_update=extend_schema(
        summary="Update a dataset (fields + nested funding / sessions)",
        description="Nested `funding` is FULL-REPLACE: any row omitted from the array is deleted. "
        "Nested `sessions` is additive — entries are added or updated by `msi_session` and omitted "
        "sessions are left intact; remove one with DELETE /sessions/<id>. Each session entry must "
        "include `msi_session` (the MsiSession's id).",
        examples=[
            OpenApiExample(
                "Patch with funding + sessions",
                request_only=True,
                value={
                    "description": "Updated experimental notes.",
                    "funding": [
                        {"funding_agency_name": "Chan Zuckerberg Initiative", "grant_id": "CZI-2026-001"},
                        {"funding_agency_name": "NIH", "grant_id": "R01-GM-123456"},
                    ],
                    "sessions": [
                        {
                            "msi_session": 42,
                            "aretomo_run_name": "run001",
                            "denoise_run_name": "",
                            "selected_copick_runs": [],
                        },
                    ],
                },
            )
        ],
    ),
)
class DatasetViewSet(MetadataLockedMixin, viewsets.ModelViewSet):
    """Submit-unit CRUD + per-dataset actions."""

    permission_classes = [IsAuthenticated]
    http_method_names = HTTP_METHODS_NO_PUT
    serializer_class = DatasetSerializer
    queryset = Dataset.objects.select_related("deposition", "job", "sample")

    def get_queryset(self):
        qs = super().get_queryset()
        deposition_id = self.request.query_params.get("deposition")
        if deposition_id:
            qs = qs.filter(deposition_id=deposition_id)
        if self.action in {"list", "retrieve"}:
            qs = qs.prefetch_related(*self.serializer_class.response_prefetches)
        return qs

    def perform_create(self, serializer):
        # Any authenticated user may add datasets to any deposition.
        dataset_id = _reserve_id(get_reservation_service().reserve_new_dataset, "dataset")
        serializer.save(dataset_id=dataset_id)

    @extend_schema(
        summary="Retry reservation of missing deposition or dataset IDs",
        request=None,
        responses={200: DatasetSerializer, 502: schemas.UPSTREAM_FAILURE},
    )
    @action(detail=True, methods=["post"], url_path="reserve-ids")
    def reserve_ids(self, request, pk=None):
        """Backfill IDs a failed reservation left blank, so a stranded draft can be submitted."""
        dataset = self.get_object()
        service = get_reservation_service()
        try:
            # Claim each missing id under a row lock; a concurrent retry can't double-allocate.
            _claim_id(Deposition, dataset.deposition_id, "deposition_id", service.reserve_new_deposition)
            _claim_id(Dataset, dataset.pk, "dataset_id", service.reserve_new_dataset)
        except Exception:
            logger.exception("Re-reservation failed for dataset %s", pk)
            return Response(
                {"detail": "Couldn't reach the reservation service. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        serializer = self.get_serializer(self.get_queryset().get(pk=dataset.pk))
        return Response(serializer.data)

    @extend_schema(
        summary="Start dataset preparation",
        description="Queues cluster sync and pre-flight validation. Poll job-status for progress.",
        request=None,
        responses={202: schemas.JOB_ACCEPTED, 400: schemas.DETAIL, 502: schemas.UPSTREAM_FAILURE},
    )
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        from .services.submit import submit_dataset_prep

        dataset = self.get_object()
        try:
            job = submit_dataset_prep(dataset)
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("Dataset %s prep submit failed to reach the cluster", pk)
            return Response(
                {"detail": "Couldn't reach the cluster to submit. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(
            {"state": job.state, "dataset_status": job.dataset_status},
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        summary="Start upload to S3",
        description="Queues upload after preparation and pre-flight validation have passed.",
        request=None,
        responses={202: schemas.JOB_ACCEPTED, 400: schemas.DETAIL, 502: schemas.UPSTREAM_FAILURE},
    )
    @action(detail=True, methods=["post"])
    def push(self, request, pk=None):
        from .services.submit import submit_dataset_push

        dataset = self.get_object()
        try:
            job = submit_dataset_push(dataset)
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("Dataset %s push failed to reach the cluster", pk)
            return Response(
                {"detail": "Couldn't reach the cluster to push. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(
            {"state": job.state, "dataset_status": job.dataset_status},
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        summary="Reset preparation to allow metadata editing",
        request=None,
        responses={200: DatasetJobSerializer, 400: schemas.DETAIL},
    )
    @action(detail=True, methods=["post"], url_path="reset-preparation")
    def reset_preparation(self, request, pk=None):
        from .services.submission import reset_preparation

        try:
            job = reset_preparation(self.get_object())
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)
        return Response(DatasetJobSerializer(job, context=self.get_serializer_context()).data)

    @extend_schema(
        summary="Request cancellation of an active upload",
        description="Poll job-status to confirm cancellation. The job must still match the supplied SLURM ID.",
        request=schemas.CANCEL_UPLOAD,
        responses={202: schemas.DETAIL, 400: schemas.DETAIL, 502: schemas.UPSTREAM_FAILURE},
    )
    @action(detail=True, methods=["post"], url_path="cancel-upload")
    def cancel_upload(self, request, pk=None):
        from .services.submit import cancel_dataset_upload

        dataset = self.get_object()
        try:
            cancel_dataset_upload(dataset, request.data.get("job_id"))
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("Dataset %s upload cancellation failed", pk)
            return Response(
                {"detail": "Couldn't cancel the upload. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(
            {"detail": "Cancellation requested. Waiting for the cluster to confirm."},
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        summary="Get the dataset's current job status",
        responses={
            200: DatasetJobSerializer,
            404: OpenApiResponse(schemas.DETAIL, description="Unknown dataset or no job has been submitted."),
        },
    )
    @action(detail=True, methods=["get"], url_path="job-status")
    def job_status(self, request, pk=None):
        dataset = self.get_object()
        job = getattr(dataset, "job", None)
        if job is None:
            return Response({"detail": "This dataset hasn't been submitted yet."}, status=status.HTTP_404_NOT_FOUND)
        return Response(DatasetJobSerializer(job, context=self.get_serializer_context()).data)

    @extend_schema(
        summary="Get the preparation or upload log tail",
        description="Returns live or saved output for the selected phase. Defaults to the current attempt.",
        parameters=[
            OpenApiParameter(
                name="phase",
                type=str,
                enum=["prep", "push"],
                description="Read this phase instead of the current job attempt.",
            )
        ],
        responses={200: schemas.JOB_LOG, 400: schemas.DETAIL},
    )
    @action(detail=True, methods=["get"])
    def logs(self, request, pk=None):
        from .services.logs import fetch_job_logs

        dataset = self.get_object()
        phase = request.query_params.get("phase")
        if phase is not None and phase not in ("prep", "push"):
            return Response({"detail": "phase must be prep or push."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(fetch_job_logs(dataset, phase=phase))

    @extend_schema(
        summary="Download the dataset's preparation config",
        parameters=[
            OpenApiParameter(
                "Content-Disposition",
                str,
                location=OpenApiParameter.HEADER,
                response=[200],
                description='Attachment named "dataprep_config.yaml".',
            )
        ],
        responses={(200, "application/x-yaml"): OpenApiTypes.STR, 400: schemas.DETAIL, 502: schemas.UPSTREAM_FAILURE},
    )
    @action(detail=True, methods=["get"], url_path="config.yaml", renderer_classes=[JSONRenderer, ConfigYamlRenderer])
    def config_yaml(self, request, pk=None):
        from .services.submit import preview_config_yaml

        dataset = self.get_object()
        try:
            text = preview_config_yaml(dataset)
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            # Misconfigured paths (missing PathType, unresolved placeholder) shouldn't 500.
            logger.exception("Dataset %s config preview failed", pk)
            return Response(
                {"detail": "Couldn't build the config. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        response = HttpResponse(text, content_type="application/x-yaml")
        response["Content-Disposition"] = 'attachment; filename="dataprep_config.yaml"'
        return response


@extend_schema_view(
    partial_update=extend_schema(
        summary="Save a session (metadata + annotations)",
        description="Saves session metadata and copick annotations in one PATCH. `annotations` "
        "upsert by (copick_kind, copick_ref) and are full-replace — any omitted is "
        "removed. Each annotation's `method_links` are written inline (upsert by id).",
        examples=[
            OpenApiExample(
                "Save metadata + annotations",
                request_only=True,
                value={
                    "tiltseries_metadata": {
                        "acceleration_voltage": 300,
                        "pixel_spacing": 1.5,
                        "tilt_min": -60,
                        "tilt_max": 60,
                        "tilt_step": 3,
                    },
                    "tomogram_metadata": [
                        {
                            "flavor": "denoised",
                            "voxel_spacing": 7.84,
                            "reconstruction_method": "WBP",
                            "ctf_corrected": True,
                            "processing": "denoised",
                            "processing_software": "DenoisET",
                            "is_visualization_default": True,
                        },
                        {
                            "flavor": "filtered",
                            "voxel_spacing": 7.84,
                            "reconstruction_method": "WBP",
                            "ctf_corrected": True,
                            "processing": "filtered",
                            "is_visualization_default": False,
                        },
                    ],
                    "annotations": [
                        {
                            "copick_kind": "picks",
                            "copick_ref": "ribosome:alice/0",
                            "object_name": "ribosome",
                            "object_count": 1200,
                            "method_type": "automated",
                            "is_selected": True,
                            "method_links": [
                                {
                                    "link_type": "source_code",
                                    "link": "https://github.com/example/picking-model",
                                    "custom_name": "Picking model repo",
                                },
                            ],
                        },
                    ],
                },
            )
        ],
    ),
)
class DepositionSessionViewSet(
    MetadataLockedMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Session detail save and explicit remove (DELETE is lock-guarded)."""

    permission_classes = [IsAuthenticated]
    http_method_names = HTTP_METHODS_NO_PUT
    serializer_class = DepositionSessionSerializer
    queryset = DepositionSession.objects.all().select_related("dataset__deposition")

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "retrieve":
            qs = qs.prefetch_related("annotations__method_links")
        return qs

    @extend_schema(
        summary="Auto-fill metadata for the selected AreTomo run",
        request=None,
        responses={
            200: DepositionSessionSerializer,
            400: schemas.DETAIL,
            409: schemas.METADATA_LOCKED,
            502: schemas.UPSTREAM_FAILURE,
        },
    )
    @action(detail=True, methods=["post"], url_path="auto-fill")
    def auto_fill(self, request, pk=None):
        """Run `cryoetportalprep init` on the cluster and populate this session's metadata."""
        session = self.get_object()
        # Fail before cluster work; recheck under the write lock before saving its result.
        with metadata_edit(session):
            pass
        if not session.aretomo_run_name:
            return Response(
                {"detail": "Select an AreTomo run for this session before auto-filling."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        run_number = (
            session.aretomo_run_name if session.aretomo_run_name.startswith("run") else f"run{session.aretomo_run_name}"
        )
        try:
            ensure_safe_run_name(run_number)
        except SubmissionValidationError as error:
            return Response({"detail": error.public_message}, status=status.HTTP_400_BAD_REQUEST)

        msi_session = session.msi_session
        # Auto-fill runs cryoetportalprep, which lives on the deposition cluster, not where AreTomo ran.
        cluster_id = deposition_cluster_id()
        try:
            cluster = Cluster.objects.get(cluster_id=cluster_id, is_active=True)
        except Cluster.DoesNotExist:
            return Response(
                {"detail": f"Deposition cluster {cluster_id!r} isn't configured."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        aretomo3_dir = resolve_review_path(
            "proc_dir",
            cluster,
            msi_session=msi_session,
            proc_software="aretomo3",
            proc_run=run_number,
        )

        started = time.monotonic()
        result = run_autofill_init(cluster_id, aretomo3_dir, msi_session.name)
        if not result["filled"]:
            logger.warning(
                "auto-fill failed for session %s run %s on %s: %s",
                msi_session.name,
                run_number,
                cluster_id,
                result["reason"],
            )
            user_messages = {
                "ssh_disabled": "Auto-fill isn't available here.",
                "ssh_error": "Couldn't reach the cluster to auto-fill. Please try again.",
                "environment_unavailable": "Auto-fill is unavailable on this cluster.",
                "dataportal_env_unconfigured": "Auto-fill is unavailable on this cluster.",
            }
            user_message = user_messages.get(
                result["reason"],
                "Check the AreTomo run on the Sources step.",
            )
            return Response({"detail": user_message}, status=status.HTTP_502_BAD_GATEWAY)

        with metadata_edit(session):
            raw = result["session"]
            mapped = map_session_to_metadata(raw)
            TiltseriesMetadata.objects.update_or_create(
                session=session,
                defaults={
                    **mapped["tiltseries"],
                    **map_session_plan_to_instrument_metadata(
                        msi_session.session_plan,
                        phase_plate_used=msi_session.phase_plate_used,
                        energy_filter_used=msi_session.energy_filter_used,
                    ),
                    "autofill_metadata": raw,
                },
            )
            for tomo in mapped["tomograms"]:
                TomogramMetadata.objects.update_or_create(
                    session=session,
                    flavor=tomo["flavor"],
                    defaults={**tomo, "autofill_metadata": raw},
                )
            kept_flavors = {tomo["flavor"] for tomo in mapped["tomograms"]}
            session.tomogram_metadata.exclude(flavor__in=kept_flavors).delete()

            session.last_autofill_at = timezone.now()
            session.last_autofill_duration_seconds = round(time.monotonic() - started)
            session.save(update_fields=["last_autofill_at", "last_autofill_duration_seconds", "updated_at"])
        return Response(self.get_serializer(session).data)

    @extend_schema(
        summary="Upload a session subset selection",
        description="Accepts CSV or JSON in the multipart `file` field and returns the parsed selection and filename.",
        request=schemas.SubsetUploadSerializer,
        responses={200: schemas.SUBSET_SELECTION, 400: schemas.DETAIL, 409: schemas.METADATA_LOCKED},
    )
    @action(detail=True, methods=["post"], url_path="subset-csv")
    def subset_csv(self, request, pk=None):
        """Parse uploaded subset into session.subset_selection. Cluster files are written at submit."""
        session = self.get_object()
        upload = request.FILES.get("file")
        if upload is None:
            return Response(
                {"detail": "No file provided."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ext = os.path.splitext(upload.name)[1].lower()
        if ext not in (".json", ".csv"):
            return Response(
                {"detail": "Unsupported file type - upload a .json or .csv."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            raw = upload.read().decode("utf-8")
            selection = json.loads(raw) if ext == ".json" else list(csv.DictReader(io.StringIO(raw)))
        except (UnicodeDecodeError, json.JSONDecodeError, csv.Error) as exc:
            logger.warning("subset file parse failed: %s", exc)
            return Response(
                {"detail": "Could not parse the uploaded file - check its format."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with metadata_edit(session):
            session.subset_selection = selection
            session.subset_filename = upload.name
            session.subset_csv_path = ""
            session.save(update_fields=["subset_selection", "subset_filename", "subset_csv_path", "updated_at"])
        return Response({"subset_selection": selection, "subset_filename": upload.name})
