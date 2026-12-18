"""Download Kaufland transactions and render printable HTML locally."""

from datetime import date
import hashlib
import json
import re
import shutil
from pathlib import Path

from playwright.sync_api import sync_playwright

from .api import transaction_id
from .dates import receipt_date, resolve_date_range
from .html import printable_documents


def receipt_name(ticket_id):
    return hashlib.sha256(ticket_id.encode()).hexdigest()


def summary_view(detail):
    store = detail.get("store") if isinstance(detail.get("store"), dict) else {}
    return {
        "id": transaction_id(detail),
        "date": receipt_date(detail).isoformat(),
        "timestamp": detail.get("timestamp"),
        "store": store.get("name"),
        "city": store.get("city"),
        "sum": detail.get("sum"),
        "saving": detail.get("saving"),
        "currency": detail.get("currency"),
        "items": len(detail.get("positions") or []),
    }


def receipt_destination(output, summary):
    purchased = receipt_date(summary).isoformat()
    ticket_id = summary.get("id")
    if not isinstance(ticket_id, str) or not ticket_id:
        ticket_id = transaction_id(summary)
    identifier = (
        ticket_id
        if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ticket_id)
        else receipt_name(ticket_id)
    )
    return Path(output) / purchased[:7] / purchased / f"{purchased}_{identifier}"


def summary_path(stem):
    return stem.with_name(f"{stem.name}_summary.json")


def save_receipt(stem, detail, summary):
    write_json(stem.with_suffix(".json"), detail)
    write_json(summary_path(stem), summary)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


PDF_HEADING_SCRIPT = """() => {
  const heading = document.createElement("h1");
  heading.textContent = "Supermarkt Kaufland – Kassenbon (Receipt)";
  heading.style.cssText = "font: bold 16px sans-serif; margin: 0 0 8px; color: #111";
  document.body.prepend(heading);
}"""


def _document_stem(destination, index):
    return (
        destination
        if index == 0
        else destination.with_name(f"{destination.name}-return-{index}")
    )


def render_receipt(context, detail, destination):
    """Render the purchase and, when present, refund lines as their own files."""
    documents = printable_documents(detail)
    for index, source in enumerate(documents):
        stem = _document_stem(destination, index)
        stem.with_suffix(".html").write_text(source, encoding="utf-8")
        page = context.new_page()
        try:
            page.set_content(source, wait_until="networkidle", timeout=30000)
            page.emulate_media(media="print")
            page.screenshot(
                path=str(stem.with_suffix(".jpg")),
                type="jpeg",
                quality=95,
                full_page=True,
            )
            page.evaluate(PDF_HEADING_SCRIPT)
            temporary = stem.with_suffix(".pdf.tmp")
            try:
                page.pdf(
                    path=str(temporary),
                    format="A4",
                    print_background=True,
                    margin={
                        "top": "10mm",
                        "bottom": "10mm",
                        "left": "10mm",
                        "right": "10mm",
                    },
                )
                temporary.replace(stem.with_suffix(".pdf"))
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        finally:
            page.close()


def renderer():
    return sync_playwright()


def create_context(browser):
    context = browser.new_context(
        viewport={"width": 480, "height": 800},
        device_scale_factor=2,
        java_script_enabled=False,
        service_workers="block",
    )

    def filter_request(route):
        if route.request.resource_type in {
            "image",
            "stylesheet",
            "font",
        } and route.request.url.startswith("https://"):
            route.continue_()
        else:
            route.abort()

    context.route("**/*", filter_request)
    return context


_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_")
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LEGACY_RECEIPT_PDF_RE = re.compile(r"^receipt(-return-\d+)?\.pdf$")


def _document_stems(stem, detail):
    documents = printable_documents(detail)
    return [_document_stem(stem, index) for index in range(len(documents))]


def _is_receipt_complete(stem, detail):
    if not stem.with_suffix(".json").is_file() or not summary_path(stem).is_file():
        return False
    for doc_stem in _document_stems(stem, detail):
        for suffix in (".html", ".jpg", ".pdf"):
            if not doc_stem.with_suffix(suffix).is_file():
                return False
    return True


def _copy_if_needed(src, dst, *, force=False):
    src = Path(src)
    dst = Path(dst)
    if dst.is_file() and src.samefile(dst):
        return False
    src_stat = src.stat()
    if not force and dst.is_file():
        dst_stat = dst.stat()
        if (
            dst_stat.st_size == src_stat.st_size
            and dst_stat.st_mtime_ns >= src_stat.st_mtime_ns
        ):
            return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    temporary = dst.with_suffix(dst.suffix + ".tmp")
    try:
        shutil.copy2(src, temporary)
        temporary.replace(dst)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return True


def _sync_receipt_pdfs(stem, detail, summary, pdf_output, *, force=False):
    purchased = receipt_date(summary)
    target_dir = Path(pdf_output) / f"{purchased.year:04d}" / f"{purchased.month:02d}"
    for doc_stem in _document_stems(stem, detail):
        pdf_path = doc_stem.with_suffix(".pdf")
        if pdf_path.is_file():
            _copy_if_needed(pdf_path, target_dir / pdf_path.name, force=force)


def _pdf_purchase_date(pdf_path):
    match = _DATE_PREFIX_RE.match(pdf_path.name)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            pass
    if _DATE_DIR_RE.match(pdf_path.parent.name):
        try:
            return date.fromisoformat(pdf_path.parent.name)
        except ValueError:
            pass
    for metadata_name in ("summary.json", "receipt.json"):
        metadata_path = pdf_path.parent / metadata_name
        if metadata_path.is_file():
            data = json.loads(metadata_path.read_text(encoding="utf-8"))
            return receipt_date(data)
    raise ValueError(f"Could not determine purchase date for PDF: {pdf_path}")


def _pdf_export_name(pdf_path, purchased):
    legacy = _LEGACY_RECEIPT_PDF_RE.match(pdf_path.name)
    if legacy:
        return_suffix = legacy.group(1) or ""
        return f"{purchased.isoformat()}_{pdf_path.parent.name}{return_suffix}.pdf"
    return pdf_path.name


class _LazyBrowserContext:
    def __init__(self):
        self._playwright_cm = None
        self._browser = None
        self._context = None

    def get(self):
        if self._context is None:
            self._playwright_cm = renderer()
            playwright = self._playwright_cm.__enter__()
            try:
                self._browser = playwright.chromium.launch()
                self._context = create_context(self._browser)
            except Exception:
                self.close()
                raise
        return self._context

    def close(self):
        if self._browser is not None:
            try:
                self._browser.close()
            finally:
                self._browser = None
        if self._playwright_cm is not None:
            try:
                self._playwright_cm.__exit__(None, None, None)
            finally:
                self._playwright_cm = None
        self._context = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def _cached_detail(output, stem, ticket_id):
    raw = stem.with_suffix(".json")
    legacy = output / receipt_name(ticket_id) / "receipt.json"
    previous_dated = output / stem.parent.name / raw.name
    return next((path for path in (raw, previous_dated, legacy) if path.exists()), None)


def download_receipts(
    api,
    output,
    *,
    overwrite=False,
    progress=print,
    period=None,
    since=None,
    until=None,
    pdf_output=None,
):
    """Download and export receipts, optionally selected by inclusive purchase dates."""
    dates = resolve_date_range(period=period, since=since, until=until)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    failures = []
    count = 0
    with _LazyBrowserContext() as browser_context:
        try:
            for transaction in api.iter_receipts(since=dates.since, until=dates.until):
                ticket_id = transaction_id(transaction)
                try:
                    summary = summary_view(transaction)
                    stem = receipt_destination(output, summary)
                    cached = _cached_detail(output, stem, ticket_id)
                    if cached is not None and not overwrite:
                        detail = json.loads(cached.read_text(encoding="utf-8"))
                        summary = summary_view(detail)
                        stem = receipt_destination(output, summary)
                        if _is_receipt_complete(stem, detail):
                            if pdf_output is not None:
                                _sync_receipt_pdfs(stem, detail, summary, pdf_output)
                            progress(f"Skipped existing receipt: {ticket_id}")
                            continue
                    else:
                        detail = transaction
                    save_receipt(stem, detail, summary)
                except Exception as exc:
                    failures.append({"id": ticket_id, "error": str(exc)})
                    progress(f"Failed receipt {ticket_id}: {exc}")
                    continue
                context = browser_context.get()
                try:
                    render_receipt(context, detail, stem)
                    if pdf_output is not None:
                        _sync_receipt_pdfs(
                            stem, detail, summary, pdf_output, force=True
                        )
                    count += 1
                    progress(f"Exported receipt {count}: {ticket_id}")
                except Exception as exc:
                    failures.append({"id": ticket_id, "error": str(exc)})
                    progress(f"Failed receipt {ticket_id}: {exc}")
        finally:
            write_json(output / "failures.json", failures)
    return count, failures


def convert_receipts(output, *, period=None, since=None, until=None, pdf_output=None):
    """Rebuild HTML, JPG and PDF from downloaded JSON without authentication."""
    dates = resolve_date_range(period=period, since=since, until=until)
    output = Path(output)
    paths = sorted(
        path
        for path in [*output.glob("*/*.json"), *output.glob("*/*/*.json")]
        if path.name != "summary.json" and not path.name.endswith("_summary.json")
    )
    if not paths:
        raise ValueError("No downloaded receipt JSON files found.")
    count = 0
    seen = set()
    with _LazyBrowserContext() as browser_context:
        for path in paths:
            detail = json.loads(path.read_text(encoding="utf-8"))
            metadata = (
                path.with_name("summary.json")
                if path.name == "receipt.json"
                else summary_path(path.with_suffix(""))
            )
            summary = (
                json.loads(metadata.read_text(encoding="utf-8"))
                if metadata.exists()
                else detail
            )
            if not dates.matches(summary):
                continue
            ticket_id = transaction_id(
                detail if isinstance(detail.get("id"), (str, int)) else summary
            )
            if ticket_id in seen:
                continue
            seen.add(ticket_id)
            try:
                summary = summary_view(detail)
            except ValueError:
                summary = {**summary, "id": ticket_id}
            stem = receipt_destination(output, summary)
            save_receipt(stem, detail, summary)
            render_receipt(browser_context.get(), detail, stem)
            if pdf_output is not None:
                _sync_receipt_pdfs(stem, detail, summary, pdf_output, force=True)
            count += 1
    return count


def export_pdfs(source, destination, *, period=None, since=None, until=None):
    """Copy receipt PDFs into a YYYY/MM folder structure without login or Chromium."""
    dates = resolve_date_range(period=period, since=since, until=until)
    source = Path(source)
    destination = Path(destination)
    if not source.exists():
        return 0
    if not source.is_dir():
        raise ValueError(f"Source is not a directory: {source}")
    copied = 0
    for pdf_path in sorted(source.rglob("*.pdf")):
        if not pdf_path.is_file():
            continue
        purchased = _pdf_purchase_date(pdf_path)
        if not dates.contains(purchased):
            continue
        target_name = _pdf_export_name(pdf_path, purchased)
        target = (
            destination
            / f"{purchased.year:04d}"
            / f"{purchased.month:02d}"
            / target_name
        )
        if _copy_if_needed(pdf_path, target):
            copied += 1
    return copied
