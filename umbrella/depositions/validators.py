"""Format validators shared by the deposition API's writable fields (ontology IDs, run names)."""

import re
from pathlib import PurePosixPath

from django.core.validators import RegexValidator

from depositions.services.exceptions import SubmissionValidationError

# Run names land in cluster paths (.../{session}/{run}/...). Keep them to one safe path component: no
# slash (can't traverse) and must start alphanumeric (blocks ".", "..", "-rf").
SAFE_RUN_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
RUN_NAME_MESSAGE = "Must be a run directory name (e.g. run001)."
RUN_NAME_VALIDATOR = RegexValidator(regex=rf"\A(?:{SAFE_RUN_NAME_RE.pattern})\Z", message=RUN_NAME_MESSAGE)


def ensure_safe_run_name(name):
    """Defense-in-depth right before a run name is spliced into a cluster path — catches values that
    bypassed the serializer (admin edits, rows saved before validation existed). Blank is a no-op."""
    if name and not SAFE_RUN_NAME_RE.fullmatch(name):
        raise SubmissionValidationError(f"Invalid run name {name!r}. {RUN_NAME_MESSAGE}")


def normalize_run_name(name: str) -> str:
    """Add the run prefix if needed and validate the directory name."""
    run = name if name.startswith("run") else f"run{name}"
    ensure_safe_run_name(run)
    return run


def ensure_safe_subset_csv_path(path):
    """Confine a user-typed cluster path the prep job reads to an absolute .csv with no traversal."""
    if "\x00" in path or "\r" in path or "\n" in path:
        raise SubmissionValidationError(f"Invalid subset CSV path {path!r}: no control characters.")
    pure = PurePosixPath(path)
    if not pure.is_absolute() or ".." in pure.parts:
        raise SubmissionValidationError(f"Invalid subset CSV path {path!r}: use an absolute path with no '..'.")
    if pure.suffix.lower() != ".csv":
        raise SubmissionValidationError(f"Invalid subset CSV path {path!r}: must point to a .csv file.")


def _ontology_id(pattern, example):
    return RegexValidator(
        regex=rf"\A(?:{pattern})\Z",
        message=f"Invalid ontology ID format. Use an ID such as {example}.",
    )


_ANATOMY = r"(?:CL|UBERON|WBbt|ZFA):[0-9]{7}|FBbt:[0-9]{8}"
FIELD_ONTOLOGY_IDS = {
    "tissue_id": (rf"BTO:[0-9]{{7}}|{_ANATOMY}", "UBERON:0000955"),
    "cell_type_id": (_ANATOMY, "CL:0000540"),
    "cell_strain_id": (r"WBStrain[0-9]{8}|NCBITaxon:[0-9]+|CVCL_[A-Z0-9]{4,}|CC-[0-9]{4}", "CVCL_0030"),
    "cell_component_id": (r"GO:[0-9]{7}", "GO:0005737"),
    "development_stage_ontology_id": (
        r"unknown|(?:WBls|UBERON|HsapDv|MmusDv|ZFS):[0-9]{7}|FBdv:[0-9]{8}",
        "HsapDv:0000087",
    ),
    "disease_ontology_id": (r"(?:MONDO|PATO):[0-9]{7}", "MONDO:0004992"),
    "assay_ontology_id": (r"EFO:[0-9]{7}", "EFO:0000269"),
}
ANNOTATION_OBJECT_ONTOLOGY_IDS = {
    "GO": (r"GO:[0-9]{7}", "GO:0005840"),
    "UBERON": (r"UBERON:[0-9]{7}", "UBERON:0000955"),
    "CHEBI": (r"CHEBI:[0-9]+", "CHEBI:15377"),
    "UniProtKB": (
        r"UniProtKB:(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})",
        "UniProtKB:P12345",
    ),
    "CDPO": (r"CDPO:[0-9]{7}", "CDPO:0000001"),
    "EMDB": (r"EMD-[0-9]{4,5}", "EMD-1234"),
    "PDB": (r"PDB-[0-9a-zA-Z]{4,8}", "PDB-4hhb"),
}

ASSAY_ONTOLOGY_VALIDATOR = _ontology_id(*FIELD_ONTOLOGY_IDS["assay_ontology_id"])
SAMPLE_ONTOLOGY_VALIDATORS = {
    field: _ontology_id(*config) for field, config in FIELD_ONTOLOGY_IDS.items() if field != "assay_ontology_id"
}
ANNOTATION_OBJECT_VALIDATOR = _ontology_id(
    "|".join(pattern for pattern, _ in ANNOTATION_OBJECT_ONTOLOGY_IDS.values()),
    f"{ANNOTATION_OBJECT_ONTOLOGY_IDS['GO'][1]} or {ANNOTATION_OBJECT_ONTOLOGY_IDS['UniProtKB'][1]}",
)


def ontology_patterns():
    """Return the validator rules with whole-string anchors supported by JavaScript."""

    def browser_rules(rules):
        # JavaScript lacks Python's strict end anchor. This assertion rejects any trailing character.
        return {
            key: {"pattern": rf"^(?:{pattern})(?![\s\S])", "example": example}
            for key, (pattern, example) in rules.items()
        }

    return {
        "fields": browser_rules(FIELD_ONTOLOGY_IDS),
        "annotation_objects": browser_rules(ANNOTATION_OBJECT_ONTOLOGY_IDS),
    }
