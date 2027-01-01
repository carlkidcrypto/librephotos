from __future__ import annotations

import logging
import uuid
from pathlib import Path

from api.directory_watcher import scan_photos
from api.directory_watcher.utils import is_job_cancelled
from api.metadata.takeout_zip import (
    ImportConfig,
    ImportSummary,
    LayoutMode,
    discover_takeout_zips,
    import_takeout_zips,
)
from api.models import LongRunningJob, User

logger = logging.getLogger(__name__)


def import_takeout_job(
    user: User,
    options: dict[str, object],
    job_id: uuid.UUID | str | None = None,
) -> None:
    job = LongRunningJob.claim(user, LongRunningJob.JOB_IMPORT_TAKEOUT, job_id)
    if job is None:
        return
    try:
        scan_root = Path(user.scan_directory).resolve()
        source_path = Path(str(options["source_dir"])).resolve()
        dest_path = Path(str(options["dest_dir"])).resolve()
        if not source_path.is_relative_to(scan_root) or not dest_path.is_relative_to(
            scan_root
        ):
            raise ValueError("Takeout import paths escape user scan directory")
        if source_path == dest_path:
            raise ValueError("Source and destination directories must differ")
        layout: LayoutMode = (
            "relative" if options.get("layout") == "relative" else "shard"
        )
        keep_json = bool(options.get("keep_json", True))
        delete_processed_zips = bool(options.get("delete_processed_zips", False))
        force_replay = bool(options.get("force_replay", False))
        scan_after_import = bool(options.get("scan_after_import", True))
        zips = discover_takeout_zips(source_path)
        job.update_progress(current=0, target=len(zips))

        def report_progress(
            current: int, total: int, _zip_path: Path, _summary: ImportSummary
        ) -> None:
            job.update_progress(current=current, target=total)

        config = ImportConfig(
            dest_root=dest_path,
            state_file=dest_path / ".takeout_import_state.json",
            layout=layout,
            keep_json=keep_json,
            delete_processed_zips=delete_processed_zips,
            force_replay=force_replay,
        )
        summary, _ = import_takeout_zips(
            zips,
            config,
            on_zip_done=report_progress,
            should_cancel=lambda: is_job_cancelled(job.job_id),
        )
        if is_job_cancelled(job.job_id):
            return
        if scan_after_import and summary.imported_files:
            scan_photos(user, False, uuid.uuid4(), scan_files=summary.imported_files)
        job.complete(
            result={
                "zips_processed": summary.zips_processed,
                "zips_skipped": summary.zips_skipped,
                "zips_deleted": summary.zips_deleted,
                "media_added": summary.media_added,
                "media_deduplicated": summary.media_deduplicated,
                "sidecars_associated": summary.sidecars_associated,
                "sidecars_pending": summary.sidecars_pending,
                "sidecar_conflicts": summary.sidecar_conflicts,
                "errors": summary.errors,
            }
        )
    except Exception as exc:
        logger.exception("Google Takeout import job failed for user %s", user.id)
        job.fail(error=exc)
