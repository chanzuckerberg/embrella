"""OpenAPI schemas for deposition responses that differ from the model serializers."""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema_field, extend_schema_serializer, inline_serializer
from rest_framework import serializers

from .models import DatasetJob
from .serializers import SubmissionDepositionSerializer

DETAIL = inline_serializer(name="DepositionActionDetail", fields={"detail": serializers.CharField()})
METADATA_LOCKED = OpenApiResponse(DETAIL, description="The dataset metadata is locked.")
UPSTREAM_FAILURE = OpenApiResponse(DETAIL, description="The upstream operation could not be completed.")


@extend_schema_serializer(many=False)
class DepositionSubmissionListSerializer(serializers.Serializer):
    submissions = SubmissionDepositionSerializer(many=True)
    total_count = serializers.IntegerField()


SUBMISSION_COUNTS = inline_serializer(
    name="DepositionSubmissionCounts",
    fields={
        "all": serializers.IntegerField(),
        "by_status": serializers.DictField(child=serializers.IntegerField()),
        "deposition_count": serializers.IntegerField(),
    },
)
JOB_ACCEPTED = inline_serializer(
    name="DepositionJobAccepted",
    fields={
        "state": serializers.ChoiceField(choices=DatasetJob.STATE_CHOICES),
        "dataset_status": serializers.ChoiceField(choices=sorted(set(DatasetJob.DATASET_STATUS.values()))),
    },
)
CANCEL_UPLOAD = inline_serializer(
    name="DepositionCancelUpload",
    fields={"job_id": serializers.CharField(help_text="The active upload's SLURM job ID.")},
)
JOB_LOG = inline_serializer(
    name="DepositionJobLog",
    fields={
        "logs": serializers.CharField(allow_blank=True),
        "state": serializers.ChoiceField(choices=DatasetJob.STATE_CHOICES, allow_null=True),
        "source": serializers.ChoiceField(choices=("none", "stored", "unavailable", "live")),
        "phase": serializers.ChoiceField(choices=("prep", "push"), required=False),
        "job_id": serializers.CharField(required=False),
    },
)


@extend_schema_field(OpenApiTypes.BINARY)
class _UploadFileField(serializers.FileField):
    """A FileField that serializes as `format: binary` (an upload) rather than the default `uri`."""


class SubsetUploadSerializer(serializers.Serializer):
    # A serializer (vs a raw dict schema) makes drf-spectacular mark the whole requestBody required.
    file = _UploadFileField(help_text="A .csv or .json file.")


SUBSET_SELECTION = inline_serializer(
    name="DepositionSubsetSelection",
    fields={"subset_selection": serializers.JSONField(allow_null=True), "subset_filename": serializers.CharField()},
)
