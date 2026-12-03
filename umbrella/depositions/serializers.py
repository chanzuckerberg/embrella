"""DRF serializers for the depositions submission.

Save model — shallow-nested autosave per wizard step:
  PATCH /depositions/[id]  -> deposition fields + authors_json
  PATCH /datasets/[id]     -> dataset fields + funding + session selection (nested, writable)
  PATCH /sessions/[id]     -> session + tiltseries/tomogram metadata + annotations (nested, writable;
                              annotations upserted by (copick_kind, copick_ref); each annotation's
                              method_links written inline, upserted by id)
"""

from cryo_grids.models import SAMPLE_TYPE_CHOICES, Sample
from django.db import transaction
from django.db.models import prefetch_related_objects
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import (
    Dataset,
    DatasetFunding,
    DatasetJob,
    Deposition,
    DepositionAnnotation,
    DepositionAnnotationMethodLink,
    DepositionSession,
    TiltseriesMetadata,
    TomogramMetadata,
)
from .services.autofill import TILTSERIES_PIPELINE_VALUES
from .services.dataset_metadata import build_dataset_metadata
from .services.exceptions import SubmissionValidationError
from .services.metadata_requirements import dataset_metadata_issues, sample_metadata_requirements
from .services.progress import serialize_progress, serialize_summary
from .validators import (
    ANNOTATION_OBJECT_VALIDATOR,
    ASSAY_ONTOLOGY_VALIDATOR,
    RUN_NAME_MESSAGE,
    RUN_NAME_VALIDATOR,
    SAFE_RUN_NAME_RE,
    SAMPLE_ONTOLOGY_VALIDATORS,
    ontology_patterns,
)


def validate_authors_json(value):
    """Store directory references and deposition-specific roles/order only."""
    if not isinstance(value, list):
        raise serializers.ValidationError("authors_json must be a list of author entries.")
    int_fields = ("author_list_order",)
    bool_fields = ("is_primary", "is_corresponding")
    allowed_fields = {"author_id", *int_fields, *bool_fields}
    for i, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise serializers.ValidationError(f"authors_json[{i}] must be an object.")
        if set(entry) - allowed_fields:
            raise serializers.ValidationError(
                f"authors_json[{i}] must use a people directory reference; "
                "only author_id, author_list_order, is_primary and is_corresponding are supported."
            )
        person_id = entry.get("author_id")
        if not isinstance(person_id, int) or isinstance(person_id, bool) or person_id <= 0:
            raise serializers.ValidationError(f"authors_json[{i}].author_id must be a positive integer.")
        for f in int_fields:
            v = entry.get(f)
            # bool is a subclass of int — reject True/False masquerading as a number.
            if v is not None and (not isinstance(v, int) or isinstance(v, bool)):
                raise serializers.ValidationError(f"authors_json[{i}].{f} must be an integer.")
        for f in bool_fields:
            if f in entry and not isinstance(entry[f], bool):
                raise serializers.ValidationError(f"authors_json[{i}].{f} must be a boolean.")
    return value


def validate_selected_copick_runs(value):
    """Shape-check selected_copick_runs: a list of unique, non-empty run-name strings."""
    if not isinstance(value, list):
        raise serializers.ValidationError("selected_copick_runs must be a list of run-name strings.")
    seen = set()
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise serializers.ValidationError(f"selected_copick_runs[{i}] must be a non-empty string (run name).")
        if not SAFE_RUN_NAME_RE.fullmatch(item):
            # These names land in cluster paths; reject anything that could traverse out of them.
            raise serializers.ValidationError(f"selected_copick_runs[{i}] '{item}': {RUN_NAME_MESSAGE}")
        if item in seen:
            raise serializers.ValidationError(f"Duplicate copick run '{item}' in selected_copick_runs.")
        seen.add(item)
    return value


class NestedMethodLinkSerializer(serializers.ModelSerializer):
    """Method links written inline under an annotation - the FK is set by the parent sync."""

    id = serializers.IntegerField(required=False)

    class Meta:
        model = DepositionAnnotationMethodLink
        fields = ["id", "link_type", "link", "custom_name"]


class DatasetFundingSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = DatasetFunding
        fields = ["id", "funding_agency_name", "grant_id"]


class TiltseriesMetadataSerializer(serializers.ModelSerializer):
    class Meta:
        model = TiltseriesMetadata
        exclude = ["session"]
        # autofill_metadata is produced only by the auto-fill action; keep clients from writing a
        # stale value back and silently re-marking the session auto-filled (#1267).
        read_only_fields = ["created_at", "updated_at", "autofill_metadata"]


class TomogramMetadataSerializer(serializers.ModelSerializer):
    class Meta:
        model = TomogramMetadata
        exclude = ["session"]
        read_only_fields = ["created_at", "updated_at", "autofill_metadata"]


class DepositionAnnotationSerializer(serializers.ModelSerializer):
    method_links = NestedMethodLinkSerializer(many=True, required=False)

    class Meta:
        model = DepositionAnnotation
        exclude = ["session"]
        read_only_fields = ["created_at", "updated_at"]
        extra_kwargs = {"object_id": {"validators": [ANNOTATION_OBJECT_VALIDATOR]}}


class ProgressCountsSerializer(serializers.Serializer):
    done = serializers.IntegerField()
    total = serializers.IntegerField(allow_null=True)
    estimated = serializers.BooleanField(required=False)


class SyncChecklistItemSerializer(serializers.Serializer):
    label = serializers.CharField()
    done = serializers.IntegerField()
    total = serializers.IntegerField()


class DatasetJobProgressSerializer(serializers.Serializer):
    done = serializers.IntegerField()
    total = serializers.IntegerField()
    eta = serializers.CharField(allow_null=True)
    completed_at = serializers.DateTimeField(required=False)
    estimated = serializers.BooleanField(required=False)
    items = SyncChecklistItemSerializer(many=True, required=False)
    objects = ProgressCountsSerializer(required=False)
    elapsed = serializers.CharField(required=False)


class DatasetSyncSummarySerializer(serializers.Serializer):
    objects = serializers.IntegerField()
    size = serializers.CharField()
    duration = serializers.CharField(required=False)


class DatasetJobSerializer(serializers.ModelSerializer):
    """Read-only — job state is set by processors, not the API."""

    sync_progress = serializers.SerializerMethodField()
    sync_summary = serializers.SerializerMethodField()
    push_progress = serializers.SerializerMethodField()

    @extend_schema_field(DatasetJobProgressSerializer(allow_null=True))
    def get_sync_progress(self, obj):
        return serialize_progress(obj.sync_progress)

    @extend_schema_field(DatasetSyncSummarySerializer(allow_null=True))
    def get_sync_summary(self, obj):
        return serialize_summary(obj)

    @extend_schema_field(DatasetJobProgressSerializer(allow_null=True))
    def get_push_progress(self, obj):
        return serialize_progress(obj.push_progress)

    class Meta:
        model = DatasetJob
        # Full log excerpts are served via the logs endpoint (readable by any user).
        exclude = ["log_excerpt"]


class DepositionSessionLinkSerializer(serializers.ModelSerializer):
    """Shallow session selection nested under Dataset.

    Metadata + annotations are read-only here so the wizard can reload saved tiltseries/tomogram
    values and annotation metadata (incl. method_links) on reopen. Writes go through PATCH /sessions/[id].
    """

    id = serializers.IntegerField(required=False)
    msi_session_name = serializers.CharField(source="msi_session.name", read_only=True)
    tiltseries_metadata = TiltseriesMetadataSerializer(read_only=True)
    tomogram_metadata = TomogramMetadataSerializer(many=True, read_only=True)
    annotations = DepositionAnnotationSerializer(many=True, read_only=True)

    class Meta:
        model = DepositionSession
        fields = [
            "id",
            "msi_session",
            "msi_session_name",
            "aretomo_run_name",
            "denoise_run_name",
            "subset_csv_path",
            "subset_selection",
            "subset_filename",
            "selected_copick_runs",
            "tiltseries_metadata",
            "tomogram_metadata",
            "annotations",
            "last_autofill_at",
        ]
        read_only_fields = ["last_autofill_at"]
        extra_kwargs = {
            "aretomo_run_name": {"validators": [RUN_NAME_VALIDATOR]},
            "denoise_run_name": {"validators": [RUN_NAME_VALIDATOR]},
        }

    def validate_selected_copick_runs(self, value):
        return validate_selected_copick_runs(value)


class DepositionSessionSerializer(serializers.ModelSerializer):
    """Full /sessions/[id] view — writable metadata + annotations."""

    tiltseries_metadata = TiltseriesMetadataSerializer(required=False)
    tomogram_metadata = TomogramMetadataSerializer(many=True, required=False)
    annotations = DepositionAnnotationSerializer(many=True, required=False)

    class Meta:
        model = DepositionSession
        fields = "__all__"
        read_only_fields = [
            "dataset",
            # The session's run selection (set when added to the dataset) is fixed here — a PATCH must
            # not repoint it at another msi_session.
            "msi_session",
            "created_at",
            "updated_at",
            "last_autofill_at",
            "last_autofill_duration_seconds",
        ]
        extra_kwargs = {
            "aretomo_run_name": {"validators": [RUN_NAME_VALIDATOR]},
            "denoise_run_name": {"validators": [RUN_NAME_VALIDATOR]},
        }

    def validate_tomogram_metadata(self, value):
        """Each tomogram must have a valid, unique flavor (denoised/filtered) — the sync upserts by it."""
        valid = {"denoised", "filtered"}
        seen = set()
        for i, tomo in enumerate(value):
            flavor = tomo.get("flavor")
            if flavor not in valid:
                raise serializers.ValidationError(f"tomogram_metadata[{i}].flavor must be one of {sorted(valid)}.")
            if flavor in seen:
                raise serializers.ValidationError(f"Duplicate tomogram flavor '{flavor}'.")
            seen.add(flavor)
        return value

    def validate_selected_copick_runs(self, value):
        return validate_selected_copick_runs(value)

    def update(self, instance, validated_data):
        ts = validated_data.pop("tiltseries_metadata", None)
        tomo = validated_data.pop("tomogram_metadata", None)
        annotations = validated_data.pop("annotations", None)
        prior_run = instance.aretomo_run_name

        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            if ts is not None:
                TiltseriesMetadata.objects.update_or_create(
                    session=instance, defaults={**ts, **TILTSERIES_PIPELINE_VALUES}
                )
            if tomo is not None:
                self._sync_tomograms(instance, tomo)
            # A new AreTomo run invalidates the autofill; clear after the metadata write so it wins (#1267).
            if prior_run and instance.aretomo_run_name != prior_run:
                instance.clear_autofill()

        if annotations is not None:
            self._sync_annotations(instance, annotations)
        prefetch_related_objects([instance], "annotations__method_links")
        return instance

    def _sync_tomograms(self, session, tomograms):
        """Sync tomograms by flavor (denoised/filtered)."""
        seen = set()
        for tomo in tomograms:
            flavor = tomo.get("flavor", "")
            seen.add(flavor)
            TomogramMetadata.objects.update_or_create(session=session, flavor=flavor, defaults=tomo)
        for existing in session.tomogram_metadata.all():
            if existing.flavor not in seen:
                existing.delete()

    def _sync_annotations(self, session, annotations):
        """Upsert annotations by (copick_kind, copick_ref); drop removed ones."""
        seen = set()
        for ann in annotations:
            links = ann.pop("method_links", None)
            kind, ref = ann.get("copick_kind"), ann.get("copick_ref")
            seen.add((kind, ref))
            annotation, _ = DepositionAnnotation.objects.update_or_create(
                session=session, copick_kind=kind, copick_ref=ref, defaults=ann
            )
            if links is not None:
                self._sync_method_links(annotation, links)
        for existing in session.annotations.all():
            if (existing.copick_kind, existing.copick_ref) not in seen:
                existing.delete()

    def _sync_method_links(self, annotation, links):
        """Upsert method links by id; drop removed ones. New rows (no id) are created."""
        seen = set()
        for link in links:
            fid = link.pop("id", None)
            # Reuse id only if it belongs to this annotation, otherwise create new.
            existing = annotation.method_links.filter(id=fid).first() if fid else None
            if existing:
                for attr, value in link.items():
                    setattr(existing, attr, value)
                existing.save()
                obj = existing
            else:
                obj = DepositionAnnotationMethodLink.objects.create(annotation=annotation, **link)
            seen.add(obj.id)
        annotation.method_links.exclude(id__in=seen).delete()


class DatasetSampleSerializer(serializers.ModelSerializer):
    """Nested writable cryo_grids.Sample fields. Sample.name is auto-set."""

    class Meta:
        model = Sample
        fields = [
            "sample_type",
            "organism_name",
            "organism_taxid",
            "tissue_name",
            "tissue_id",
            "cell_name",
            "cell_type_id",
            "cell_strain_name",
            "cell_strain_id",
            "cell_component_name",
            "cell_component_id",
            "development_stage_name",
            "development_stage_ontology_id",
            "disease_name",
            "disease_ontology_id",
        ]
        extra_kwargs = {field: {"validators": [validator]} for field, validator in SAMPLE_ONTOLOGY_VALIDATORS.items()}
        extra_kwargs["organism_taxid"] = {"min_value": 1}


class OntologyPatternSerializer(serializers.Serializer):
    pattern = serializers.CharField()
    example = serializers.CharField()


class OntologyPatternsSerializer(serializers.Serializer):
    fields = serializers.DictField(child=OntologyPatternSerializer())
    annotation_objects = serializers.DictField(child=OntologyPatternSerializer())


class PreparationSourceSerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    sample_preparation = serializers.CharField(allow_blank=True)
    grid_preparation = serializers.CharField(allow_blank=True)
    sample = serializers.DictField()


class SampleMetadataRequirementsSerializer(serializers.Serializer):
    organism_required = serializers.BooleanField()
    required_bio_field = serializers.CharField(allow_null=True)


class DatasetSerializer(serializers.ModelSerializer):
    # Relations read per response; the viewset prefetches them to keep query count flat.
    response_prefetches = (
        "funding",
        "sessions__msi_session",
        "sessions__tiltseries_metadata",
        "sessions__tomogram_metadata",
        "sessions__annotations__method_links",
    )

    metadata_issues = serializers.SerializerMethodField()
    ontology_patterns = serializers.SerializerMethodField()
    sample_type_requirements = serializers.SerializerMethodField()
    deposition_id = serializers.IntegerField(source="deposition.deposition_id", read_only=True)
    funding = DatasetFundingSerializer(many=True, required=False)
    sessions = DepositionSessionLinkSerializer(many=True, required=False)
    sample = DatasetSampleSerializer(required=False)
    job = DatasetJobSerializer(read_only=True)
    preparation_sources = serializers.SerializerMethodField()
    is_owner = serializers.SerializerMethodField()
    status = serializers.ReadOnlyField()  # derived from the job's state

    class Meta:
        model = Dataset
        fields = "__all__"
        # dataset_id reserved; dates set by the system.
        read_only_fields = ["dataset_id", "created_at", "updated_at"]
        extra_kwargs = {"assay_ontology_id": {"validators": [ASSAY_ONTOLOGY_VALIDATOR]}}

    def get_fields(self):
        fields = super().get_fields()
        # A dataset's parent deposition is set at create and fixed after — a PATCH must not move it
        # into another deposition.
        if self.instance is not None:
            fields["deposition"].read_only = True
        return fields

    def get_metadata_issues(self, obj) -> list[str]:
        try:
            return dataset_metadata_issues(build_dataset_metadata(obj))
        except SubmissionValidationError as error:
            return [error.public_message]

    @extend_schema_field(OntologyPatternsSerializer)
    def get_ontology_patterns(self, obj):
        return ontology_patterns()

    @extend_schema_field(serializers.DictField(child=SampleMetadataRequirementsSerializer()))
    def get_sample_type_requirements(self, obj):
        return {sample_type: sample_metadata_requirements(sample_type) for sample_type, _ in SAMPLE_TYPE_CHOICES}

    def to_representation(self, instance):
        # DRF clears prefetches after an update. Batch the fresh response rows before serializing.
        prefetch_related_objects([instance], *self.response_prefetches)
        return super().to_representation(instance)

    def validate_sessions(self, sessions):
        seen = set()
        for row in sessions:
            msi_session = row.get("msi_session")
            if msi_session is None:
                raise serializers.ValidationError("Each session entry requires msi_session.")
            if msi_session.pk in seen:
                raise serializers.ValidationError("Each MSI session can only be selected once.")
            seen.add(msi_session.pk)
        return sessions

    @extend_schema_field(PreparationSourceSerializer(many=True))
    def get_preparation_sources(self, obj):
        """Offer recorded grid/sample data for explicit reuse; never alter the source records."""
        sources = []
        seen = set()
        sessions = obj.sessions.select_related(
            "msi_session__grid__specimen", "msi_session__grid__freezing_session__device"
        ).prefetch_related("msi_session__grid__specimen__samples")
        for session in sessions:
            grid = session.msi_session.grid if session.msi_session else None
            if grid is None or grid.pk in seen:
                continue
            seen.add(grid.pk)
            specimen = grid.specimen
            samples = list(specimen.samples.all()) if specimen else []
            # The placeholder grid stands in for a session with no real grid in the DB. Its freezing
            # values are defaults, not measured, so skip them and show one clean note instead of
            # echoing the raw DB text.
            is_default_grid = grid.is_placeholder
            if is_default_grid:
                grid_notes = ["Default grid - no grid information recorded for this session."]
            else:
                grid_notes = [grid.notes] if grid.notes else []
                freezing = grid.freezing_session
                if freezing:
                    grid_notes.append(
                        f"Recorded freezing settings: {freezing.device.name}; "
                        f"chamber temperature {freezing.device_temperature:g} °C; humidity {freezing.humidity}%."
                    )
                if grid.blot_time is not None:
                    grid_notes.append(f"Recorded blot time: {grid.blot_time:g} s.")
            for sample in samples or [None]:
                sources.append(
                    {
                        "key": f"{grid.pk}:{sample.pk if sample else ''}",
                        "label": f"{session.msi_session.name} / {grid.name}" + (f" / {sample.name}" if sample else ""),
                        "sample_preparation": specimen.notes if specimen else "",
                        "grid_preparation": "\n".join(grid_notes),
                        "sample": DatasetSampleSerializer(sample).data if sample else {},
                    }
                )
        return sources

    def get_is_owner(self, obj) -> bool:
        return _is_owner(self, obj)

    def validate_authors_json(self, value):
        return validate_authors_json(value)

    def create(self, validated_data):
        # Nested funding/sessions/sample usually come via PATCH, handle them on create too.
        funding = validated_data.pop("funding", None)
        sessions = validated_data.pop("sessions", None)
        sample = validated_data.pop("sample", None)

        dataset = Dataset.objects.create(**validated_data)

        if sample is not None:
            self._sync_sample(dataset, sample)
        if funding is not None:
            self._sync_funding(dataset, funding)
        if sessions is not None:
            self._sync_sessions(dataset, sessions)
        return dataset

    def update(self, instance, validated_data):
        funding = validated_data.pop("funding", None)
        sessions = validated_data.pop("sessions", None)
        sample = validated_data.pop("sample", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if sample is not None:
            self._sync_sample(instance, sample)
        if funding is not None:
            self._sync_funding(instance, funding)
        if sessions is not None:
            self._sync_sessions(instance, sessions)
        return instance

    def _sync_sample(self, dataset, sample_data):
        """Update a deposition-owned Sample only (name=deposition-dataset-<id>), never mutate shared grid samples."""
        owned_name = f"deposition-dataset-{dataset.id}"
        sample = dataset.sample
        if sample is None or sample.name != owned_name:
            sample, _ = Sample.objects.get_or_create(name=owned_name)
            dataset.sample = sample
            dataset.save(update_fields=["sample"])
        for attr, value in sample_data.items():
            setattr(sample, attr, value)
        sample.save()

    def _sync_funding(self, dataset, funding):
        seen = set()
        for row in funding:
            fid = row.pop("id", None)
            # Reuse id only if it belongs to this dataset, otherwise create new.
            existing = dataset.funding.filter(id=fid).first() if fid else None
            if existing:
                for attr, value in row.items():
                    setattr(existing, attr, value)
                existing.save()
                obj = existing
            else:
                obj = DatasetFunding.objects.create(dataset=dataset, **row)
            seen.add(obj.id)
        dataset.funding.exclude(id__in=seen).delete()

    def _sync_sessions(self, dataset, sessions):
        """Add or update sessions by msi_session; never deletes. Remove one with DELETE /sessions/<id> (#1457)."""
        for row in sessions:
            row.pop("id", None)
            msi_session = row.pop("msi_session", None)
            if msi_session is None:
                raise serializers.ValidationError({"sessions": "Each session entry requires msi_session."})
            with transaction.atomic():
                prior_run = (
                    DepositionSession.objects.filter(dataset=dataset, msi_session=msi_session)
                    .values_list("aretomo_run_name", flat=True)
                    .first()
                )
                session, _ = DepositionSession.objects.update_or_create(
                    dataset=dataset, msi_session=msi_session, defaults=row
                )
                # A new AreTomo run makes the autofilled metadata stale. Clearing the markers blocks
                # submit until auto-fill is re-run, and the card warns while the stale values linger (#1267).
                if prior_run and session.aretomo_run_name != prior_run:
                    session.clear_autofill()


def _is_owner(serializer, obj) -> bool:
    # Any authenticated user can edit; replaced by project permissions.
    request = serializer.context.get("request")
    user = getattr(request, "user", None)
    return bool(user and user.is_authenticated)


class DepositionSerializer(serializers.ModelSerializer):
    datasets = DatasetSerializer(many=True, read_only=True)
    submitter_username = serializers.CharField(source="submitter_user.username", read_only=True)
    is_owner = serializers.SerializerMethodField()

    class Meta:
        model = Deposition
        fields = "__all__"
        # deposition_id is server-reserved; submitter_user set from request.user.
        read_only_fields = ["deposition_id", "submitter_user", "created_at", "updated_at"]

    def get_is_owner(self, obj) -> bool:
        return _is_owner(self, obj)

    def validate_authors_json(self, value):
        return validate_authors_json(value)


class SubmissionDatasetSerializer(serializers.ModelSerializer):
    """Lean dataset row for My Submissions list."""

    session_names = serializers.SerializerMethodField()
    session_count = serializers.SerializerMethodField()
    type = serializers.SerializerMethodField()
    status = serializers.ReadOnlyField()  # derived from the job's state

    class Meta:
        model = Dataset
        fields = ["id", "dataset_id", "title", "status", "updated_at", "session_count", "session_names", "type"]

    def get_session_names(self, obj) -> list[str]:
        sessions = sorted(
            (s for s in obj.sessions.all() if s.msi_session_id),
            key=lambda s: s.msi_session.name or "",
        )
        return [s.msi_session.name for s in sessions]

    def get_session_count(self, obj) -> int:
        return len(obj.sessions.all())

    def get_type(self, obj) -> str:
        has_tomograms = any(hasattr(s, "tiltseries_metadata") or s.tomogram_metadata.all() for s in obj.sessions.all())
        has_annotations = any(a.is_selected for s in obj.sessions.all() for a in s.annotations.all())
        if has_annotations and not has_tomograms:
            return "Annotations only"
        return "Dataset"


class SubmissionDepositionSerializer(serializers.ModelSerializer):
    """A deposition and its datasets, as one row in the list."""

    datasets = serializers.SerializerMethodField()
    is_owner = serializers.SerializerMethodField()

    class Meta:
        model = Deposition
        fields = ["id", "deposition_id", "title", "description", "updated_at", "datasets", "is_owner"]

    @extend_schema_field(SubmissionDatasetSerializer(many=True))
    def get_datasets(self, obj):
        # The viewset's filtered, sorted datasets, or all of them if there's none.
        rows = getattr(obj, "table_datasets", None)
        if rows is None:
            rows = obj.datasets.all()
        return SubmissionDatasetSerializer(rows, many=True, context=self.context).data

    def get_is_owner(self, obj) -> bool:
        return _is_owner(self, obj)
