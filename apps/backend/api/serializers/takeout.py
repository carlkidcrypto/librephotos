from __future__ import annotations

from rest_framework import serializers


class TakeoutArchiveItemSerializer(serializers.Serializer[dict[str, object]]):
    name = serializers.CharField()
    size_bytes = serializers.IntegerField()
    completed = serializers.BooleanField()
    errors = serializers.IntegerField()


class TakeoutLastJobSerializer(serializers.Serializer[dict[str, object]]):
    job_id = serializers.CharField()
    finished_at = serializers.CharField(allow_null=True)
    failed = serializers.BooleanField()
    zips_processed = serializers.IntegerField()
    zips_skipped = serializers.IntegerField()
    zips_deleted = serializers.IntegerField()
    media_added = serializers.IntegerField()
    media_deduplicated = serializers.IntegerField()
    sidecars_associated = serializers.IntegerField()
    sidecars_pending = serializers.IntegerField()
    sidecar_conflicts = serializers.IntegerField()
    errors = serializers.IntegerField()


class TakeoutStatusResponseSerializer(serializers.Serializer[dict[str, object]]):
    source_subdir = serializers.CharField()
    dest_subdir = serializers.CharField()
    source_exists = serializers.BooleanField()
    archive_count = serializers.IntegerField()
    total_size_bytes = serializers.IntegerField()
    completed_count = serializers.IntegerField()
    remaining_count = serializers.IntegerField()
    payload_count = serializers.IntegerField()
    source_paths_count = serializers.IntegerField()
    pending_sidecars = serializers.IntegerField()
    allow_upload = serializers.BooleanField()
    available_subdirs = serializers.ListField(child=serializers.CharField())
    last_job = TakeoutLastJobSerializer(allow_null=True)
    archives = TakeoutArchiveItemSerializer(many=True)


class TakeoutImportRequestSerializer(serializers.Serializer[dict[str, object]]):
    source_subdir = serializers.CharField(
        required=False, allow_blank=True, default="TakeoutInbox"
    )
    dest_subdir = serializers.CharField(
        required=False, allow_blank=True, default="Takeout"
    )
    layout = serializers.ChoiceField(
        choices=("shard", "relative"), required=False, default="shard"
    )
    keep_json = serializers.BooleanField(required=False, default=True)
    delete_processed_zips = serializers.BooleanField(required=False, default=False)
    force_replay = serializers.BooleanField(required=False, default=False)
    scan_after_import = serializers.BooleanField(required=False, default=True)


class TakeoutUploadChunkResponseSerializer(serializers.Serializer[dict[str, object]]):
    upload_id = serializers.CharField()
    filename = serializers.CharField()
    chunk_index = serializers.IntegerField()
    total_chunks = serializers.IntegerField()
    completed = serializers.BooleanField()
    source_subdir = serializers.CharField()
    size_bytes = serializers.IntegerField()


class TakeoutConflictItemSerializer(serializers.Serializer[dict[str, object]]):
    series_id = serializers.CharField()
    sidecar_path = serializers.CharField()
    target_path = serializers.CharField()
    sha256 = serializers.CharField()
    canonical_title = serializers.CharField()
    preserved_title = serializers.CharField()
    canonical_description = serializers.CharField()
    preserved_description = serializers.CharField()
    preserved_file = serializers.CharField()


class TakeoutConflictsResponseSerializer(serializers.Serializer[dict[str, object]]):
    dest_subdir = serializers.CharField()
    count = serializers.IntegerField()
    conflicts = TakeoutConflictItemSerializer(many=True)


class TakeoutDeleteUploadResponseSerializer(serializers.Serializer[dict[str, object]]):
    deleted = serializers.BooleanField()
    filename = serializers.CharField()
