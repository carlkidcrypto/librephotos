from __future__ import annotations

import io
import zipfile
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api.metadata.takeout_zip import ImportConfig, import_takeout_zips
from api.models import LongRunningJob, User
from api.views.takeout import (
    TakeoutConflictsView,
    TakeoutImportView,
    TakeoutStatusView,
    TakeoutUploadChunkView,
)


def _make_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Takeout/Google Photos/IMG_1.png", b"\x89PNG\r\n\x1a\nPAYLOAD")
    return buf.getvalue()


class TakeoutApiTests(TestCase):
    def setUp(self) -> None:
        self.factory = APIRequestFactory()
        self.tmp_dir = Path(self._create_temp_dir())
        self.scan_dir = self.tmp_dir / "library"
        self.scan_dir.mkdir(parents=True, exist_ok=True)
        self.inbox = self.scan_dir / "TakeoutInbox"
        self.inbox.mkdir(parents=True, exist_ok=True)
        (self.inbox / "takeout-20261230T000000Z-001.zip").write_bytes(_make_zip_bytes())
        self.user = User.objects.create_user(
            username="takeout_api_user",
            password="Password123!",
            scan_directory=str(self.scan_dir),
        )

    def _create_temp_dir(self) -> str:
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def test_status_returns_subdirs_archives_and_last_job(self) -> None:
        LongRunningJob.objects.create(
            job_id="takeout-job-1",
            started_by=self.user,
            job_type=LongRunningJob.JOB_IMPORT_TAKEOUT,
            finished=True,
            failed=False,
            result={
                "zips_processed": 1,
                "media_added": 10,
                "media_deduplicated": 1,
                "sidecars_associated": 11,
                "sidecar_conflicts": 1,
                "errors": 0,
            },
        )
        req = self.factory.get(
            "/api/takeout/status/",
            {"source_subdir": "TakeoutInbox", "dest_subdir": "Takeout"},
        )
        force_authenticate(req, user=self.user)
        resp = TakeoutStatusView.as_view()(req)
        assert resp.status_code == 200
        assert resp.data["archive_count"] == 1
        assert "TakeoutInbox" in resp.data["available_subdirs"]
        assert resp.data["last_job"]["media_added"] == 10
        assert resp.data["last_job"]["sidecar_conflicts"] == 1

    def test_status_and_import_reject_traversal_and_hidden_dest(self) -> None:
        req = self.factory.get(
            "/api/takeout/status/",
            {"source_subdir": "../outside", "dest_subdir": "Takeout"},
        )
        force_authenticate(req, user=self.user)
        assert TakeoutStatusView.as_view()(req).status_code == 400

        req_hidden = self.factory.post(
            "/api/takeout/import/",
            {"source_subdir": "TakeoutInbox", "dest_subdir": ".takeout_uploads"},
            format="json",
        )
        force_authenticate(req_hidden, user=self.user)
        assert TakeoutImportView.as_view()(req_hidden).status_code == 400

        req_same = self.factory.post(
            "/api/takeout/import/",
            {"source_subdir": "TakeoutInbox", "dest_subdir": "TakeoutInbox"},
            format="json",
        )
        force_authenticate(req_same, user=self.user)
        assert TakeoutImportView.as_view()(req_same).status_code == 400

    def test_chunked_upload_validates_zip_magic_and_order(self) -> None:
        with patch("api.views.takeout.site_config") as mock_cfg:
            mock_cfg.ALLOW_UPLOAD = True

            bad_req = self.factory.post(
                "/api/takeout/upload/",
                {
                    "upload_id": "abcdef123456",
                    "filename": "fake.zip",
                    "chunk_index": "0",
                    "total_chunks": "1",
                    "chunk": SimpleUploadedFile("fake.zip", b"NOT_A_ZIP_HEADER"),
                },
            )
            force_authenticate(bad_req, user=self.user)
            assert TakeoutUploadChunkView.as_view()(bad_req).status_code == 400

            zip_bytes = _make_zip_bytes()
            mid = len(zip_bytes) // 2
            req_0 = self.factory.post(
                "/api/takeout/upload/",
                {
                    "upload_id": "validupload1234",
                    "filename": "takeout-20261230T000000Z-001.zip",
                    "chunk_index": "0",
                    "total_chunks": "2",
                    "chunk": SimpleUploadedFile("part0", zip_bytes[:mid]),
                },
            )
            force_authenticate(req_0, user=self.user)
            resp_0 = TakeoutUploadChunkView.as_view()(req_0)
            assert resp_0.status_code == 200
            assert resp_0.data["completed"] is False

            req_replay = self.factory.post(
                "/api/takeout/upload/",
                {
                    "upload_id": "validupload1234",
                    "filename": "takeout-20261230T000000Z-001.zip",
                    "chunk_index": "0",
                    "total_chunks": "2",
                    "chunk": SimpleUploadedFile("part0", zip_bytes[:mid]),
                },
            )
            force_authenticate(req_replay, user=self.user)
            assert TakeoutUploadChunkView.as_view()(req_replay).status_code == 200

            req_1 = self.factory.post(
                "/api/takeout/upload/",
                {
                    "upload_id": "validupload1234",
                    "filename": "takeout-20261230T000000Z-001.zip",
                    "chunk_index": "1",
                    "total_chunks": "2",
                    "chunk": SimpleUploadedFile("part1", zip_bytes[mid:]),
                },
            )
            force_authenticate(req_1, user=self.user)
            resp_1 = TakeoutUploadChunkView.as_view()(req_1)
            assert resp_1.status_code == 200
            assert resp_1.data["completed"] is True
            final_zip = (
                self.scan_dir / ".takeout_uploads" / "takeout-20261230T000000Z-001.zip"
            )
            assert final_zip.read_bytes() == zip_bytes

            del_bad = self.factory.delete("/api/takeout/upload/?filename=../escape.zip")
            force_authenticate(del_bad, user=self.user)
            assert TakeoutUploadChunkView.as_view()(del_bad).status_code == 400

            del_ok = self.factory.delete(
                "/api/takeout/upload/?filename=takeout-20261230T000000Z-001.zip"
            )
            force_authenticate(del_ok, user=self.user)
            del_resp = TakeoutUploadChunkView.as_view()(del_ok)
            assert del_resp.status_code == 200
            assert del_resp.data["deleted"] is True
            assert not final_zip.exists()

    def test_conflicts_endpoint_returns_preserved_sidecar_details(self) -> None:
        dest_dir = self.scan_dir / "Takeout"
        dest_dir.mkdir()
        z1 = self.inbox / "takeout-20261230T010000Z-001.zip"
        z2 = self.inbox / "takeout-20261230T010000Z-002.zip"
        png = b"\x89PNG\r\n\x1a\nSHARED_BYTES"
        with zipfile.ZipFile(z1, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Takeout/Google Photos/Photos from 2026/A.png", png)
            zf.writestr(
                "Takeout/Google Photos/Photos from 2026/A.png.json",
                '{"title":"A.png","description":"Year desc","photoTakenTime":{"timestamp":"1767000001"}}',
            )
        with zipfile.ZipFile(z2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Takeout/Google Photos/Album/A_copy.png", png)
            zf.writestr(
                "Takeout/Google Photos/Album/A_copy.png.json",
                '{"title":"A_copy.png","description":"Album desc","photoTakenTime":{"timestamp":"1767000001"}}',
            )
        cfg = ImportConfig(
            dest_root=dest_dir,
            state_file=dest_dir / ".takeout_import_state.json",
            layout="shard",
        )
        import_takeout_zips([z1, z2], cfg)

        req = self.factory.get("/api/takeout/conflicts/", {"dest_subdir": "Takeout"})
        force_authenticate(req, user=self.user)
        resp = TakeoutConflictsView.as_view()(req)
        assert resp.status_code == 200
        assert resp.data["count"] == 1
        item = resp.data["conflicts"][0]
        assert item["canonical_description"] == "Year desc"
        assert item["preserved_description"] == "Album desc"
