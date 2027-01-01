from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import cast

from constance import config as site_config
from django.core.files.uploadedfile import UploadedFile
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from api.drf.params import parse_body
from api.drf.request_user import request_user
from api.jobs.start import start_job
from api.jobs.takeout_import import import_takeout_job
from api.metadata.takeout_zip import (
    TAKEOUT_JSON_MAX_BYTES,
    ArchiveSecurityError,
    LayoutMode,
    discover_takeout_zips,
    load_state,
    resolve_user_subdir,
)
from api.models import LongRunningJob
from api.models.user import User
from api.photos.missing_library import missing_library
from api.serializers.job import JobStartedResponseSerializer
from api.serializers.takeout import (
    TakeoutConflictsResponseSerializer,
    TakeoutDeleteUploadResponseSerializer,
    TakeoutImportRequestSerializer,
    TakeoutStatusResponseSerializer,
    TakeoutUploadChunkResponseSerializer,
)

UPLOAD_SUBDIR = ".takeout_uploads"
UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
SAFE_ZIP_NAME_RE = re.compile(r"^[A-Za-z0-9._() -]{1,200}\.zip$", re.IGNORECASE)
MAX_CHUNK_BYTES = 32 * 1024 * 1024
MAX_UPLOAD_CHUNKS = 10_240
MAX_UPLOAD_ARCHIVE_BYTES = 50 * 1024 * 1024 * 1024
MAX_UPLOAD_DIR_FILES = 100
MAX_STATUS_ARCHIVES = 500
MAX_AVAILABLE_SUBDIRS = 200
MAX_CONFLICTS_RESPONSE = 200
ZIP_MAGIC_PREFIXES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _read_sidecar_summary(path: Path, dest_root: Path) -> tuple[str, str]:
    if not path.exists() or path.is_symlink():
        return "", ""
    resolved = path.resolve()
    if not resolved.is_relative_to(dest_root):
        return "", ""
    if resolved.stat().st_size > TAKEOUT_JSON_MAX_BYTES:
        return "", ""
    try:
        parsed = json.loads(resolved.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError:
        return "", ""
    if not isinstance(parsed, dict):
        return "", ""
    title = str(parsed.get("title", "")) if parsed.get("title") is not None else ""
    desc = (
        str(parsed.get("description", ""))
        if parsed.get("description") is not None
        else ""
    )
    return title, desc


def _list_available_subdirs(scan_root: Path) -> list[str]:
    if not scan_root.exists() or not scan_root.is_dir():
        return []
    subdirs = sorted(
        entry.name
        for entry in scan_root.iterdir()
        if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".")
    )
    return subdirs[:MAX_AVAILABLE_SUBDIRS]


def _serialize_last_job(user: User) -> dict[str, object] | None:
    job = (
        LongRunningJob.objects.filter(
            started_by=user,
            job_type=LongRunningJob.JOB_IMPORT_TAKEOUT,
            finished=True,
        )
        .order_by("-finished_at", "-id")
        .first()
    )
    if job is None:
        return None
    raw_result = job.result if isinstance(job.result, dict) else {}

    def _int_val(key: str) -> int:
        val = raw_result.get(key, 0)
        return int(val) if isinstance(val, int) else 0

    return {
        "job_id": str(job.job_id),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "failed": bool(job.failed),
        "zips_processed": _int_val("zips_processed"),
        "zips_skipped": _int_val("zips_skipped"),
        "zips_deleted": _int_val("zips_deleted"),
        "media_added": _int_val("media_added"),
        "media_deduplicated": _int_val("media_deduplicated"),
        "sidecars_associated": _int_val("sidecars_associated"),
        "sidecars_pending": _int_val("sidecars_pending"),
        "sidecar_conflicts": _int_val("sidecar_conflicts"),
        "errors": _int_val("errors"),
    }


def _require_scan_root(user: User) -> Path:
    problem = missing_library(user, for_admin=user.is_staff)
    if problem is not None:
        raise ValidationError(problem.message, code=problem.code)
    return Path(user.scan_directory)


def _resolve_or_400(
    scan_root: Path, raw_subdir: str, *, allow_empty: bool = False, create: bool = False
) -> Path:
    try:
        return resolve_user_subdir(
            scan_root, raw_subdir, allow_empty=allow_empty, create=create
        )
    except ArchiveSecurityError as exc:
        raise ValidationError(str(exc), code="invalid_subdir") from exc


def _validate_dest_subdir(raw_subdir: str) -> str:
    cleaned = raw_subdir.strip().replace("\\", "/")
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or any(part.startswith(".") for part in parts):
        raise ValidationError(
            "Destination subfolder cannot be empty or hidden.",
            code="invalid_subdir",
        )
    return cleaned


def _parse_int_field(
    raw: object, field: str, minimum: int = 0, maximum: int | None = None
) -> int:
    if not isinstance(raw, (int, str)):
        raise ValidationError(f"Invalid integer for {field}.", code="invalid_param")
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError(f"Invalid integer for {field}.", code="invalid_param")
    if value < minimum or (maximum is not None and value > maximum):
        raise ValidationError(f"{field} is out of range.", code="invalid_param")
    return value


def _safe_upload_paths(
    upload_dir: Path, upload_id: str, raw_name: str
) -> tuple[Path, Path, Path]:
    upload_root = upload_dir.resolve()
    raw_part = upload_root / f".{upload_id}.part"
    raw_meta = upload_root / f".{upload_id}.meta"
    raw_final = upload_root / raw_name
    for candidate in (raw_part, raw_meta, raw_final):
        if candidate.is_symlink():
            raise ValidationError("Symlink destination rejected.", code="invalid_path")
        if not candidate.resolve().is_relative_to(upload_root):
            raise ValidationError("Invalid upload destination.", code="invalid_path")
    return raw_part, raw_meta, raw_final


def _validate_upload_session(
    upload_dir: Path, part_path: Path, meta_path: Path, chunk_index: int
) -> None:
    if chunk_index == 0:
        if len(list(upload_dir.iterdir())) >= MAX_UPLOAD_DIR_FILES * 2:
            raise ValidationError(
                "Too many staged upload files.", code="upload_limit_exceeded"
            )
        return
    if not part_path.exists() or not meta_path.exists():
        raise ValidationError("Upload session not found.", code="missing_upload")
    expected_index = int(meta_path.read_text(encoding="utf-8").strip())
    if chunk_index != expected_index:
        raise ValidationError(
            "Out-of-order upload chunk rejected.", code="invalid_chunk_index"
        )


def _write_upload_chunk(
    part_path: Path,
    chunk_obj: UploadedFile,
    chunk_index: int,
) -> int:
    mode = "wb" if chunk_index == 0 else "ab"
    existing_size = 0 if chunk_index == 0 else part_path.stat().st_size
    written = 0
    header_checked = chunk_index > 0
    with part_path.open(mode) as fh:
        for block in chunk_obj.chunks():
            if not header_checked:
                if not block.startswith(ZIP_MAGIC_PREFIXES):
                    raise ValidationError(
                        "Uploaded file is not a valid ZIP archive.",
                        code="invalid_zip",
                    )
                header_checked = True
            written += len(block)
            if written > MAX_CHUNK_BYTES:
                raise ValidationError(
                    "Chunk exceeds maximum size.", code="chunk_too_large"
                )
            if existing_size + written > MAX_UPLOAD_ARCHIVE_BYTES:
                raise ValidationError(
                    "Archive exceeds maximum upload size.", code="upload_too_large"
                )
            fh.write(block)
    if not header_checked:
        raise ValidationError("Empty upload chunk rejected.", code="invalid_zip")
    return existing_size + written


class TakeoutStatusView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        parameters=[
            OpenApiParameter("source_subdir", OpenApiTypes.STR, required=False),
            OpenApiParameter("dest_subdir", OpenApiTypes.STR, required=False),
        ],
        responses=TakeoutStatusResponseSerializer,
    )
    def get(self, request: Request) -> Response:
        user = request_user(request)
        scan_root = _require_scan_root(user)
        source_subdir = str(request.query_params.get("source_subdir", "TakeoutInbox"))
        dest_subdir = _validate_dest_subdir(
            str(request.query_params.get("dest_subdir", "Takeout"))
        )
        source_dir = _resolve_or_400(scan_root, source_subdir, allow_empty=True)
        dest_dir = _resolve_or_400(scan_root, dest_subdir, allow_empty=False)
        zips = discover_takeout_zips(source_dir)
        try:
            state = load_state(dest_dir / ".takeout_import_state.json")
        except ArchiveSecurityError as exc:
            raise ValidationError(str(exc), code="invalid_state") from exc

        archives: list[dict[str, object]] = []
        total_size = 0
        completed_count = 0
        for zip_path in zips:
            zip_stat = zip_path.stat()
            total_size += zip_stat.st_size
            checkpoint = state.completed_zips.get(zip_path.name)
            is_done = (
                checkpoint is not None
                and checkpoint.errors == 0
                and checkpoint.size == zip_stat.st_size
                and checkpoint.mtime_ns == zip_stat.st_mtime_ns
            )
            if is_done:
                completed_count += 1
            if len(archives) < MAX_STATUS_ARCHIVES:
                archives.append(
                    {
                        "name": zip_path.name,
                        "size_bytes": zip_stat.st_size,
                        "completed": is_done,
                        "errors": checkpoint.errors if checkpoint is not None else 0,
                    }
                )

        payload = {
            "source_subdir": source_subdir.strip(),
            "dest_subdir": dest_subdir,
            "source_exists": source_dir.exists() and source_dir.is_dir(),
            "archive_count": len(zips),
            "total_size_bytes": total_size,
            "completed_count": completed_count,
            "remaining_count": len(zips) - completed_count,
            "payload_count": len(state.payloads),
            "source_paths_count": len(state.source_paths),
            "pending_sidecars": len(state.pending_sidecars),
            "allow_upload": bool(site_config.ALLOW_UPLOAD),
            "available_subdirs": _list_available_subdirs(scan_root),
            "last_job": _serialize_last_job(user),
            "archives": archives,
        }
        return Response(TakeoutStatusResponseSerializer(payload).data)


class TakeoutImportView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        request=TakeoutImportRequestSerializer,
        responses=JobStartedResponseSerializer,
    )
    def post(self, request: Request) -> Response:
        user = request_user(request)
        scan_root = _require_scan_root(user)
        body = parse_body(request, TakeoutImportRequestSerializer)
        dest_subdir = _validate_dest_subdir(str(body["dest_subdir"]))
        source_dir = _resolve_or_400(
            scan_root, str(body["source_subdir"]), allow_empty=True
        )
        dest_dir = _resolve_or_400(
            scan_root, dest_subdir, allow_empty=False, create=True
        )
        if source_dir == dest_dir:
            raise ValidationError(
                "Source and destination folders must be different.",
                code="invalid_subdir",
            )
        zips = discover_takeout_zips(source_dir)
        if not zips:
            raise ValidationError(
                "No .zip archives found in the selected source folder.",
                code="no_takeout_zips",
            )
        layout = cast(LayoutMode, body["layout"])
        job_options: dict[str, str | bool] = {
            "source_dir": str(source_dir),
            "dest_dir": str(dest_dir),
            "layout": layout,
            "keep_json": bool(body["keep_json"]),
            "delete_processed_zips": bool(body["delete_processed_zips"]),
            "force_replay": bool(body["force_replay"]),
            "scan_after_import": bool(body["scan_after_import"]),
        }
        return start_job(
            user,
            LongRunningJob.JOB_IMPORT_TAKEOUT,
            import_takeout_job,
            user,
            job_options,
            description="the Google Takeout import",
        )


class TakeoutUploadChunkView(APIView):
    permission_classes = (IsAuthenticated,)
    parser_classes = (MultiPartParser, FormParser)

    @extend_schema(
        request=None,
        responses=TakeoutUploadChunkResponseSerializer,
    )
    def post(self, request: Request) -> Response:
        if not site_config.ALLOW_UPLOAD:
            raise PermissionDenied("Uploading is not allowed.")
        user = request_user(request)
        scan_root = _require_scan_root(user)
        upload_dir = _resolve_or_400(scan_root, UPLOAD_SUBDIR, create=True)

        upload_id = str(request.data.get("upload_id", "")).strip()
        if not UPLOAD_ID_RE.fullmatch(upload_id):
            raise ValidationError("Invalid upload_id.", code="invalid_upload_id")

        raw_name = Path(str(request.data.get("filename", "")).strip()).name
        if not SAFE_ZIP_NAME_RE.fullmatch(raw_name):
            raise ValidationError(
                "Filename must be a valid .zip archive name.",
                code="invalid_filename",
            )

        total_chunks = _parse_int_field(
            request.data.get("total_chunks"), "total_chunks", 1, MAX_UPLOAD_CHUNKS
        )
        chunk_index = _parse_int_field(
            request.data.get("chunk_index"), "chunk_index", 0, total_chunks - 1
        )
        chunk_obj = request.FILES.get("chunk")
        if not isinstance(chunk_obj, UploadedFile):
            raise ValidationError("Missing chunk file.", code="missing_chunk")

        part_path, meta_path, final_path = _safe_upload_paths(
            upload_dir, upload_id, raw_name
        )
        _validate_upload_session(upload_dir, part_path, meta_path, chunk_index)

        try:
            size_bytes = _write_upload_chunk(part_path, chunk_obj, chunk_index)
        except ValidationError:
            if chunk_index == 0 and part_path.exists():
                part_path.unlink()
            raise

        completed = chunk_index + 1 == total_chunks
        if completed:
            os.replace(part_path, final_path)
            if meta_path.exists():
                meta_path.unlink()
        else:
            meta_path.write_text(str(chunk_index + 1), encoding="utf-8")

        payload = {
            "upload_id": upload_id,
            "filename": raw_name,
            "chunk_index": chunk_index,
            "total_chunks": total_chunks,
            "completed": completed,
            "source_subdir": UPLOAD_SUBDIR,
            "size_bytes": size_bytes,
        }
        return Response(TakeoutUploadChunkResponseSerializer(payload).data)

    @extend_schema(
        parameters=[OpenApiParameter("filename", OpenApiTypes.STR, required=True)],
        responses=TakeoutDeleteUploadResponseSerializer,
    )
    def delete(self, request: Request) -> Response:
        user = request_user(request)
        scan_root = _require_scan_root(user)
        upload_dir = _resolve_or_400(scan_root, UPLOAD_SUBDIR, allow_empty=False)
        raw_input = str(request.query_params.get("filename", "")).strip()
        raw_name = Path(raw_input).name
        if raw_input != raw_name or not SAFE_ZIP_NAME_RE.fullmatch(raw_name):
            raise ValidationError(
                "Filename must be a valid .zip archive name.",
                code="invalid_filename",
            )
        upload_root = upload_dir.resolve()
        candidate = upload_root / raw_name
        if candidate.is_symlink():
            raise ValidationError("Symlink target rejected.", code="invalid_path")
        if not candidate.resolve().is_relative_to(upload_root):
            raise ValidationError("Invalid upload target.", code="invalid_path")
        deleted = False
        if candidate.is_file():
            candidate.unlink()
            deleted = True
        payload = {"deleted": deleted, "filename": raw_name}
        return Response(TakeoutDeleteUploadResponseSerializer(payload).data)


class TakeoutConflictsView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        parameters=[OpenApiParameter("dest_subdir", OpenApiTypes.STR, required=False)],
        responses=TakeoutConflictsResponseSerializer,
    )
    def get(self, request: Request) -> Response:
        user = request_user(request)
        scan_root = _require_scan_root(user)
        dest_subdir = _validate_dest_subdir(
            str(request.query_params.get("dest_subdir", "Takeout"))
        )
        dest_dir = _resolve_or_400(scan_root, dest_subdir, allow_empty=False)
        dest_root = dest_dir.resolve()
        alt_dir = (dest_root / ".takeout_sidecars").resolve()
        try:
            state = load_state(dest_root / ".takeout_import_state.json")
        except ArchiveSecurityError as exc:
            raise ValidationError(str(exc), code="invalid_state") from exc

        conflicts: list[dict[str, object]] = []
        for rec in state.sidecars.values():
            rec_path = Path(rec.dest_path)
            if rec_path.is_symlink() or not rec_path.resolve().is_relative_to(alt_dir):
                continue
            payload_rec = state.payloads.get(rec.sha256)
            canonical_path = (
                Path(f"{payload_rec.dest_path}.json")
                if payload_rec is not None
                else Path()
            )
            c_title, c_desc = (
                _read_sidecar_summary(canonical_path, dest_root)
                if payload_rec is not None
                else ("", "")
            )
            p_title, p_desc = _read_sidecar_summary(rec_path, dest_root)
            conflicts.append(
                {
                    "series_id": rec.series_id,
                    "sidecar_path": rec.sidecar_path,
                    "target_path": rec.target_path,
                    "sha256": rec.sha256,
                    "canonical_title": c_title,
                    "preserved_title": p_title,
                    "canonical_description": c_desc,
                    "preserved_description": p_desc,
                    "preserved_file": rec_path.name,
                }
            )
            if len(conflicts) >= MAX_CONFLICTS_RESPONSE:
                break

        payload = {
            "dest_subdir": dest_subdir,
            "count": len(conflicts),
            "conflicts": conflicts,
        }
        return Response(TakeoutConflictsResponseSerializer(payload).data)
