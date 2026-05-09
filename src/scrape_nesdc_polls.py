#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urljoin, urlparse

import fitz
import requests
from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.nesdc.go.kr"
LIST_URL = (
    f"{BASE_URL}/portal/bbs/B0000005/list.do"
    "?menuNo=200467&searchTime=&sdate=&edate=&pdate="
    "&pollGubuncd=&searchCnd=&searchWrd=&pageIndex=1"
)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)
ATTACHMENT_KIND_MAP = {
    "전체질문지 자료": "questionnaire",
    "결과분석 자료": "result",
}
VIEW_CALL_RE = re.compile(
    r"view\('([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\)"
)
CONTROL_CHARS_RE = re.compile(r"[\u0000-\u001f\u007f]")
SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class PollSummary:
    rank: int
    ntt_id: str
    registration_no: str
    polling_org: str
    sponsor: str
    survey_method: str
    sample_frame: str
    poll_name: str
    registered_at: str
    province: str
    detail_url: str


@dataclass
class PollField:
    ntt_id: str
    section: str
    row_order: int
    field_label: str
    field_sub_label: str
    value: str


@dataclass
class AttachmentRecord:
    ntt_id: str
    section_label: str
    attachment_kind: str
    attachment_index: int
    original_filename: str
    download_url: str
    is_downloadable: bool
    availability_note: str
    download_status: str = "pending"
    local_pdf_path: str = ""
    download_error: str = ""


@dataclass
class PdfExtractSummary:
    ntt_id: str
    attachment_kind: str
    attachment_index: int
    pdf_filename: str
    page_count: int
    block_count: int
    table_count: int
    block_csv_path: str
    table_csv_path: str
    extract_status: str
    extract_error: str = ""


@dataclass
class CombinedResultRow:
    ntt_id: str
    registration_no: str
    registered_at: str
    poll_name: str
    polling_org: str
    sponsor: str
    province: str
    result_pdf_filename: str
    page_number: int
    source_type: str
    block_number: int
    table_number: int
    row_number: int
    column_number: int
    text: str


def clean_text(value: str) -> str:
    if not value:
        return ""
    value = value.replace("\xa0", " ")
    value = SURROGATE_RE.sub(" ", value)
    value = CONTROL_CHARS_RE.sub(" ", value)
    value = WHITESPACE_RE.sub(" ", value)
    return value.strip()


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": LIST_URL,
        }
    )
    return session


def build_list_url(page_index: int) -> str:
    return (
        f"{BASE_URL}/portal/bbs/B0000005/list.do"
        f"?menuNo=200467&searchTime=&sdate=&edate=&pdate="
        f"&pollGubuncd=&searchCnd=&searchWrd=&pageIndex={page_index}"
    )


def fetch_text(session: requests.Session, url: str) -> str:
    response = session.get(url, timeout=60)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding or "utf-8"
    return response.text


def fetch_bytes(session: requests.Session, url: str) -> bytes:
    response = session.get(url, timeout=120)
    response.raise_for_status()
    return response.content


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def write_text(path: Path, text: str) -> None:
    ensure_parent(path)
    path.write_text(text, encoding="utf-8")


def write_csv(path: Path, rows: Iterable[dict[str, object]], fieldnames: list[str]) -> None:
    ensure_parent(path)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def build_download_url(atch_file_id: str, file_sn: str, bbs_id: str, bbs_key: str) -> str:
    return (
        f"{BASE_URL}/portal/cmm/fms/FileDown.do"
        f"?atchFileId={atch_file_id}"
        f"&fileSn={file_sn}"
        f"&bbsId={bbs_id}"
        f"&bbsKey={bbs_key}"
    )


def parse_list_page(html: str, limit: int) -> list[PollSummary]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[PollSummary] = []
    for rank, anchor in enumerate(soup.select("div.grid > a.row.tr"), start=1):
        columns = anchor.find_all("span", class_="col", recursive=False)
        if len(columns) < 8:
            continue
        href = urljoin(BASE_URL, anchor.get("href", ""))
        ntt_id = parse_qs(urlparse(href).query).get("nttId", [""])[0]
        values = [clean_text(" ".join(col.stripped_strings)) for col in columns[:8]]
        rows.append(
            PollSummary(
                rank=rank,
                ntt_id=ntt_id,
                registration_no=values[0],
                polling_org=values[1],
                sponsor=values[2],
                survey_method=values[3],
                sample_frame=values[4],
                poll_name=values[5],
                registered_at=values[6],
                province=values[7],
                detail_url=href,
            )
        )
        if len(rows) >= limit:
            break
    return rows


def parse_list_page_all(html: str) -> list[PollSummary]:
    return parse_list_page(html, limit=10_000)


def parse_iso_date(value: str) -> date:
    return date.fromisoformat(value)


def collect_polls_in_date_range(
    session: requests.Session,
    output_root: Path,
    start_date: date,
    end_date: date,
    sleep_seconds: float,
    max_pages: int,
) -> list[PollSummary]:
    polls: list[PollSummary] = []
    rank_counter = 1

    for page_index in range(1, max_pages + 1):
        list_url = build_list_url(page_index)
        logging.info("Scanning list page %s", page_index)
        list_html = fetch_text(session, list_url)
        write_text(output_root / "html" / "list_pages" / f"page_{page_index}.html", list_html)

        page_rows = parse_list_page_all(list_html)
        if not page_rows:
            break

        for row in page_rows:
            registered_date = parse_iso_date(row.registered_at)
            if start_date <= registered_date <= end_date:
                row.rank = rank_counter
                rank_counter += 1
                polls.append(row)

        oldest_date_on_page = parse_iso_date(page_rows[-1].registered_at)
        if oldest_date_on_page < start_date:
            break

        time.sleep(sleep_seconds)

    deduped: list[PollSummary] = []
    seen_ntt_ids: set[str] = set()
    for poll in polls:
        if poll.ntt_id in seen_ntt_ids:
            continue
        seen_ntt_ids.add(poll.ntt_id)
        deduped.append(poll)
    return deduped


def parse_attachment_row(
    poll_id: str,
    section_label: str,
    cell: Tag,
) -> list[AttachmentRecord]:
    attachment_kind = ATTACHMENT_KIND_MAP.get(section_label, "")
    if not attachment_kind:
        return []

    note = clean_text(" ".join(node.get_text(" ", strip=True) for node in cell.select("p.noti")))
    anchors = cell.select("a.ico_pdf")
    records: list[AttachmentRecord] = []

    if not anchors:
        records.append(
            AttachmentRecord(
                ntt_id=poll_id,
                section_label=section_label,
                attachment_kind=attachment_kind,
                attachment_index=1,
                original_filename="",
                download_url="",
                is_downloadable=False,
                availability_note=note,
                download_status="not_listed",
            )
        )
        return records

    for index, anchor in enumerate(anchors, start=1):
        onclick = anchor.get("onclick", "")
        match = VIEW_CALL_RE.search(onclick)
        if not match:
            records.append(
                AttachmentRecord(
                    ntt_id=poll_id,
                    section_label=section_label,
                    attachment_kind=attachment_kind,
                    attachment_index=index,
                    original_filename=clean_text(anchor.get_text(" ", strip=True)),
                    download_url="",
                    is_downloadable=False,
                    availability_note=note,
                    download_status="parse_error",
                    download_error=f"Unable to parse download parameters: {onclick}",
                )
            )
            continue

        records.append(
            AttachmentRecord(
                ntt_id=poll_id,
                section_label=section_label,
                attachment_kind=attachment_kind,
                attachment_index=index,
                original_filename=clean_text(anchor.get_text(" ", strip=True)),
                download_url=build_download_url(*match.groups()),
                is_downloadable=True,
                availability_note=note,
            )
        )
    return records


def parse_detail_page(html: str, poll_id: str) -> tuple[list[PollField], list[AttachmentRecord]]:
    soup = BeautifulSoup(html, "lxml")
    fields: list[PollField] = []
    attachments: list[AttachmentRecord] = []

    relevant_tables = soup.select("table.table.view")

    row_order = 0
    current_section = ""
    for table in relevant_tables:
        for row in table.find_all("tr"):
            headers = [clean_text(th.get_text(" ", strip=True)) for th in row.find_all("th")]
            cells = row.find_all("td")
            if not cells:
                if len(headers) == 1 and headers[0]:
                    current_section = headers[0]
                continue

            row_order += 1
            section = current_section
            field_label = headers[0] if headers else ""
            field_sub_label = " / ".join(item for item in headers[1:] if item)

            for cell in cells:
                value = clean_text(cell.get_text(" ", strip=True))
                fields.append(
                    PollField(
                        ntt_id=poll_id,
                        section=section,
                        row_order=row_order,
                        field_label=field_label,
                        field_sub_label=field_sub_label,
                        value=value,
                    )
                )
                attachments.extend(parse_attachment_row(poll_id, field_label, cell))

    return fields, attachments


def local_pdf_path(output_root: Path, attachment: AttachmentRecord) -> Path:
    filename = (
        f"poll_{attachment.ntt_id}_{attachment.attachment_kind}_{attachment.attachment_index:02d}.pdf"
    )
    return output_root / "raw_pdfs" / attachment.ntt_id / filename


def download_attachment(
    session: requests.Session,
    output_root: Path,
    attachment: AttachmentRecord,
) -> None:
    if not attachment.is_downloadable or not attachment.download_url:
        if attachment.download_status == "pending":
            attachment.download_status = "not_downloadable"
        return

    target_path = local_pdf_path(output_root, attachment)
    ensure_parent(target_path)

    if target_path.exists():
        attachment.local_pdf_path = str(target_path)
        attachment.download_status = "cached"
        return

    content = fetch_bytes(session, attachment.download_url)
    if not content.lstrip().startswith(b"%PDF"):
        raise ValueError("Downloaded content is not a PDF payload.")

    target_path.write_bytes(content)
    attachment.local_pdf_path = str(target_path)
    attachment.download_status = "downloaded"


def extract_pdf(
    pdf_path: Path,
    output_root: Path,
    attachment: AttachmentRecord,
) -> PdfExtractSummary:
    doc = fitz.open(pdf_path)
    block_rows: list[dict[str, object]] = []
    table_rows: list[dict[str, object]] = []
    table_count = 0

    for page_number, page in enumerate(doc, start=1):
        for block_number, block in enumerate(page.get_text("blocks"), start=1):
            x0, y0, x1, y1, text, *_ = block
            normalized_text = clean_text(text)
            if not normalized_text:
                continue
            block_rows.append(
                {
                    "ntt_id": attachment.ntt_id,
                    "attachment_kind": attachment.attachment_kind,
                    "attachment_index": attachment.attachment_index,
                    "pdf_filename": pdf_path.name,
                    "page_number": page_number,
                    "block_number": block_number,
                    "x0": round(x0, 2),
                    "y0": round(y0, 2),
                    "x1": round(x1, 2),
                    "y1": round(y1, 2),
                    "text": normalized_text,
                }
            )

        tables = page.find_tables()
        for table_number, table in enumerate(tables.tables, start=1):
            table_count += 1
            extracted = table.extract() or []
            for row_number, row in enumerate(extracted, start=1):
                for column_number, cell_text in enumerate(row, start=1):
                    table_rows.append(
                        {
                            "ntt_id": attachment.ntt_id,
                            "attachment_kind": attachment.attachment_kind,
                            "attachment_index": attachment.attachment_index,
                            "pdf_filename": pdf_path.name,
                            "page_number": page_number,
                            "table_number": table_number,
                            "row_number": row_number,
                            "column_number": column_number,
                            "cell_text": clean_text(cell_text or ""),
                        }
                    )

    csv_dir = output_root / "csv" / "extracted" / attachment.ntt_id
    block_csv_path = csv_dir / (
        f"poll_{attachment.ntt_id}_{attachment.attachment_kind}_{attachment.attachment_index:02d}__blocks.csv"
    )
    table_csv_path = csv_dir / (
        f"poll_{attachment.ntt_id}_{attachment.attachment_kind}_{attachment.attachment_index:02d}__tables.csv"
    )

    write_csv(
        block_csv_path,
        block_rows,
        [
            "ntt_id",
            "attachment_kind",
            "attachment_index",
            "pdf_filename",
            "page_number",
            "block_number",
            "x0",
            "y0",
            "x1",
            "y1",
            "text",
        ],
    )
    write_csv(
        table_csv_path,
        table_rows,
        [
            "ntt_id",
            "attachment_kind",
            "attachment_index",
            "pdf_filename",
            "page_number",
            "table_number",
            "row_number",
            "column_number",
            "cell_text",
        ],
    )

    return PdfExtractSummary(
        ntt_id=attachment.ntt_id,
        attachment_kind=attachment.attachment_kind,
        attachment_index=attachment.attachment_index,
        pdf_filename=pdf_path.name,
        page_count=doc.page_count,
        block_count=len(block_rows),
        table_count=table_count,
        block_csv_path=str(block_csv_path),
        table_csv_path=str(table_csv_path),
        extract_status="success",
    )


def extract_result_rows(
    pdf_path: Path,
    poll: PollSummary,
) -> list[CombinedResultRow]:
    doc = fitz.open(pdf_path)
    rows: list[CombinedResultRow] = []

    for page_number, page in enumerate(doc, start=1):
        tables = page.find_tables()
        if tables.tables:
            for table_number, table in enumerate(tables.tables, start=1):
                extracted = table.extract() or []
                for row_number, row in enumerate(extracted, start=1):
                    for column_number, cell_text in enumerate(row, start=1):
                        text = clean_text(cell_text or "")
                        if not text:
                            continue
                        rows.append(
                            CombinedResultRow(
                                ntt_id=poll.ntt_id,
                                registration_no=poll.registration_no,
                                registered_at=poll.registered_at,
                                poll_name=poll.poll_name,
                                polling_org=poll.polling_org,
                                sponsor=poll.sponsor,
                                province=poll.province,
                                result_pdf_filename=pdf_path.name,
                                page_number=page_number,
                                source_type="table_cell",
                                block_number=0,
                                table_number=table_number,
                                row_number=row_number,
                                column_number=column_number,
                                text=text,
                            )
                        )
        else:
            for block_number, block in enumerate(page.get_text("blocks"), start=1):
                text = clean_text(block[4])
                if not text:
                    continue
                rows.append(
                    CombinedResultRow(
                        ntt_id=poll.ntt_id,
                        registration_no=poll.registration_no,
                        registered_at=poll.registered_at,
                        poll_name=poll.poll_name,
                        polling_org=poll.polling_org,
                        sponsor=poll.sponsor,
                        province=poll.province,
                        result_pdf_filename=pdf_path.name,
                        page_number=page_number,
                        source_type="text_block",
                        block_number=block_number,
                        table_number=0,
                        row_number=0,
                        column_number=0,
                        text=text,
                    )
                )

    return rows


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Download the latest NESDC poll pages, fetch available questionnaire/result PDFs, "
            "and export poll metadata plus per-PDF CSV extracts."
        )
    )
    parser.add_argument("--limit", type=int, default=10, help="Number of recent polls to process.")
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data") / "nesdc_recent_polls",
        help="Directory where HTML, PDFs, and CSV files will be written.",
    )
    parser.add_argument(
        "--sleep-seconds",
        type=float,
        default=0.2,
        help="Delay between poll detail requests.",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default="",
        help="Registration start date in YYYY-MM-DD.",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default="",
        help="Registration end date in YYYY-MM-DD.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=100,
        help="Maximum list pages to scan during a date-range run.",
    )
    parser.add_argument(
        "--require-result-pdf",
        action="store_true",
        help="Keep only polls that have a downloadable result PDF.",
    )
    parser.add_argument(
        "--require-questionnaire-pdf",
        action="store_true",
        help="Keep only polls that have a downloadable questionnaire PDF.",
    )
    parser.add_argument(
        "--skip-pdf-extract",
        action="store_true",
        help="Skip per-PDF block/table extraction CSVs.",
    )
    parser.add_argument(
        "--skip-combined-results",
        action="store_true",
        help="Skip the legacy combined_results.csv export from result PDFs.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    output_root = args.output_root
    output_root.mkdir(parents=True, exist_ok=True)

    session = build_session()
    if args.start_date or args.end_date:
        if not (args.start_date and args.end_date):
            raise ValueError("Both --start-date and --end-date must be provided together.")
        start_date = parse_iso_date(args.start_date)
        end_date = parse_iso_date(args.end_date)
        if end_date < start_date:
            raise ValueError("--end-date must be on or after --start-date.")
        polls = collect_polls_in_date_range(
            session=session,
            output_root=output_root,
            start_date=start_date,
            end_date=end_date,
            sleep_seconds=args.sleep_seconds,
            max_pages=args.max_pages,
        )
    else:
        list_html = fetch_text(session, LIST_URL)
        write_text(output_root / "html" / "list_page_1.html", list_html)
        polls = parse_list_page(list_html, args.limit)

    if not polls:
        raise RuntimeError("No polls were parsed from the NESDC list pages.")

    poll_lookup = {poll.ntt_id: poll for poll in polls}
    detail_fields: list[PollField] = []
    attachments: list[AttachmentRecord] = []
    pdf_summaries: list[PdfExtractSummary] = []
    combined_result_rows: list[CombinedResultRow] = []
    kept_poll_ids: list[str] = []

    for poll in polls:
        logging.info("Processing poll %s (%s)", poll.ntt_id, poll.poll_name)
        detail_html = fetch_text(session, poll.detail_url)
        write_text(output_root / "html" / "polls" / f"{poll.ntt_id}.html", detail_html)

        poll_fields, poll_attachments = parse_detail_page(detail_html, poll.ntt_id)

        for attachment in poll_attachments:
            try:
                download_attachment(session, output_root, attachment)
            except Exception as exc:  # noqa: BLE001
                attachment.download_status = "failed"
                attachment.download_error = str(exc)

        has_questionnaire_pdf = any(
            attachment.attachment_kind == "questionnaire" and attachment.local_pdf_path
            for attachment in poll_attachments
        )
        has_result_pdf = any(
            attachment.attachment_kind == "result" and attachment.local_pdf_path
            for attachment in poll_attachments
        )

        if args.require_questionnaire_pdf and not has_questionnaire_pdf:
            time.sleep(args.sleep_seconds)
            continue
        if args.require_result_pdf and not has_result_pdf:
            time.sleep(args.sleep_seconds)
            continue

        kept_poll_ids.append(poll.ntt_id)
        detail_fields.extend(poll_fields)
        attachments.extend(poll_attachments)

        for attachment in poll_attachments:

            if not attachment.local_pdf_path:
                continue

            pdf_path = Path(attachment.local_pdf_path)
            if args.skip_pdf_extract:
                pdf_summaries.append(
                    PdfExtractSummary(
                        ntt_id=attachment.ntt_id,
                        attachment_kind=attachment.attachment_kind,
                        attachment_index=attachment.attachment_index,
                        pdf_filename=pdf_path.name,
                        page_count=0,
                        block_count=0,
                        table_count=0,
                        block_csv_path="",
                        table_csv_path="",
                        extract_status="skipped",
                    )
                )
            else:
                try:
                    pdf_summaries.append(extract_pdf(pdf_path, output_root, attachment))
                except Exception as exc:  # noqa: BLE001
                    pdf_summaries.append(
                        PdfExtractSummary(
                            ntt_id=attachment.ntt_id,
                            attachment_kind=attachment.attachment_kind,
                            attachment_index=attachment.attachment_index,
                            pdf_filename=pdf_path.name,
                            page_count=0,
                            block_count=0,
                            table_count=0,
                            block_csv_path="",
                            table_csv_path="",
                            extract_status="failed",
                            extract_error=str(exc),
                        )
                    )
                    continue

            if attachment.attachment_kind == "result" and not args.skip_combined_results:
                combined_result_rows.extend(extract_result_rows(pdf_path, poll))

        time.sleep(args.sleep_seconds)

    polls = [poll_lookup[poll_id] for poll_id in kept_poll_ids]
    for index, poll in enumerate(polls, start=1):
        poll.rank = index

    write_csv(
        output_root / "csv" / "polls.csv",
        [asdict(poll) for poll in polls],
        [
            "rank",
            "ntt_id",
            "registration_no",
            "polling_org",
            "sponsor",
            "survey_method",
            "sample_frame",
            "poll_name",
            "registered_at",
            "province",
            "detail_url",
        ],
    )
    write_csv(
        output_root / "csv" / "poll_detail_fields.csv",
        [asdict(field) for field in detail_fields],
        ["ntt_id", "section", "row_order", "field_label", "field_sub_label", "value"],
    )
    write_csv(
        output_root / "csv" / "attachments.csv",
        [asdict(attachment) for attachment in attachments],
        [
            "ntt_id",
            "section_label",
            "attachment_kind",
            "attachment_index",
            "original_filename",
            "download_url",
            "is_downloadable",
            "availability_note",
            "download_status",
            "local_pdf_path",
            "download_error",
        ],
    )
    write_csv(
        output_root / "csv" / "pdf_extract_summary.csv",
        [asdict(summary) for summary in pdf_summaries],
        [
            "ntt_id",
            "attachment_kind",
            "attachment_index",
            "pdf_filename",
            "page_count",
            "block_count",
            "table_count",
            "block_csv_path",
            "table_csv_path",
            "extract_status",
            "extract_error",
        ],
    )
    write_csv(
        output_root / "csv" / "combined_results.csv",
        [asdict(row) for row in combined_result_rows],
        [
            "ntt_id",
            "registration_no",
            "registered_at",
            "poll_name",
            "polling_org",
            "sponsor",
            "province",
            "result_pdf_filename",
            "page_number",
            "source_type",
            "block_number",
            "table_number",
            "row_number",
            "column_number",
            "text",
        ],
    )

    logging.info("Finished. Outputs written under %s", output_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
