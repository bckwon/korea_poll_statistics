# Korea Poll Statistics

This project scrapes the Korean National Election Survey Deliberation Commission (NESDC) poll-results board, downloads available PDF attachments, and exports structured CSV outputs for the 10 most recent polls on the live first page.

Source pages:

- List page: `https://www.nesdc.go.kr/portal/bbs/B0000005/list.do?menuNo=200467&searchTime=&sdate=&edate=&pdate=&pollGubuncd=&searchCnd=&searchWrd=&pageIndex=1`
- Sample detail page: `https://www.nesdc.go.kr/portal/bbs/B0000005/view.do?nttId=18568&menuNo=200467&searchTime=&sdate=&edate=&pdate=&pollGubuncd=&searchCnd=&searchWrd=&pageIndex=1`

Validation date:

- The scraper and the saved output in this repository were executed against the live site on `2026-05-08`.

## Project layout

- `src/scrape_nesdc_polls.py`
  - Crawls NESDC list/detail pages, downloads available PDFs, and writes dataset folders under `data/`.
- `src/extract_polling_results_only.py`
  - Re-parses already-downloaded `결과분석 자료` PDFs into a cleaner polling-results-only CSV.

## What the scraper does

`src/scrape_nesdc_polls.py` performs the following steps:

1. Downloads the live NESDC list page and takes the top 10 rows from page 1.
2. Opens each poll detail page and saves the HTML locally.
3. Parses normalized poll fields from the detail-page tables.
4. Detects PDF attachments in:
   - `전체질문지 자료` (questionnaire)
   - `결과분석 자료` (results/report)
5. Downloads every available PDF attachment.
6. Extracts PDF text blocks and detected tables with PyMuPDF.
7. Writes both manifest CSVs and per-PDF CSV extracts.

The script is intentionally tolerant of missing result PDFs, because the NESDC site often shows a notice that result files become public only 24 or 48 hours after the first publication time.

## Environment setup

Use the exact sequence requested for Python work:

```bash
uv venv --python 3.14
source .venv/bin/activate
UV_CACHE_DIR=.uv-cache uv pip install requests beautifulsoup4 lxml pandas pymupdf
```

Notes:

- `UV_CACHE_DIR=.uv-cache` keeps the `uv` cache inside the project, which avoids permission issues when the default cache directory is not writable.
- `pandas` is installed for convenience, although the current script writes CSVs with Python's standard `csv` module.

## Usage

Default run for the latest 10 polls:

```bash
source .venv/bin/activate
python src/scrape_nesdc_polls.py --limit 10
```

Optional arguments:

- `--limit`: number of page-1 polls to process. Default is `10`.
- `--output-root`: destination directory. Default is `data/nesdc_recent_polls`.
- `--sleep-seconds`: polite delay between detail-page requests. Default is `0.2`.
- `--start-date` and `--end-date`: registration-date window in `YYYY-MM-DD`.
- `--max-pages`: maximum list pages to scan during a date-range run.
- `--require-questionnaire-pdf`: keep only polls with a downloadable questionnaire PDF.
- `--require-result-pdf`: keep only polls with a downloadable result PDF.

Example:

```bash
source .venv/bin/activate
python src/scrape_nesdc_polls.py --limit 5 --output-root data/nesdc_recent_5
```

Date-range example that keeps only polls where both questionnaire and report PDFs are already downloadable:

```bash
source .venv/bin/activate
python src/scrape_nesdc_polls.py \
  --start-date 2026-05-01 \
  --end-date 2026-05-06 \
  --max-pages 80 \
  --require-questionnaire-pdf \
  --require-result-pdf \
  --output-root data/nesdc_2026_05_01_to_2026_05_06
```

Polling-results-only extraction from an existing dataset folder:

```bash
source .venv/bin/activate
python src/extract_polling_results_only.py \
  --dataset-root data/nesdc_2026_01_01_to_2026_05_08
```

## Output layout

After a run, outputs are written under `data/nesdc_recent_polls/`:

- `html/list_page_1.html`
  - Saved copy of the live NESDC page-1 listing used for the run.
- `html/polls/<ntt_id>.html`
  - Saved detail page for each processed poll.
- `raw_pdfs/<ntt_id>/*.pdf`
  - Downloaded questionnaire/result PDFs.
- `csv/polls.csv`
  - One row per poll from the live page-1 list.
- `csv/poll_detail_fields.csv`
  - Normalized field/value rows from the poll detail tables.
- `csv/attachments.csv`
  - One row per attachment slot, including download status and any embargo note shown on the site.
- `csv/pdf_extract_summary.csv`
  - One row per downloaded PDF with page counts and extraction output paths.
- `csv/combined_results.csv`
  - One merged long-form CSV built from the `결과분석 자료` PDFs only.
- `csv/extracted/<ntt_id>/*__blocks.csv`
  - Text blocks extracted from each PDF page.
- `csv/extracted/<ntt_id>/*__tables.csv`
  - Table cells extracted from each PDF page.

## CSV schemas

### `polls.csv`

Key columns:

- `rank`: position on the live page-1 list at run time.
- `ntt_id`: NESDC detail-page identifier.
- `registration_no`
- `polling_org`
- `sponsor`
- `survey_method`
- `sample_frame`
- `poll_name`
- `registered_at`
- `province`
- `detail_url`

### `poll_detail_fields.csv`

Normalized detail-page fields:

- `ntt_id`
- `section`
- `row_order`
- `field_label`
- `field_sub_label`
- `value`

This format is intentionally long-form because the detail pages have many optional and repeating tables.

### `attachments.csv`

Attachment manifest columns:

- `ntt_id`
- `section_label`
- `attachment_kind`
- `attachment_index`
- `original_filename`
- `download_url`
- `is_downloadable`
- `availability_note`
- `download_status`
- `local_pdf_path`
- `download_error`

Typical `download_status` values:

- `downloaded`
- `cached`
- `not_listed`
- `not_downloadable`
- `failed`

### `pdf_extract_summary.csv`

Per-PDF extraction summary columns:

- `ntt_id`
- `attachment_kind`
- `attachment_index`
- `pdf_filename`
- `page_count`
- `block_count`
- `table_count`
- `block_csv_path`
- `table_csv_path`
- `extract_status`
- `extract_error`

### `combined_results.csv`

Merged result-report export columns:

- `ntt_id`
- `registration_no`
- `registered_at`
- `poll_name`
- `polling_org`
- `sponsor`
- `province`
- `result_pdf_filename`
- `page_number`
- `source_type`
- `block_number`
- `table_number`
- `row_number`
- `column_number`
- `text`

`source_type` is:

- `table_cell` when PyMuPDF detected a table on that page
- `text_block` when the page was exported as text blocks instead

## Extraction behavior

The script uses PyMuPDF in two complementary ways:

- `page.get_text("blocks")`
  - Produces layout-aware text chunks with bounding boxes.
- `page.find_tables()`
  - Detects table structures when the PDF contains enough layout cues.

This gives two different CSV views per PDF:

- A reliable block-text export even when table detection is weak.
- A cleaner table-cell export when the PDF layout is structured enough.

## Current run snapshot

On `2026-05-08`, the live first-page top 10 polls saved to `data/nesdc_recent_polls/csv/polls.csv` were:

1. `18571`
2. `18570`
3. `18569`
4. `18568`
5. `18567`
6. `18566`
7. `18548`
8. `18547`
9. `18555`
10. `18539`

Artifacts produced by that run:

- `10` poll rows in `polls.csv`
- `1718` detail-field rows plus header in `poll_detail_fields.csv`
- `20` attachment rows plus header in `attachments.csv`
- `11` downloaded PDFs
- `11` extraction summary rows plus header in `pdf_extract_summary.csv`
- `22` per-PDF extraction CSVs in `csv/extracted/`

Observed availability on `2026-05-08`:

- All 10 latest polls had a downloadable questionnaire PDF.
- Only poll `18539` had a downloadable result/report PDF at execution time.
- The other latest result/report slots were present on the page but still effectively embargoed according to the NESDC notice text.

## Limitations

- The NESDC first page is live data. If you rerun the script later, the top 10 `ntt_id` values may change.
- Result/report PDFs are not always immediately available, even when the section appears on the detail page.
- PDF table extraction is heuristic. Some files yield excellent tables, while others are better consumed through the block-text CSV.
- The source HTML occasionally uses unusual line-break markup, so some compact text fields may appear without perfect spacing.

## Main files

- [scrape_nesdc_polls.py](/Users/bckwon/Documents/_projects/korea_poll_statistics/src/scrape_nesdc_polls.py)
- [extract_polling_results_only.py](/Users/bckwon/Documents/_projects/korea_poll_statistics/src/extract_polling_results_only.py)
