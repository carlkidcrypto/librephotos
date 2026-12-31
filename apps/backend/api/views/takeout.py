from __future__ import annotations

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
    TakeoutImportRequestSerializer,
    TakeoutStatusResponseSerializer,
    TakeoutUploadChunkResponseSerializer,
)

UPLOAD_SUBDIR = ".takeout_uploads"
UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
SAFE_ZIP_NAME_RE = re.compile(r"^[A-Za-z0-9._() -]{1,200}\.zip$", re.IGNORECASE)
MAX_CHUNK_BYTES = 32 * 1024 * 1024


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


def _parse_int_field(raw: object, field: str, minimum: int = 0) -> int:
    if not isinstance(raw, (int, str)):
        raise ValidationError(f"Invalid integer for {field}.", code="invalid_param")
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError(f"Invalid integer for {field}.", code="invalid_param")
    if value < minimum:
        raise ValidationError(f"{field} must be >= {minimum}.", code="invalid_param")
    return value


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
        dest_subdir = str(request.query_params.get("dest_subdir", "Takeout"))
        source_dir = _resolve_or_400(scan_root, source_subdir, allow_empty=True)
        dest_dir = _resolve_or_400(scan_root, dest_subdir, allow_empty=False)
        zips = discover_takeout_zips(source_dir)
        state = load_state(dest_dir / ".takeout_import_state.json")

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
            "dest_subdir": dest_subdir.strip(),
            "source_exists": source_dir.exists() and source_dir.is_dir(),
            "archive_count": len(zips),
            "total_size_bytes": total_size,
            "completed_count": completed_count,
            "remaining_count": len(zips) - completed_count,
            "payload_count": len(state.payloads),
            "source_paths_count": len(state.source_paths),
            "pending_sidecars": len(state.pending_sidecars),
            "allow_upload": bool(site_config.ALLOW_UPLOAD),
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
        source_dir = _resolve_or_400(
            scan_root, str(body["source_subdir"]), allow_empty=True
        )
        dest_dir = _resolve_or_400(
            scan_root, str(body["dest_subdir"]), allow_empty=False, create=True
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

        chunk_index = _parse_int_field(
            request.data.get("chunk_index"), "chunk_index", 0
        )
        total_chunks = _parse_int_field(
            request.data.get("total_chunks"), "total_chunks", 1
        )
        if chunk_index >= total_chunks:
            raise ValidationError(
                "chunk_index must be less than total_chunks.",
                code="invalid_chunk_index",
            )

        chunk_obj = request.FILES.get("chunk")
        if not isinstance(chunk_obj, UploadedFile):
            raise ValidationError("Missing chunk file.", code="missing_chunk")
        if chunk_obj.size is not None and chunk_obj.size > MAX_CHUNK_BYTES:
            raise ValidationError("Chunk exceeds maximum size.", code="chunk_too_large")

        part_path = (upload_dir / f".{upload_id}.part").resolve()
        final_path = (upload_dir / raw_name).resolve()
        if not part_path.is_relative_to(upload_dir) or not final_path.is_relative_to(
            upload_dir
        ):
            raise ValidationError("Invalid upload destination.", code="invalid_path")
        if part_path.is_symlink() or final_path.is_symlink():
            raise ValidationError("Symlink destination rejected.", code="invalid_path")

        mode = "wb" if chunk_index == 0 else "ab"
        if chunk_index > 0 and not part_path.exists():
            raise ValidationError("Upload session not found.", code="missing_upload")
        with part_path.open(mode) as fh:
            for block in chunk_obj.chunks():
                fh.write(block)

        completed = chunk_index + 1 == total_chunks
        target_path = part_path
        if completed:
            os.replace(part_path, final_path)
            target_path = final_path

        payload = {
            "upload_id": upload_id,
            "filename": raw_name,
            "chunk_index": chunk_index,
            "total_chunks": total_chunks,
            "completed": completed,
            "source_subdir": UPLOAD_SUBDIR,
            "size_bytes": target_path.stat().st_size,
        }
        return Response(TakeoutUploadChunkResponseSerializer(payload).data)
