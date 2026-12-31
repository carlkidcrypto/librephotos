from __future__ import annotations

from rest_framework import serializers


class TakeoutArchiveItemSerializer(serializers.Serializer[dict[str, object]]):
    name = serializers.CharField()
    size_bytes = serializers.IntegerField()
    completed = serializers.BooleanField()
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
