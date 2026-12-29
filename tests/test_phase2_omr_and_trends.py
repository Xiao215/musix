from __future__ import annotations

import io
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from services.api.app import config as config_mod
from services.api.app import db as db_mod
from services.api.app.main import app
from services.mir_worker.omr_engine import render_synthetic_sheet_image, run_omr_pipeline
from services.mir_worker.score_parser import parse_score_bytes


def test_omr_extracts_grand_staff_notes_from_clean_and_shadowed_skewed_photos():
    # Treble steps: E4(0), G4(2), B4(4), D5(6), F5(8) ; Bass steps: G2(0), C3(3), E3(5), G3(7)
    clean_png = render_synthetic_sheet_image([0, 2, 4, 6, 8], [0, 3, 5, 7], skew_deg=0.0, add_shadow=False)
    res_clean = run_omr_pipeline(clean_png, "clean_scan.png", title="Clean Scan")

    assert res_clean.pages_processed == 1
    assert res_clean.staves_detected == 2
    assert res_clean.notes_extracted >= 7
    assert res_clean.confidence_score >= 70.0
    assert len(res_clean.preview_image_base64) > 200

    parsed = parse_score_bytes(res_clean.musicxml_bytes, "clean_scan.musicxml")
    assert parsed.title == "Clean Scan"
    assert len(parsed.notes) >= 7
    rh_notes = [n for n in parsed.notes if n.hand == "right"]
    lh_notes = [n for n in parsed.notes if n.hand == "left"]
    assert len(rh_notes) >= 4
    assert len(lh_notes) >= 3

    # Skewed (+2 deg) + uneven camera shadow photo
    photo_png = render_synthetic_sheet_image([0, 2, 4, 6, 8], [0, 3, 5, 7], skew_deg=2.0, add_shadow=True)
    res_photo = run_omr_pipeline(photo_png, "phone_photo.png", title="Phone Photo")
    assert res_photo.staves_detected == 2
    assert res_photo.notes_extracted >= 6


def test_omr_supports_pdf_sheet_upload():
    png_bytes = render_synthetic_sheet_image([2, 4, 6, 8], [0, 3, 5, 7])
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    pdf_buf = io.BytesIO()
    img.save(pdf_buf, format="PDF", resolution=150.0)

    res = run_omr_pipeline(pdf_buf.getvalue(), "etude_scan.pdf", title="PDF Etude")
    assert res.pages_processed == 1
    assert res.staves_detected == 2
    assert res.notes_extracted >= 6
    assert b"<score-partwise" in res.musicxml_bytes


def test_omr_rejects_blank_image_without_fabricating_notes_and_detects_hollow_half_notes():
    # Blank page must raise ValueError instead of fabricating fake C-major notes
    blank = Image.new("RGB", (800, 600), (255, 255, 255))
    buf = io.BytesIO()
    blank.save(buf, format="PNG")
    with pytest.raises(ValueError, match="No readable musical staves"):
        run_omr_pipeline(buf.getvalue(), "blank.png")

    # Hollow notehead half-notes survive hole-filling and are extracted
    hollow_png = render_synthetic_sheet_image(
        [0, 2, 4, 6], [0, 3], hollow_treble_indices={0, 2}
    )
    res_hollow = run_omr_pipeline(hollow_png, "hollow.png", title="Half Notes")
    assert res_hollow.notes_extracted >= 5


@pytest.mark.asyncio
async def test_phase2_omr_import_overlays_and_trends_api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/p2.db")
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Blank page returns HTTP 422 cleanly
        blank = Image.new("RGB", (400, 300), (255, 255, 255))
        blank_buf = io.BytesIO()
        blank.save(blank_buf, format="PNG")
        r_blank = await client.post(
            "/api/sheets/omr-import",
            files={"file": ("blank.png", blank_buf.getvalue(), "image/png")},
        )
        assert r_blank.status_code == 422

        png_bytes = render_synthetic_sheet_image([0, 2, 4, 6, 8], [0, 3, 5, 7])
        r_omr = await client.post(
            "/api/sheets/omr-import",
            files={"file": ("sheet_photo.png", png_bytes, "image/png")},
            data={"title": "Captured Study", "composer": "Student Scan", "genreProfile": "classical"},
        )
        assert r_omr.status_code == 200
        body = r_omr.json()
        assert body["work"]["title"] == "Captured Study"
        assert body["omr"]["stavesDetected"] == 2
        assert body["omr"]["notesExtracted"] >= 7
        work_id = body["work"]["id"]
        ed_id = body["edition"]["id"]

        # Reject invalid overlay layerType
        r_bad_ov = await client.post(
            f"/api/editions/{ed_id}/overlays",
            json={"layerType": "evil_type", "name": "Bad", "items": []},
        )
        assert r_bad_ov.status_code == 400

        # Create a non-destructive Vision expressive-marking overlay
        r_ov = await client.post(
            f"/api/editions/{ed_id}/overlays",
            json={
                "layerType": "reference_dynamics",
                "name": "Vision Markings",
                "source": "byok_vision",
                "items": [{"id": "v1", "measure": 1, "beat": 1, "label": "mf", "detail": "Opening dynamic"}],
            },
        )
        assert r_ov.status_code == 200
        assert r_ov.json()["overlay"]["name"] == "Vision Markings"

        # Verify source scan file exists, then verify delete_work removes BOTH canonical XML and source scan
        source_scan_file = tmp_path / "storage" / "sheets" / work_id / ed_id / "source.png"
        assert source_scan_file.exists()
        r_del = await client.delete(f"/api/works/{work_id}")
        assert r_del.status_code == 200
        assert not source_scan_file.exists()

        # Run two takes to test longitudinal trends endpoint
        works = (await client.get("/api/works")).json()["works"]
        seeded_ed = next(w["editions"][0]["id"] for w in works if w["title"] == "Lyric Etude in C Major")
        await client.post("/api/practice/demo-take", json={"editionId": seeded_ed, "scenario": "flat_dynamics"})
        await client.post("/api/practice/demo-take", json={"editionId": seeded_ed, "scenario": "expressive"})

        r_tr = await client.get(f"/api/practice/trends?editionId={seeded_ed}")
        assert r_tr.status_code == 200
        trends = r_tr.json()
        assert trends["summary"]["totalSessions"] == 2
        assert len(trends["points"]) == 2
        assert trends["summary"]["deltaOverall"] > 0
