"""Auto-fill a session's tiltseries/tomogram metadata via ``cryoetportalprep init``."""

import logging
import shlex
import time
import uuid
from typing import TYPE_CHECKING

import yaml
from django.utils import timezone
from stores.models import Cluster, PathType, resolve_review_path
from stores.paths import resolve_dir

from common import clusterio
from depositions.models import TiltseriesMetadata, TomogramMetadata
from depositions.services.cluster import deposition_cluster_id
from depositions.services.exceptions import DepositionUpstreamError, SubmissionValidationError
from depositions.services.metadata import metadata_edit
from depositions.validators import ensure_safe_run_name

if TYPE_CHECKING:
    from tem.models import SessionPlan

logger = logging.getLogger(__name__)

# Width of the microscope_image_corrector column.
_IMAGE_CORRECTOR_MAXLEN = 256

TILTSERIES_PIPELINE_VALUES = {"is_aligned": False, "aligned_tiltseries_binning": 1}

# Markers so we can pull the config YAML out of noisy conda/click stdout.
_YAML_BEGIN = "AUTOFILL_YAML_BEGIN"
_YAML_END = "AUTOFILL_YAML_END"


def autofill_session(session):
    """Read cluster metadata and save it to the session under the deposition lock."""
    # Fail before cluster work; recheck under the write lock before saving its result.
    with metadata_edit(session):
        pass
    if not session.aretomo_run_name:
        raise SubmissionValidationError("Select an AreTomo run for this session before auto-filling.")
    selected_run = session.aretomo_run_name
    run_number = selected_run if selected_run.startswith("run") else f"run{selected_run}"
    ensure_safe_run_name(run_number)

    msi_session = session.msi_session
    cluster_id = deposition_cluster_id()
    try:
        cluster = Cluster.objects.get(cluster_id=cluster_id, is_active=True)
    except Cluster.DoesNotExist as exc:
        raise SubmissionValidationError(f"Deposition cluster {cluster_id!r} isn't configured.") from exc

    try:
        aretomo3_dir = resolve_review_path(
            "proc_dir",
            cluster,
            msi_session=msi_session,
            proc_software="aretomo3",
            proc_run=run_number,
        )
        started = time.monotonic()
        result = run_autofill_init(cluster_id, aretomo3_dir, msi_session.name)
    except Exception as exc:
        logger.exception("Auto-fill could not read metadata for session %s on %s", session.pk, cluster_id)
        raise DepositionUpstreamError("Couldn't reach the cluster to auto-fill. Please try again.") from exc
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
        raise DepositionUpstreamError(user_message)

    with metadata_edit(session):
        # The cluster read is slow; if the run was switched meanwhile, don't save the old run's metadata.
        session.refresh_from_db()
        if session.aretomo_run_name != selected_run:
            raise SubmissionValidationError("The AreTomo run changed while auto-fill was running. Please try again.")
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


def run_autofill_init(cluster_id: str, aretomo3_dir: str, session_name: str, *, timeout: int = 180) -> dict:
    """SSH to ``cluster_id``, run ``cryoetportalprep init``, return the parsed session block."""
    try:
        dataportal_env = resolve_dir("dataportal_env", cluster=cluster_id)
    except PathType.DoesNotExist:
        logger.error("autofill: dataportal_env PathType not configured (cluster=%s)", cluster_id)
        return {"filled": False, "session": None, "reason": "dataportal_env_unconfigured"}

    try:
        ssh = clusterio.get_cluster_ssh_connection(cluster_id=cluster_id)
    except clusterio.SSHDisabledError:
        return {"filled": False, "session": None, "reason": "ssh_disabled"}
    except Exception:
        logger.exception("autofill: SSH connect failed for cluster %s", cluster_id)
        return {"filled": False, "session": None, "reason": "ssh_error"}

    out_dir = f"/tmp/dep_autofill_{uuid.uuid4().hex}"

    cmd = (
        f"ml load anaconda 2>/dev/null; "
        f"conda activate {shlex.quote(dataportal_env)} && "
        f"mkdir -p {shlex.quote(out_dir)} && "
        f"cryoetportalprep init -a {shlex.quote(str(aretomo3_dir))} "
        f"-s {shlex.quote(session_name)} -o {shlex.quote(out_dir)} 1>&2 && "
        f"echo {_YAML_BEGIN} && cat {shlex.quote(out_dir)}/dataprep_config.yaml && echo {_YAML_END}; "
        f"rm -rf {shlex.quote(out_dir)}"
    )
    try:
        _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace").strip()

        block = _between(out, _YAML_BEGIN, _YAML_END)
        if block is None:
            logger.error("autofill: no config emitted for %s. stderr=%s", session_name, err[:500])
            return {"filled": False, "session": None, "reason": _short_reason(err)}

        session = _extract_session(yaml.safe_load(block), session_name)
        if session is None:
            logger.error("autofill: session %s missing from emitted config", session_name)
            return {"filled": False, "session": None, "reason": "session_not_in_config"}
        return {"filled": True, "session": session, "reason": None}
    except Exception:
        logger.exception("autofill init failed for %s on %s", session_name, cluster_id)
        return {"filled": False, "session": None, "reason": "init_error"}
    finally:
        ssh.close()


def map_session_to_metadata(session: dict | None) -> dict:
    """Map a ``dataprep_config.yaml`` session block to ``{tiltseries, tomograms}`` field dicts."""
    session = session or {}
    acq = session.get("acquisition") or {}
    tiltseries = _compact(
        {
            "pixel_spacing": acq.get("pixel_spacing"),
            "acceleration_voltage": acq.get("acceleration_voltage_kv"),
            "spherical_aberration_constant": acq.get("spherical_aberration_constant"),
            "total_flux": session.get("total_dose"),
            "tilt_axis": session.get("tilt_axis_angle"),
        }
    )
    tiltseries.update(TILTSERIES_PIPELINE_VALUES)
    aretomo_version = acq.get("aretomo_version")
    shared = _compact(
        {
            "reconstruction_software": aretomo_version,
            "voxel_spacing": _voxel_spacing(acq.get("pixel_spacing"), acq.get("binned_voxel_ratio")),
        }
    )
    tomograms = [
        {
            **shared,
            "flavor": "denoised",
            "processing": "denoised",
            "processing_software": "DenoisET",
            "is_visualization_default": True,
        },
        {
            **shared,
            "flavor": "filtered",
            "processing": "filtered",
            "processing_software": aretomo_version or "",
            "is_visualization_default": False,
        },
    ]
    return {"tiltseries": tiltseries, "tomograms": tomograms}


def _accessory_field(key: str, installed_value: str, used: bool | None) -> dict:
    if used is None:
        return {}
    if not used:
        return {key: ""}
    return {key: installed_value} if installed_value else {}


def map_session_plan_to_instrument_metadata(
    session_plan: "SessionPlan",
    *,
    phase_plate_used: bool | None = None,
    energy_filter_used: bool | None = None,
) -> dict:
    """Map instrument metadata using recorded accessory usage.

    Explicit non-use clears stale values. Unknown phase-plate usage preserves existing values.
    Unknown energy-filter usage is assumed used. Blank instrument names are omitted so reruns
    preserve manual entries. The phase-plate type always comes from the microscope.
    """
    scope = session_plan.scope
    camera = session_plan.camera
    # image_correctors is raw JSON in admin: ignore a non-list, drop blanks, keep whole names within
    # the column (never slice mid-name into an invalid corrector).
    correctors = scope.image_correctors if isinstance(scope.image_correctors, (list, tuple)) else []
    names = [str(c).strip() for c in correctors if str(c).strip()]
    kept: list[str] = []
    for name in names:
        # Keep a contiguous prefix - stop at the first name that won't fit rather than reordering.
        if len(", ".join([*kept, name])) > _IMAGE_CORRECTOR_MAXLEN:
            break
        kept.append(name)
    if len(kept) < len(names):
        logger.warning(
            "image_correctors for %s truncated to fit the column: kept %d of %d", scope.name, len(kept), len(names)
        )
    image_corrector = ", ".join(kept)
    fields = {
        "microscope_manufacturer": scope.manufacturer,
        "microscope_model": scope.model,
        "microscope_image_corrector": image_corrector,
        "camera_manufacturer": camera.manufacturer,
        "camera_model": camera.model,
        "data_acquisition_software": session_plan.software.name,  # from the plan; filtered like the rest
    }
    out = {k: v for k, v in fields.items() if v}
    out.update(_accessory_field("microscope_phase_plate", scope.phase_plate, phase_plate_used))
    out.update(
        _accessory_field(
            "microscope_energy_filter", scope.energy_filter, True if energy_filter_used is None else energy_filter_used
        )
    )
    return out


def _voxel_spacing(pixel_spacing, binned_voxel_ratio) -> float | None:
    if pixel_spacing is None or binned_voxel_ratio is None:
        return None
    return round(pixel_spacing * binned_voxel_ratio, 3)


def _compact(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def _between(text: str, begin: str, end: str) -> str | None:
    """Return the lines strictly between the first ``begin`` and ``end`` marker lines."""
    lines = text.splitlines()
    try:
        i = lines.index(begin)
        j = lines.index(end, i + 1)
    except ValueError:
        return None
    return "\n".join(lines[i + 1 : j])


def _extract_session(cfg, session_name: str) -> dict | None:
    """Pull the named session block out of a (single-session) init config."""
    if not isinstance(cfg, dict):
        return None
    datasets = cfg.get("datasets") or {}
    for block in datasets.values():
        sessions = (block or {}).get("sessions") or {}
        if session_name in sessions:
            return sessions[session_name]
    # Fall back to the only session present.
    for block in datasets.values():
        sessions = (block or {}).get("sessions") or {}
        if len(sessions) == 1:
            return next(iter(sessions.values()))
    return None


def _short_reason(err: str) -> str:
    if "EnvironmentLocationNotFound:" in err or "EnvironmentNameNotFound:" in err:
        return "environment_unavailable"
    for line in reversed(err.splitlines()):
        stripped = line.strip()
        if stripped.startswith("Error:"):
            return stripped[len("Error:") :].strip()[:200]
    return "no_config_emitted"
