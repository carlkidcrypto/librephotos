from __future__ import annotations

import io
import zipfile
from pathlib import Path

from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api.metadata.takeout_zip import ImportConfig, import_takeout_zips
from api.models import LongRunningJob, User
from api.views.takeout import (
    TakeoutConflictsView,
    TakeoutImportView,
    TakeoutStatusView,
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
