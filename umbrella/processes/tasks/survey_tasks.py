"""
Django-Q2 async tasks for filesystem survey processing.
"""

import contextlib
import os
import tempfile
from datetime import UTC, datetime

from django.utils import timezone
from django_q.tasks import async_task
from umbrella_logger import logger

from common import clusterio
from processes.services.cluster_resolver import get_default_cluster_id
from processes.tasks._setup import *  # noqa: F401,F403 - Django setup

# survey ingestion is slow, needs custom timeout.
SURVEY_INGEST_TIMEOUT = 3600

# DirectorySummary rows per upsert statement.
INGEST_BATCH = 5000

# Columns the ingest owns. A re-run refreshes these and leaves the rest, e.g.
# preserve_status set from the All Paths tab, untouched.
INGEST_FIELDS = [
    "cluster",
    "file_count",
    "total_size_bytes",
    "owner_uid",
    "owner_username",
    "origin",
    "depth",
    "newest_file_mtime",
    "oldest_file_mtime",
    "updated_at",
]


def run_survey_status_syncer(survey_id: int, cluster_id: str | None = None):
    """
    Single iteration of filesystem survey status syncer.

    Queries SLURM's sacct for the survey job status and updates the
    FilesystemSurvey record. When the job completes successfully,
    triggers the result processing task.

    This task is run by a Schedule that polls every minute. The schedule
    is automatically deleted when the job reaches a terminal state.

    Args:
        survey_id: FilesystemSurvey ID to track
        cluster_id: Cluster to query (default: site default cluster)

    Returns:
        dict with status and survey_id
    """
    cluster_id = cluster_id or get_default_cluster_id()

    from django_q.models import Schedule
    from workflow.syncers import JobStatusSyncer

    from processes.models import FilesystemSurvey

    # Helper to clean up schedule when done
    def stop_schedule():
        Schedule.objects.filter(name=f"survey_status_{survey_id}").delete()

    try:
        survey = FilesystemSurvey.objects.get(id=survey_id)
    except FilesystemSurvey.DoesNotExist:
        logger.error(f"FilesystemSurvey {survey_id} not found")
        stop_schedule()
        return {"status": "error", "survey_id": survey_id, "error": "Survey not found"}

    # Check if survey is already in terminal state (prevents duplicate processing)
    if survey.status in ["completed", "failed", "processing"]:
        logger.debug(f"Survey {survey_id} already in terminal state: {survey.status}")
        stop_schedule()
        return {"status": "already_done", "survey_id": survey_id, "survey_status": survey.status}

    if not survey.job_id:
        logger.error(f"FilesystemSurvey {survey_id} has no job_id")
        stop_schedule()
        return {"status": "error", "survey_id": survey_id, "error": "No job ID"}

    # Create a JobStatusSyncer to query sacct
    syncer = JobStatusSyncer(job_id=survey.job_id, cluster_id=cluster_id)

    try:
        # Initialize SSH connection
        syncer.setup()

        job_info = syncer.get_job_info_from_sacct()

        if job_info is None:
            # Job not in sacct yet (just submitted) - wait for next scheduled run
            logger.debug(f"Survey job {survey.job_id} not in sacct yet, waiting...")
            return {"status": "waiting", "survey_id": survey_id}

        # Update survey status based on job state
        state = job_info.get("state", "").upper()

        if state in ["RUNNING", "CONFIGURING"]:
            if survey.status != "running":
                survey.status = "running"
                survey.started_at = timezone.now()
                survey.save(update_fields=["status", "started_at", "updated_at"])
                logger.info(f"Survey {survey_id} is now running")

        if syncer.is_job_terminal(job_info):
            # Job finished - stop the schedule
            stop_schedule()

            if state == "COMPLETED":
                survey.status = "processing"
                survey.completed_at = timezone.now()
                survey.save(update_fields=["status", "completed_at", "updated_at"])

                logger.info(f"Survey job {survey.job_id} completed. Starting result processing...")

                # Trigger result processing
                async_task(
                    "processes.tasks.process_survey_results",
                    survey_id,
                    cluster_id,
                    task_name=f"process_survey_{survey_id}",
                    timeout=SURVEY_INGEST_TIMEOUT,
                )

                return {
                    "status": "processing",
                    "survey_id": survey_id,
                    "job_state": state,
                }

            else:
                # Job failed or was cancelled
                survey.status = "failed"
                survey.completed_at = timezone.now()
                survey.error_message = f"SLURM job ended with state: {state}"
                survey.save(update_fields=["status", "completed_at", "error_message", "updated_at"])

                logger.error(f"Survey job {survey.job_id} failed with state: {state}")

                return {
                    "status": "failed",
                    "survey_id": survey_id,
                    "job_state": state,
                }

        # Job still running - wait for next scheduled run
        logger.debug(f"Survey job {survey.job_id} still {state}, waiting for next poll...")
        return {"status": "running", "survey_id": survey_id, "job_state": state}

    except Exception as e:
        logger.error(f"Error in survey status syncer for {survey_id}: {e}")
        # Don't stop schedule on error - let it retry
        return {"status": "error", "survey_id": survey_id, "error": str(e)}


def start_survey_status_syncer(survey_id: int, cluster_id: str | None = None):
    """
    Start the survey status syncer for a newly submitted survey job.

    Creates a Schedule that polls sacct every minute until the survey job
    completes. The schedule is automatically deleted when the job reaches
    a terminal state.

    Args:
        survey_id: FilesystemSurvey ID to track
        cluster_id: Cluster to query (default: site default cluster)

    Returns:
        str: Django-Q schedule name
    """
    cluster_id = cluster_id or get_default_cluster_id()

    from django_q.models import Schedule

    schedule_name = f"survey_status_{survey_id}"

    # Delete any existing schedule for this survey (prevents duplicates)
    Schedule.objects.filter(name=schedule_name).delete()

    # Create a schedule that runs every minute
    # Note: args must be a valid Python literal for ast.literal_eval()
    schedule = Schedule.objects.create(
        name=schedule_name,
        func="processes.tasks.run_survey_status_syncer",
        args=repr((survey_id, cluster_id)),  # e.g. "(1, 'hpc-a')"
        schedule_type=Schedule.MINUTES,
        minutes=1,
        repeats=-1,  # Run indefinitely until deleted
    )

    logger.info(
        f"Started survey status syncer schedule for survey {survey_id} on {cluster_id}. Schedule ID: {schedule.id}",
    )

    # Also run immediately once
    async_task(
        "processes.tasks.run_survey_status_syncer",
        survey_id,
        cluster_id,
        task_name=f"survey_status_{survey_id}_initial",
    )

    return schedule_name


def process_survey_results(survey_id: int, cluster_id: str | None = None):
    """
    Process the Parquet file from a completed filesystem survey.

    Reads the Parquet file via SFTP, computes directory-level aggregates,
    and creates DirectorySummary records in the database.

    Args:
        survey_id: FilesystemSurvey ID
        cluster_id: Cluster where the Parquet file is located

    Returns:
        dict with processing results
    """
    cluster_id = cluster_id or get_default_cluster_id()

    import duckdb

    from processes.models import FilesystemSurvey

    try:
        survey = FilesystemSurvey.objects.get(id=survey_id)
    except FilesystemSurvey.DoesNotExist:
        logger.error(f"FilesystemSurvey {survey_id} not found")
        return {"status": "error", "survey_id": survey_id, "error": "Survey not found"}

    if not survey.results_parquet_path:
        survey.status = "failed"
        survey.error_message = "No Parquet path set"
        survey.save(update_fields=["status", "error_message", "updated_at"])
        return {"status": "error", "survey_id": survey_id, "error": "No Parquet path"}

    logger.info(f"Processing survey {survey_id} results from {survey.results_parquet_path}")

    try:
        # Read Parquet file via SFTP
        auth = {
            "username": os.getenv("SLURM_USER"),
            "key_filename": os.getenv("SLURM_KEYFILE"),
        }

        ssh = clusterio.get_cluster_ssh_connection(cluster_id=cluster_id, auth=auth)
        tmp_path = None

        try:
            sftp = ssh.open_sftp()

            # Download Parquet file to temp location
            with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
                tmp_path = tmp.name

            sftp.get(survey.results_parquet_path, tmp_path)
            sftp.close()

            logger.info(f"Downloaded Parquet file to {tmp_path}")

            # Query with DuckDB
            con = duckdb.connect()

            # Get total statistics
            stats = con.execute(f"""
                SELECT
                    COUNT(*) FILTER (WHERE type = 'file') as total_files,
                    COUNT(*) FILTER (WHERE type = 'directory') as total_directories,
                    SUM(size) as total_size
                FROM read_parquet('{tmp_path}')
            """).fetchone()

            survey.total_files = stats[0] or 0
            survey.total_directories = stats[1] or 0
            survey.total_size_bytes = stats[2] or 0

            logger.info(
                f"Survey {survey_id}: {survey.total_files} files, "
                f"{survey.total_directories} directories, "
                f"{survey.total_size_bytes / (1024**3):.2f} GB total",
            )

            # Get size/count by user (username from parquet)
            user_stats = con.execute(f"""
                SELECT
                    username,
                    SUM(size) as total_size,
                    COUNT(*) as file_count
                FROM read_parquet('{tmp_path}')
                WHERE type IN ('file', 'zarr')
                GROUP BY username
            """).fetchall()

            survey.size_by_user = {str(row[0]): row[1] for row in user_stats}
            survey.count_by_user = {str(row[0]): row[2] for row in user_stats}

            # Compute directory-level aggregates
            # Get unique parent directories with their aggregates
            dir_aggregates = con.execute(f"""
                SELECT
                    regexp_replace(path, '/[^/]+$', '') as parent_dir,
                    COUNT(*) as file_count,
                    SUM(size) as total_size,
                    MODE(uid) as common_uid,
                    MODE(username) as common_username,
                    MAX(mtime) as newest_mtime,
                    MIN(mtime) as oldest_mtime
                FROM read_parquet('{tmp_path}')
                WHERE type IN ('file', 'zarr')
                  AND path != parent_dir
                GROUP BY parent_dir
                HAVING parent_dir IS NOT NULL AND parent_dir != ''
            """)

            # Upsert DirectorySummary rows a batch at a time: one statement per
            # INGEST_BATCH rows instead of two per row, so ~1.9M bruno directories
            # fit in SURVEY_INGEST_TIMEOUT.
            summaries_created = 0
            base_path_depth = len(survey.base_path.rstrip("/").split("/"))

            while batch := dir_aggregates.fetchmany(INGEST_BATCH):
                summaries_created += _upsert_summaries(survey, cluster_id, batch, base_path_depth)
                logger.info(f"Created {summaries_created} directory summaries...")

            con.close()

            # Update survey status
            survey.status = "completed"
            survey.save()

            # Materialize the storage tree from the rows just written using our db (not parquet)
            leaves_built = None
            try:
                from processes.models import current_survey
                from processes.services.storage_tree import build_storage_tree

                leaves_built = build_storage_tree(survey).leaves

                current = current_survey(survey.cluster)
                if current is not None and current.pk != survey.pk:
                    logger.warning(
                        "Survey %s rebuilt, but %s is still the current tree for %s. "
                        "The Storage Explorer will not reflect this survey.",
                        survey_id,
                        current.pk,
                        survey.cluster,
                    )
            except Exception:
                logger.exception(
                    "Survey %s: storage tree build failed. Directory summaries are intact; "
                    "run `manage.py rebuild_storage_tree --survey %s` to retry.",
                    survey_id,
                    survey_id,
                )

            logger.info(
                f"Survey {survey_id} processing complete. Created {summaries_created} directory summaries.",
            )

            return {
                "status": "completed",
                "survey_id": survey_id,
                "total_files": survey.total_files,
                "total_directories": survey.total_directories,
                "total_size_bytes": survey.total_size_bytes,
                "summaries_created": summaries_created,
                "storage_tree_leaves": leaves_built,
            }

        finally:
            ssh.close()
            # Multi-GB download: must go even when the ingest raises or the worker
            # is killed mid-task, or it strands in the container's writable layer.
            if tmp_path:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)

    except Exception as e:
        logger.error(f"Error processing survey {survey_id}: {e}", exc_info=True)
        survey.status = "failed"
        survey.error_message = str(e)
        survey.save(update_fields=["status", "error_message", "updated_at"])
        return {"status": "error", "survey_id": survey_id, "error": str(e)}


def _to_datetime(timestamp):
    return datetime.fromtimestamp(timestamp, tz=UTC) if timestamp else None


def _upsert_summaries(survey, cluster_id, rows, base_path_depth) -> int:
    """
    Insert or refresh one DirectorySummary per aggregate row; returns rows written.

    Keyed on the (survey, path) unique key, so a re-run after a killed ingest
    updates what was written and inserts the rest -- no duplicates.
    """
    from django.db import connection

    from processes.models import DirectorySummary

    summaries = []
    for parent_dir, file_count, total_size, common_uid, common_username, newest_mtime, oldest_mtime in rows:
        if not parent_dir:
            continue

        # Origin classification is not implemented. The previous domain-entity
        # index (DomainPathService) was removed: the models it read are no longer
        # written by the processor flow, so it silently classified everything as
        # user_created.
        # TODO: implement compare bruno survey with czii's (needs a czii survey
        # to diff against to detect synced_from_czii directories).
        summaries.append(
            DirectorySummary(
                survey=survey,
                path=parent_dir,
                cluster=cluster_id,
                file_count=file_count,
                total_size_bytes=total_size or 0,
                owner_uid=common_uid,
                owner_username=common_username,
                origin="unknown",
                # Depth relative to base_path
                depth=max(0, len(parent_dir.rstrip("/").split("/")) - base_path_depth),
                newest_file_mtime=_to_datetime(newest_mtime),
                oldest_file_mtime=_to_datetime(oldest_mtime),
            )
        )

    # MariaDB upserts on any unique key and rejects a named target; Postgres requires one.
    unique_fields = ["survey", "path"] if connection.features.supports_update_conflicts_with_target else None
    DirectorySummary.objects.bulk_create(
        summaries,
        update_conflicts=True,
        update_fields=INGEST_FIELDS,
        unique_fields=unique_fields,
    )
    return len(summaries)
