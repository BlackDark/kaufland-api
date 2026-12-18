import json
import os
import stat
from datetime import date, datetime
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import pytest

from kaufland_api import KauflandApi, convert_receipts, download_receipts, export_pdfs
from kaufland_api.api import MissingLogin
from kaufland_api.archive import receipt_destination
from kaufland_api.cli import save_auth
from kaufland_api.dates import DateRange, receipt_date, resolve_date_range
from kaufland_api.html import printable_documents, receipt_html


def test_missing_login_has_useful_error():
    with pytest.raises(MissingLogin, match="login"):
        KauflandApi("de", "DE")._headers()


def test_pagination_and_overlapping_results():
    api = KauflandApi("de", "DE", "refresh", "user")
    api._page_size = 2
    api.transactions = Mock(
        side_effect=[
            {
                "transactions": [
                    {"id": "a", "timestamp": "2026-10-01"},
                    {"id": "b", "timestamp": "2026-10-02"},
                ],
                "totalCount": 3,
            },
            {
                "transactions": [
                    {"id": "b", "timestamp": "2026-10-02"},
                    {"id": "c", "timestamp": "2026-10-03"},
                ],
                "totalCount": 3,
            },
        ]
    )
    assert [ticket["id"] for ticket in api.iter_receipts()] == ["a", "b", "c"]
    assert api.transactions.call_args.kwargs == {"start": 2, "limit": 2}


def test_repeated_page_does_not_loop_forever():
    api = KauflandApi("de", "DE", "refresh", "user")
    api._page_size = 1
    api.transactions = Mock(
        return_value={
            "transactions": [{"id": "a", "timestamp": "2026-10-01"}],
            "totalCount": 10,
        }
    )
    with pytest.raises(ValueError, match="repeated"):
        list(api.iter_receipts())


def test_truncated_listing_is_reported():
    api = KauflandApi("de", "DE", "refresh", "user")
    api.transactions = Mock(return_value={"transactions": [], "totalCount": 4})
    with pytest.raises(ValueError, match="total"):
        list(api.iter_receipts())


def test_auth_file_is_private_and_replaced(tmp_path):
    api = KauflandApi("de", "DE", "first", "user-1")
    path = tmp_path / "auth.json"
    save_auth(path, api)
    api._refresh_token = "rotated"
    save_auth(path, api)
    saved = json.loads(path.read_text())
    assert saved["refresh_token"] == "rotated"
    assert saved["user_id"] == "user-1"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_originals_survive_render_failure_and_resume(tmp_path, monkeypatch):
    api = Mock()
    api.iter_receipts.return_value = [
        {
            "id": "../../escape",
            "timestamp": "2026-10-24T10:00:00+02:00",
            "positions": [{"name": "Milch", "total": 99}],
            "sum": 99,
        },
        {
            "id": "good",
            "timestamp": "2026-10-24T11:00:00+02:00",
            "positions": [],
            "sum": 0,
        },
    ]
    monkeypatch.setattr("kaufland_api.archive.renderer", MagicMock())
    render = Mock(side_effect=[ValueError("bad render"), None])
    monkeypatch.setattr("kaufland_api.archive.render_receipt", render)
    count, failures = download_receipts(api, tmp_path, progress=lambda _: None)
    assert count == 1
    assert failures[0]["id"] == "../../escape"
    assert (
        receipt_destination(tmp_path, {"id": "../../escape", "date": "2026-10-24"})
        .with_suffix(".json")
        .exists()
    )
    render.side_effect = None
    count, failures = download_receipts(api, tmp_path, progress=lambda _: None)
    assert (count, failures) == (2, [])


def test_calendar_presets():
    assert resolve_date_range(
        period="last-month", today=date(2026, 1, 10)
    ) == DateRange(date(2025, 12, 1), date(2025, 12, 31))


def test_inclusive_dates_and_epoch():
    dates = resolve_date_range(since="2026-10-01", until="2026-10-31")
    assert dates.matches({"timestamp": "2026-10-01T00:00:00+02:00"})
    assert dates.matches({"date": "2026-10-31"})
    assert not dates.matches({"timestamp": "2026-11-01"})
    epoch = datetime(2026, 10, 24, 12, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    assert receipt_date({"timestamp": epoch}) == date(2026, 10, 24)


def test_cli_rejects_invalid_filters_before_login(monkeypatch, capsys):
    from kaufland_api.cli import main

    monkeypatch.setattr(
        "sys.argv",
        ["kaufland", "download", "--period", "this-month", "--since", "2026-01-01"],
    )
    assert main() == 1
    assert "either period or since/until" in capsys.readouterr().err


def test_oauth_callback_checks_state():
    api = KauflandApi("de", "DE")
    api._oauth_state = "expected"
    assert (
        api._callback_code(
            "com.kaufland.kaufland://oauth/callback?state=expected&code=a%2Bb"
        )
        == "a+b"
    )
    with pytest.raises(MissingLogin, match="state"):
        api._callback_code(
            "com.kaufland.kaufland://oauth/callback?state=wrong&code=bad"
        )
    assert (
        api._callback_code("https://account.kaufland.com/?state=expected&code=bad")
        is None
    )


def test_refresh_http_errors_do_not_replace_token(monkeypatch):
    import requests

    response = Mock()
    response.raise_for_status.side_effect = requests.HTTPError("unauthorized")
    monkeypatch.setattr("kaufland_api.api.requests.post", Mock(return_value=response))
    api = KauflandApi("de", "DE", "existing", "user")
    with pytest.raises(requests.HTTPError):
        api._renew_token()
    assert api.refresh_token == "existing"


def test_html_escapes_item_names_and_formats_cents():
    document = receipt_html(
        {
            "id": "r1",
            "timestamp": "2026-10-24T10:00:00+02:00",
            "currency": "EUR",
            "sum": 199,
            "positions": [{"name": "<b>Äpfel</b>", "quantity": 2, "total": 199}],
            "refundPositions": [{"name": "Pfand", "total": -25}],
        }
    )
    assert "&lt;b&gt;Äpfel&lt;/b&gt;" in document
    assert "1,99" in document
    assert "<script>" not in document


def test_download_filters_and_writes_summary(tmp_path, monkeypatch):
    api = KauflandApi("de", "DE", "refresh", "user")
    api.transactions = Mock(
        return_value={
            "totalCount": 2,
            "transactions": [
                {
                    "id": "outside",
                    "timestamp": "2026-09-30",
                    "positions": [],
                    "sum": 10,
                },
                {
                    "id": "selected",
                    "timestamp": "2026-10-01T08:00:00+02:00",
                    "positions": [{"name": "Brot", "total": 250}],
                    "sum": 250,
                    "currency": "EUR",
                },
            ],
        }
    )
    monkeypatch.setattr("kaufland_api.archive.renderer", MagicMock())
    render = Mock()
    monkeypatch.setattr("kaufland_api.archive.render_receipt", render)
    assert download_receipts(
        api, tmp_path, since="2026-10-01", until="2026-10-31", progress=lambda _: None
    ) == (1, [])
    render.assert_called_once()
    saved = json.loads(
        (tmp_path / "2026-10/2026-10-01/2026-10-01_selected.json").read_text()
    )
    summary = json.loads(
        (tmp_path / "2026-10/2026-10-01/2026-10-01_selected_summary.json").read_text()
    )
    assert saved["positions"][0]["name"] == "Brot"
    assert summary["date"] == "2026-10-01"
    assert summary["items"] == 1


def _fake_render_receipt(_context, detail, destination):
    for index, source in enumerate(printable_documents(detail)):
        stem = (
            destination
            if index == 0
            else destination.with_name(f"{destination.name}-return-{index}")
        )
        stem.with_suffix(".html").write_text(source, encoding="utf-8")
        stem.with_suffix(".jpg").write_bytes(b"fake-jpg")
        stem.with_suffix(".pdf").write_bytes(f"pdf:{detail['id']}:{index}".encode())


def test_download_skips_complete_receipts_and_avoids_launching_browser(
    tmp_path, monkeypatch
):
    receipts_dir = tmp_path / "receipts"
    pdfs_dir = tmp_path / "pdfs"
    transaction = {
        "id": "r1",
        "timestamp": "2026-11-28T10:00:00+01:00",
        "positions": [{"name": "Milch", "total": 99}],
        "refundPositions": [{"name": "Pfand", "total": -25}],
        "sum": 74,
    }
    api = Mock()
    api.iter_receipts.return_value = [transaction]

    renderer_mock = MagicMock()
    monkeypatch.setattr("kaufland_api.archive.renderer", renderer_mock)
    render_mock = Mock(side_effect=_fake_render_receipt)
    monkeypatch.setattr("kaufland_api.archive.render_receipt", render_mock)

    # First run renders and exports PDFs (including -return-1)
    assert download_receipts(
        api, receipts_dir, progress=lambda _: None, pdf_output=pdfs_dir
    ) == (1, [])
    assert renderer_mock.call_count == 1
    assert render_mock.call_count == 1
    assert (pdfs_dir / "2026/11/2026-11-28_r1.pdf").is_file()
    assert (pdfs_dir / "2026/11/2026-11-28_r1-return-1.pdf").is_file()

    # Remove exported PDFs; second run skips rendering & Chromium, but re-syncs PDFs
    (pdfs_dir / "2026/11/2026-11-28_r1.pdf").unlink()
    (pdfs_dir / "2026/11/2026-11-28_r1-return-1.pdf").unlink()
    renderer_mock.reset_mock()
    render_mock.reset_mock()

    assert download_receipts(
        api, receipts_dir, progress=lambda _: None, pdf_output=pdfs_dir
    ) == (0, [])
    renderer_mock.assert_not_called()
    render_mock.assert_not_called()
    assert (pdfs_dir / "2026/11/2026-11-28_r1.pdf").is_file()
    assert (pdfs_dir / "2026/11/2026-11-28_r1-return-1.pdf").is_file()

    # If a return PDF is missing from archive, receipt is considered incomplete
    stem = receipt_destination(receipts_dir, {"id": "r1", "date": "2026-11-28"})
    stem.with_name(f"{stem.name}-return-1.pdf").unlink()
    assert download_receipts(
        api, receipts_dir, progress=lambda _: None, pdf_output=pdfs_dir
    ) == (1, [])
    assert renderer_mock.call_count == 1
    assert render_mock.call_count == 1


def test_download_same_day_multiple_receipts_and_overwrite(tmp_path, monkeypatch):
    receipts_dir = tmp_path / "receipts"
    first = {
        "id": "morning",
        "timestamp": "2026-11-28T09:00:00+01:00",
        "positions": [{"name": "Brot", "total": 200}],
        "sum": 200,
    }
    second = {
        "id": "evening",
        "timestamp": "2026-11-28T18:30:00+01:00",
        "positions": [{"name": "Käse", "total": 350}],
        "sum": 350,
    }
    api = Mock()
    api.iter_receipts.return_value = [first]

    renderer_mock = MagicMock()
    monkeypatch.setattr("kaufland_api.archive.renderer", renderer_mock)
    render_mock = Mock(side_effect=_fake_render_receipt)
    monkeypatch.setattr("kaufland_api.archive.render_receipt", render_mock)

    assert download_receipts(api, receipts_dir, progress=lambda _: None) == (1, [])
    assert render_mock.call_count == 1

    # Second purchase on the exact same day must NOT be missed
    api.iter_receipts.return_value = [first, second]
    renderer_mock.reset_mock()
    render_mock.reset_mock()

    assert download_receipts(api, receipts_dir, progress=lambda _: None) == (1, [])
    assert renderer_mock.call_count == 1
    assert render_mock.call_count == 1
    assert render_mock.call_args.args[1]["id"] == "evening"
    assert (receipts_dir / "2026-11/2026-11-28/2026-11-28_evening.pdf").is_file()

    # overwrite=True re-renders both receipts
    render_mock.reset_mock()
    assert download_receipts(
        api, receipts_dir, overwrite=True, progress=lambda _: None
    ) == (2, [])
    assert render_mock.call_count == 2


def test_export_pdfs_layouts_filtering_and_idempotency(tmp_path):
    source = tmp_path / "receipts"
    dest = tmp_path / "pdfs"

    # Canonical layout (main + return)
    canonical_dir = source / "2026-11/2026-11-28"
    canonical_dir.mkdir(parents=True)
    main_pdf = canonical_dir / "2026-11-28_abc.pdf"
    return_pdf = canonical_dir / "2026-11-28_abc-return-1.pdf"
    main_pdf.write_bytes(b"main-v1")
    return_pdf.write_bytes(b"return-v1")

    # Previous dated layout
    prev_dir = source / "2026-10-05"
    prev_dir.mkdir(parents=True)
    (prev_dir / "2026-10-05_old.pdf").write_bytes(b"old-pdf")

    # Legacy hashed layout
    legacy_dir = source / "deadbeef"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "summary.json").write_text(
        json.dumps({"id": "legacy-1", "date": "2025-12-31"}), encoding="utf-8"
    )
    (legacy_dir / "receipt.pdf").write_bytes(b"legacy-pdf")

    # Date-filtered export
    assert export_pdfs(source, dest, since="2026-11-01", until="2026-11-30") == 2
    assert (dest / "2026/11/2026-11-28_abc.pdf").read_bytes() == b"main-v1"
    assert (dest / "2026/11/2026-11-28_abc-return-1.pdf").read_bytes() == b"return-v1"
    assert not (dest / "2026/10").exists()
    assert not (dest / "2025/12").exists()

    # Full export skips already up-to-date November files and copies the rest
    assert export_pdfs(source, dest) == 2
    assert (dest / "2026/10/2026-10-05_old.pdf").read_bytes() == b"old-pdf"
    assert (dest / "2025/12/2025-12-31_deadbeef.pdf").read_bytes() == b"legacy-pdf"

    # Repeat run copies nothing
    assert export_pdfs(source, dest) == 0

    # Updating source triggers re-copy
    main_pdf.write_bytes(b"main-v2-updated")
    future_ns = main_pdf.stat().st_mtime_ns + 1_000_000_000
    os.utime(main_pdf, ns=(future_ns, future_ns))
    assert export_pdfs(source, dest) == 1
    assert (dest / "2026/11/2026-11-28_abc.pdf").read_bytes() == b"main-v2-updated"

    # Missing source directory returns 0; non-directory raises ValueError
    assert export_pdfs(tmp_path / "does-not-exist", dest) == 0
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not a directory"):
        export_pdfs(not_a_dir, dest)

    # Exporting a directory onto itself is a no-op
    assert export_pdfs(dest, dest) == 0


def test_convert_receipts_syncs_pdfs_and_lazy_browser(tmp_path, monkeypatch):
    receipts_dir = tmp_path / "receipts"
    pdfs_dir = tmp_path / "pdfs"
    day_dir = receipts_dir / "2026-10/2026-10-15"
    day_dir.mkdir(parents=True)
    detail = {
        "id": "conv1",
        "timestamp": "2026-10-15T12:00:00+02:00",
        "positions": [{"name": "Apfel", "total": 150}],
        "sum": 150,
    }
    (day_dir / "2026-10-15_conv1.json").write_text(json.dumps(detail), encoding="utf-8")

    renderer_mock = MagicMock()
    monkeypatch.setattr("kaufland_api.archive.renderer", renderer_mock)
    monkeypatch.setattr("kaufland_api.archive.render_receipt", _fake_render_receipt)

    # Non-matching range should not launch Chromium
    assert (
        convert_receipts(
            receipts_dir,
            since="2026-11-01",
            until="2026-11-30",
            pdf_output=pdfs_dir,
        )
        == 0
    )
    renderer_mock.assert_not_called()

    # Matching range renders and syncs PDF
    assert (
        convert_receipts(
            receipts_dir,
            since="2026-10-01",
            until="2026-10-31",
            pdf_output=pdfs_dir,
        )
        == 1
    )
    assert renderer_mock.call_count == 1
    assert (pdfs_dir / "2026/10/2026-10-15_conv1.pdf").is_file()


def test_cli_export_pdfs_and_pdf_output_flags(tmp_path, monkeypatch, capsys):
    from kaufland_api.cli import main

    source = tmp_path / "receipts"
    dest = tmp_path / "pdfs"
    day_dir = source / "2026-11/2026-11-28"
    day_dir.mkdir(parents=True)
    (day_dir / "2026-11-28_cli1.pdf").write_bytes(b"cli-pdf")

    monkeypatch.setattr(
        "sys.argv",
        [
            "kaufland",
            "export-pdfs",
            "--input",
            str(source),
            "--output",
            str(dest),
            "--since",
            "2026-11-01",
            "--until",
            "2026-11-30",
        ],
    )
    assert main() == 0
    assert "Exported 1 PDFs" in capsys.readouterr().out
    assert (dest / "2026/11/2026-11-28_cli1.pdf").read_bytes() == b"cli-pdf"

    # --no-pdf-export passes pdf_output=None to convert_receipts
    convert_mock = Mock(return_value=0)
    monkeypatch.setattr("kaufland_api.cli.convert_receipts", convert_mock)
    monkeypatch.setattr(
        "sys.argv",
        ["kaufland", "convert", "--output", str(source), "--no-pdf-export"],
    )
    assert main() == 0
    assert convert_mock.call_args.kwargs["pdf_output"] is None

    # --pdf-output passes custom path to convert_receipts
    monkeypatch.setattr(
        "sys.argv",
        [
            "kaufland",
            "convert",
            "--output",
            str(source),
            "--pdf-output",
            str(dest),
        ],
    )
    assert main() == 0
    assert convert_mock.call_args.kwargs["pdf_output"] == dest
