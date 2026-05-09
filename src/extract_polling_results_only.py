#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import fitz
import pdfplumber
from bs4 import BeautifulSoup

ROOT = Path("/Users/bckwon/Documents/_projects/korea_poll_statistics")
DEFAULT_DATASET_ROOT = ROOT / "data" / "nesdc_2026_05_01_to_2026_05_06"

TITLE_RE = re.compile(r"(?:\[\s*표\s*[^]\n]*\]|<\s*표\s*[^>\n]*>|【\s*표\s*[^】\n]*】)\s*[:：]?\s*([^\n]+)")
INLINE_TABLE_TITLE_RE = re.compile(r"표\s*[0-9A-Za-z가-힣ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ\-]+?\s*[:：-]\s*([^\n]+)")
PLAIN_TABLE_TITLE_RE = re.compile(r"^표\s*[0-9A-Za-z가-힣ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ\-_]+(?:\s*[:：-])?\s+(.+)$")
TABLE_NUMBER_ONLY_RE = re.compile(r"^표\s*[0-9A-Za-z가-힣ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ\-_]+$")
BARE_TABLE_TITLE_RE = re.compile(r"교차표\s*\d+\s*_?\s*([^\n]+)")
BULLET_TITLE_RE = re.compile(r"^●\s*(.+)$")
NUMBERED_TITLE_RE = re.compile(r"^\d+\.\s+(.+)$")
PAREN_NUMBERED_TITLE_RE = re.compile(r"^\d+\)\s+(.+)$")
NUMBER_RE = re.compile(r"^\(?-?\d[\d, ]*(?:\.\d+)?%?\)?$")
COUNT_RE = re.compile(r"^\(?\d[\d, ]*(?:\.\d+)?\)?$")
PAGE_FOOTER_RE = re.compile(r"^\d+$")
TOPIC_KEYWORDS = ("지지도", "지지 정당", "적합도", "평가", "의향", "찬반", "선택 기준", "선택기준", "인식", "성격", "가능성")
SKIP_TOPIC_KEYWORDS = (
    "응답자 특성",
    "세부응답자 특성",
    "응답자 분포표",
    "통계표",
    "조사 개요",
    "조사의개요",
    "조사의 설계",
    "주요 결과",
    "목차",
    "추이",
    "최근 6개월",
)
SKIP_PAGE_TEXT_KEYWORDS = (
    "최근 6개월 지표 추이",
    "대통령 직무 수행 평가, 정당 지지도: 최근 6개월 지표 추이",
)
IGNORE_OPTION_COMPACTS = {
    "",
    "조사완료",
    "가중값적용",
    "조사완료사례수",
    "조사완료사례수(명)",
    "가중값적용사례수",
    "가중값적용사례수(명)",
    "사례수",
    "(명)",
    "계",
    "netscore",
    "t2",
    "b2",
    "t2(1+2)",
    "b2(3+4)",
    "t2(①+②)",
    "b2(③+④)",
    "표준오차",
    "95%신뢰구간",
    "하한",
    "상한",
    "상대표준오차",
    "백분비",
    "배율",
    "비율",
}
KNOWN_PARTIES = (
    "더불어민주당",
    "국민의힘",
    "조국혁신당",
    "개혁신당",
    "진보당",
    "그 외 다른 정당",
    "기타 정당",
    "기타정당",
)
GROUP_PATTERNS = [
    ("정당지지도", "정당지지도"),
    ("지지후보견고성", "지지후보견고성"),
    ("북구청장지지도", "북구청장지지도"),
    ("거주지역", "거주지역"),
    ("지역별", "지역별"),
    ("연령별", "연령별"),
    ("성별", "성별"),
    ("학력", "학력"),
    ("직업", "직업"),
    ("정당", "정당"),
    ("연령", "연령별"),
]


@dataclass
class PollMetadata:
    poll_id: str
    sponsor: str
    precinct: str


@dataclass
class PollingResult:
    sponsor: str
    precinct: str
    topic: str
    candidate: str
    category: str
    field: str
    id: str


@dataclass
class RowToken:
    x: float
    text: str


@dataclass
class LogicalRow:
    y: float
    tokens: list[RowToken]

    @property
    def text(self) -> str:
        return normalize_text(" ".join(token.text for token in self.tokens))


@dataclass(frozen=True)
class ExtractionStrategy:
    name: str
    parser_mode: str
    sponsor_patterns: tuple[str, ...] = ()
    page_text_hints: tuple[str, ...] = ()
    topic_hints: tuple[str, ...] = ()
    sample_poll_ids: tuple[str, ...] = ()
    notes: str = ""
    prefer_canonical_party_headers: bool = False


# Keep the organization-specific parsing playbook in code so new NESDC batches
# can reuse the same sponsor/layout assumptions instead of rediscovering them.
STRATEGY_REGISTRY: tuple[ExtractionStrategy, ...] = (
    ExtractionStrategy(
        name="gallup_two_panel_party_support",
        parser_mode="gallup_split_columns",
        sponsor_patterns=("한국갤럽조사연구소",),
        page_text_hints=("추정치", "[1/2]", "조사완료 사례수"),
        topic_hints=("정당 지지도",),
        sample_poll_ids=("18465",),
        notes="Gallup party-support PDFs often use a two-panel layout with stacked options per subgroup.",
    ),
    ExtractionStrategy(
        name="local_question_then_crosstab",
        parser_mode="cross_column",
        sponsor_patterns=("한국정책연구원",),
        topic_hints=("지지도", "정당지지도"),
        sample_poll_ids=("18462",),
        notes="Question page is often followed by a clean crosstab page; subgroup header can appear on its own line.",
    ),
    ExtractionStrategy(
        name="ace_local_party_and_head_to_head",
        parser_mode="cross_column",
        sponsor_patterns=("(주)에이스리서치",),
        topic_hints=("정당 지지도", "지지도", "선택 기준"),
        sample_poll_ids=("18470", "18471"),
        notes="Header text is frequently glued together; local party tables benefit from canonical party repair.",
        prefer_canonical_party_headers=True,
    ),
    ExtractionStrategy(
        name="nbs_pdfplumber_matrix",
        parser_mode="pdfplumber_table",
        sponsor_patterns=(
            "(주)코리아리서치인터내셔널",
            "(주)한국리서치",
            "(주)엠브레인퍼블릭",
            "케이스탯리서치",
            "㈜코리아리서치인터내셔널",
            "㈜한국리서치",
            "㈜엠브레인퍼블릭",
        ),
        topic_hints=("국정운영 평가", "정당지지도", "지방선거"),
        sample_poll_ids=("17912",),
        notes="NBS and similar national tracking PDFs often preserve tables more reliably through pdfplumber than raw text rows.",
    ),
    ExtractionStrategy(
        name="national_nbs_grid",
        parser_mode="cross_column",
        sponsor_patterns=("입소스 주식회사",),
        topic_hints=("정당지지도", "국정운영 평가", "지방선거"),
        sample_poll_ids=("18564", "18477", "18558"),
        notes="NBS-style national reports use dense multi-column grids with helper columns like 계/T2/B2.",
    ),
    ExtractionStrategy(
        name="daily_research_report",
        parser_mode="cross_column",
        sponsor_patterns=("(주)데일리리서치",),
        topic_hints=("정당지지도", "지지도", "후보"),
        sample_poll_ids=("17834",),
        notes="Often includes both simple summary pages and later crosstab pages titled with 【표n】 markers.",
    ),
    ExtractionStrategy(
        name="gongjeong_report",
        parser_mode="cross_column",
        sponsor_patterns=("여론조사공정(주)",),
        topic_hints=("지지도", "양자대결"),
        sample_poll_ids=("18076",),
        notes="Uses 【 표 n 】 style titles and conventional left-label crosstabs.",
    ),
    ExtractionStrategy(
        name="ksoi_report",
        parser_mode="cross_column",
        sponsor_patterns=("케이에스오아이 주식회사(한국사회여론연구소)",),
        topic_hints=("정당 지지도", "국정운영", "전망"),
        sample_poll_ids=("18133",),
        notes="KSOI reports use 【 표 n 】 titles and dense national crosstabs with trend rows.",
    ),
    ExtractionStrategy(
        name="realmeter_report",
        parser_mode="cross_column",
        sponsor_patterns=("(주)리얼미터",),
        topic_hints=("정당 지지도",),
        sample_poll_ids=("18066", "18165"),
        notes="Realmeter reports often use 표Ⅲ-1 style titles and standard crosstab matrices.",
    ),
    ExtractionStrategy(
        name="mediatomato_reverse_grid",
        parser_mode="cross_column",
        sponsor_patterns=("미디어토마토",),
        topic_hints=("정당 지지도",),
        sample_poll_ids=("18092",),
        notes="MediaTomato crosstabs frequently place the subgroup label to the right of the numeric columns.",
    ),
    ExtractionStrategy(
        name="ipsos_reverse_grid",
        parser_mode="cross_column",
        sponsor_patterns=("입소스 주식회사",),
        topic_hints=("지지도",),
        sample_poll_ids=("18494",),
        notes="Ipsos tables often show subgroup labels on the right with helper percentage rows beneath each subgroup.",
    ),
    ExtractionStrategy(
        name="hangil_pdfplumber_matrix",
        parser_mode="pdfplumber_table",
        sponsor_patterns=("한길리서치",),
        sample_poll_ids=("18085",),
        notes="Some HanGil PDFs are much more legible through pdfplumber table extraction than through PyMuPDF text.",
    ),
    ExtractionStrategy(
        name="winji_pdfplumber_local",
        parser_mode="pdfplumber_table",
        sponsor_patterns=("윈지코리아컨설팅",),
        sample_poll_ids=("17811",),
        notes="Winji local-election PDFs use sequential 표 n headings and multi-line headers that pdfplumber normalizes well.",
    ),
    ExtractionStrategy(
        name="researchview_pdfplumber_local",
        parser_mode="pdfplumber_table",
        sponsor_patterns=("(주)리서치뷰",),
        sample_poll_ids=("17944",),
        notes="ResearchView local reports often label tables with numbered sections like '1. 후보적합도' and extract cleanly via pdfplumber.",
    ),
    ExtractionStrategy(
        name="generic_cross_column",
        parser_mode="cross_column",
        notes="Fallback strategy for sponsor formats that still resemble standard NESDC crosstab result tables.",
    ),
)


def normalize_text(value: str) -> str:
    value = value.replace("\xa0", " ")
    value = re.sub(r"[\ud800-\udfff]", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def compact_text(value: str) -> str:
    return normalize_text(value).replace(" ", "")


def clean_topic(value: str) -> str:
    value = normalize_text(value)
    value = re.sub(r"-{2,}", " ", value)
    value = re.sub(r"\[\d+/\d+\]$", "", value).strip()
    value = re.sub(r"^교차표\s*\d+\s*_?", "", value)
    value = re.sub(r"^표\s*[0-9A-Za-z가-힣ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ\-_]+\s*", "", value)
    value = re.sub(r"\s+-\d+$", "", value)
    value = re.sub(r"\s*표준오차.*$", "", value)
    value = re.sub(r"\s*질문\).*?$", "", value)
    value = re.sub(r"\s*Q\..*$", "", value)
    value = re.sub(r"\s*\(n=.*$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s*\(단위.*$", "", value)
    value = re.sub(r"^\d+\.\s+", "", value)
    value = re.sub(r"^\d+\)\s+", "", value)
    value = value.replace("埠", "")
    value = value.strip("._ ")
    return value.strip()


def early_topic_candidate(value: str) -> str:
    value = clean_topic(value)
    compact = compact_text(value)
    if not value or len(value) > 80:
        return ""
    if any(keyword in value for keyword in SKIP_TOPIC_KEYWORDS):
        return ""
    if any(keyword in compact for keyword in ("조사결과", "결과집계표", "응답자특성", "조사개요", "표목차")):
        return ""
    if any(keyword in value for keyword in TOPIC_KEYWORDS):
        return value
    return ""


def clean_label(value: str) -> str:
    value = normalize_text(value)
    value = re.sub(r"-{2,}", " ", value)
    value = value.replace("▣", "").replace("■", "").replace("●", "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def is_numeric(text: str) -> bool:
    return bool(NUMBER_RE.match(text.replace("−", "-")))


def is_count_token(text: str) -> bool:
    normalized = text.replace("−", "-")
    return bool(COUNT_RE.match(normalized)) and "%" not in normalized


def is_value_token(text: str) -> bool:
    normalized = text.replace(",", "").replace(" ", "").replace("−", "-")
    return "%" in text or re.fullmatch(r"-?\d+(?:\.\d+)?", normalized) is not None


def is_footer_row(row: LogicalRow) -> bool:
    return bool(PAGE_FOOTER_RE.fullmatch(row.text))


def select_strategy(metadata: PollMetadata, page_text: str, topic: str) -> ExtractionStrategy:
    sponsor = normalize_text(metadata.sponsor)
    for strategy in STRATEGY_REGISTRY:
        if strategy.sponsor_patterns and not any(pattern in sponsor for pattern in strategy.sponsor_patterns):
            continue
        if strategy.page_text_hints and not all(hint in page_text for hint in strategy.page_text_hints):
            continue
        if strategy.topic_hints and topic and not any(hint in topic for hint in strategy.topic_hints):
            continue
        return strategy

    for strategy in STRATEGY_REGISTRY:
        if strategy.page_text_hints and all(hint in page_text for hint in strategy.page_text_hints):
            return strategy

    return STRATEGY_REGISTRY[-1]


def load_poll_metadata() -> dict[str, PollMetadata]:
    return load_poll_metadata_from_root(DEFAULT_DATASET_ROOT)


def load_poll_metadata_from_root(dataset_root: Path) -> dict[str, PollMetadata]:
    return load_poll_metadata_from_html_root(dataset_root / "html" / "polls")


def load_poll_metadata_from_html_root(html_root: Path) -> dict[str, PollMetadata]:
    metadata: dict[str, PollMetadata] = {}
    for html_path in sorted(html_root.glob("*.html")):
        soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "lxml")
        values: dict[str, str] = {}
        for tr in soup.select("table.table.view tr"):
            headers = [compact_text(" ".join(th.stripped_strings)) for th in tr.find_all("th")]
            cells = [" ".join(td.stripped_strings) for td in tr.find_all("td")]
            if not cells:
                continue
            key = "|".join(headers)
            if key:
                values[key] = normalize_text(cells[0])
        metadata[html_path.stem] = PollMetadata(
            poll_id=html_path.stem,
            sponsor=values.get("조사기관명", ""),
            precinct=values.get("지역", values.get("조사지역", "")),
        )
    return metadata


def build_logical_rows(page: fitz.Page, x_min: float | None = None, x_max: float | None = None, merge_y: float = 3.0) -> list[LogicalRow]:
    words = page.get_text("words")
    filtered: list[tuple[float, float, str]] = []
    for x0, y0, _x1, _y1, text, *_rest in words:
        if x_min is not None and x0 < x_min:
            continue
        if x_max is not None and x0 > x_max:
            continue
        cleaned = normalize_text(text)
        if cleaned:
            filtered.append((x0, y0, cleaned))

    filtered.sort(key=lambda item: (item[1], item[0]))
    rows: list[list[tuple[float, float, str]]] = []
    current: list[tuple[float, float, str]] = []
    current_y: float | None = None

    for x0, y0, text in filtered:
        if current_y is None or abs(y0 - current_y) <= merge_y:
            current.append((x0, y0, text))
            current_y = y0 if current_y is None else min(current_y, y0)
        else:
            rows.append(current)
            current = [(x0, y0, text)]
            current_y = y0
    if current:
        rows.append(current)

    logical_rows: list[LogicalRow] = []
    for row in rows:
        row = sorted(row, key=lambda item: item[0])
        logical_rows.append(
            LogicalRow(
                y=min(item[1] for item in row),
                tokens=[RowToken(x=item[0], text=item[2]) for item in row],
            )
        )
    return [row for row in logical_rows if row.text and not is_footer_row(row)]


def find_title(rows: list[LogicalRow]) -> str:
    for idx, row in enumerate(rows[:12]):
        for pattern in (
            TITLE_RE,
            INLINE_TABLE_TITLE_RE,
            PLAIN_TABLE_TITLE_RE,
            BARE_TABLE_TITLE_RE,
            BULLET_TITLE_RE,
            NUMBERED_TITLE_RE,
            PAREN_NUMBERED_TITLE_RE,
        ):
            match = pattern.search(row.text)
            if not match:
                continue
            topic = clean_topic(match.group(1))
            if topic:
                return topic
        if TABLE_NUMBER_ONLY_RE.match(row.text):
            for next_row in rows[idx + 1 : idx + 4]:
                topic = early_topic_candidate(next_row.text)
                if topic:
                    return topic
        topic = early_topic_candidate(row.text)
        if topic:
            return topic
    return ""


def find_title_from_text(text: str) -> str:
    lines = [normalize_text(line) for line in text.splitlines()]
    for idx, line in enumerate(lines[:20]):
        if not line:
            continue
        for pattern in (
            TITLE_RE,
            INLINE_TABLE_TITLE_RE,
            PLAIN_TABLE_TITLE_RE,
            BARE_TABLE_TITLE_RE,
            BULLET_TITLE_RE,
            NUMBERED_TITLE_RE,
            PAREN_NUMBERED_TITLE_RE,
        ):
            match = pattern.search(line)
            if match:
                topic = clean_topic(match.group(1))
                if topic:
                    return topic
        if TABLE_NUMBER_ONLY_RE.match(line):
            for next_line in lines[idx + 1 : idx + 4]:
                topic = early_topic_candidate(next_line)
                if topic:
                    return topic
        topic = early_topic_candidate(line)
        if topic:
            return topic
    return ""


def looks_like_poll_table(topic: str, page_text: str) -> bool:
    if topic and any(keyword in topic for keyword in SKIP_TOPIC_KEYWORDS):
        return False
    if any(keyword in page_text for keyword in SKIP_PAGE_TEXT_KEYWORDS):
        return False
    if is_gallup_result_page(page_text):
        return True
    return bool(topic) and any(keyword in topic for keyword in TOPIC_KEYWORDS)


def first_data_row_index(rows: list[LogicalRow]) -> int | None:
    for idx, row in enumerate(rows):
        numeric_tokens = [token.text for token in row.tokens if is_numeric(token.text)]
        if len(numeric_tokens) >= 3 and ("전체" in compact_text(row.text) or len(numeric_tokens) >= 5):
            return idx
    return None


def build_column_headers(rows: list[LogicalRow], data_idx: int) -> list[str]:
    data_row = rows[data_idx]
    numeric_tokens = [token for token in data_row.tokens if is_numeric(token.text)]
    starts = [token.x for token in numeric_tokens]
    if len(starts) < 4:
        return []

    boundaries = [-10_000.0]
    for left, right in zip(starts, starts[1:]):
        boundaries.append((left + right) / 2)
    boundaries.append(10_000.0)

    header_rows = rows[max(0, data_idx - 8) : data_idx]
    per_column: list[list[str]] = [[] for _ in starts]
    for row in header_rows:
        if any(keyword in row.text for keyword in ("선생님께서는", "(단위", "[문", "Q", "보기 순서는", "무작위 순으로", "다음페이지에 계속")):
            continue
        for token in row.tokens:
            for idx, (left, right) in enumerate(zip(boundaries, boundaries[1:])):
                if left <= token.x < right:
                    if token.text not in per_column[idx]:
                        per_column[idx].append(token.text)
                    break

    return [clean_label(" ".join(parts)) for parts in per_column]


def normalize_group_name(label: str) -> str:
    compact = compact_text(label)
    for prefix, canonical in GROUP_PATTERNS:
        if compact == prefix:
            return canonical
    if compact.endswith("선택기준"):
        return clean_label(label).replace(" ", "")
    if compact.endswith("지지도"):
        return clean_label(label).replace(" ", "")
    return clean_label(label)


def normalize_category_value(label: str) -> str:
    label = clean_label(label)
    replacements = {
        "전 체": "전체",
        "없 음": "없음",
        "잘 모름": "잘모름",
        "잘 모르겠다": "잘모르겠다",
        "모름 / 무응답": "모름/무응답",
        "모름/ 무응답": "모름/무응답",
        "지지하는 정당 없다": "지지하는 정당 없다",
        "없 음": "없음",
    }
    return replacements.get(label, label)


def split_group_and_category(label: str, current_group: str) -> tuple[str, str]:
    label = clean_label(label)
    if not label:
        return current_group, ""

    compact = compact_text(label)
    if compact in {"전체", "전쳬"}:
        return current_group, "전체"

    for prefix, canonical in GROUP_PATTERNS:
        if compact == prefix:
            return canonical, ""
        if compact.startswith(prefix):
            remainder = normalize_category_value(label[len(label) - len(compact[len(prefix) :]) :]).strip()
            if not remainder:
                remainder = normalize_category_value(compact[len(prefix) :])
            remainder = remainder or normalize_category_value(compact[len(prefix) :])
            if remainder:
                return canonical, f"{canonical}-{remainder}"
            return canonical, ""

    if current_group:
        return current_group, f"{current_group}-{normalize_category_value(label)}"
    return current_group, normalize_category_value(label)


def is_groupish_label(label: str) -> bool:
    compact = compact_text(label)
    if compact in {"전체", "전쳬"}:
        return True
    for prefix, _canonical in GROUP_PATTERNS:
        if compact == prefix or compact.startswith(prefix):
            return True
    return compact.endswith("지지도") or compact.endswith("선택기준") or compact.endswith("후보선택기준")


def normalize_option_label(label: str, topic: str) -> str:
    label = clean_label(label)
    compact = compact_text(label).lower()
    compact = compact.replace(" ", "")
    if not label or compact in IGNORE_OPTION_COMPACTS:
        return ""

    replacements = {
        "더불어 민주당": "더불어민주당",
        "국민의 힘": "국민의힘",
        "조국 혁신당": "조국혁신당",
        "혁신당": "조국혁신당",
        "기타정당": "기타 정당",
        "기타 다른 정당": "기타 정당",
        "그 외 다른 정당": "그 외 다른 정당",
        "지지하는 정당 없다": "지지하는 정당이 없다",
        "정당 없다": "지지하는 정당이 없다",
        "지지 정당 없음": "지지하는 정당이 없다",
        "무당(無黨)층": "무당층",
        "무당층": "무당층",
        "잘 모르겠다": "잘모르겠다",
        "모름/ 무응답": "모름/무응답",
        "모름 /무응답": "모름/무응답",
        "모름 / 무응답": "모름/무응답",
        "모름": "모름/무응답",
        "모 름": "모름/무응답",
    }
    label = replacements.get(label, label)

    if "기타 후보" in label:
        return "기타 후보"
    if "기타 인물" in label:
        return "기타 인물"
    if compact == "없음":
        return "없음"
    if compact in {"없음/모름", "없음모름"}:
        return "없음/모름"
    if "잘 모르겠다" in label:
        return "잘모르겠다"
    if "모름/무응답" in label:
        return "모름/무응답"
    if "지지하는 정당이 없다" in label:
        return "지지하는 정당이 없다"
    if "지지하는 인물없다" in compact_text(label):
        return "지지하는 인물 없다"
    if label == "없다":
        if "정당" in topic:
            return "지지하는 정당이 없다"
        return "없음"
    if label == "없음":
        return "없음"

    for party in KNOWN_PARTIES:
        if compact == compact_text(party).lower() and "후보" not in label:
            return party.replace("기타정당", "기타 정당")
        if party in label and "후보" not in label:
            return party.replace("기타정당", "기타 정당")

    candidate_match = re.search(r"후보\s*([가-힣]{2,4})", label)
    if candidate_match:
        return candidate_match.group(1)

    trailing_names = re.findall(r"[가-힣]{2,4}", label)
    if "지지도" in topic and trailing_names:
        for token in trailing_names:
            if token in KNOWN_PARTIES or token in {"없음", "후보", "인물"}:
                continue
            if label.endswith(token) and len(token) <= 4:
                return token

    if label in {"기타 후보", "기타 인물", "없음", "잘 모르겠다", "잘모르겠다", "모름/무응답", "무당층"}:
        return label

    return label


def candidate_should_skip(candidate: str) -> bool:
    compact = compact_text(candidate).lower()
    if compact in IGNORE_OPTION_COMPACTS:
        return True
    if compact in {"계%", "정당", "소속정당"}:
        return True
    return any(fragment in compact for fragment in ("사례수", "표준오차", "신뢰구간", "하한", "상한", "단위:%계", "여론조사"))


def is_gallup_result_page(page_text: str) -> bool:
    if "[1/2]" not in page_text and "[2/2]" not in page_text:
        return False
    return "추정치" in page_text and "조사완료 사례수" in page_text


def canonical_party_headers(raw_headers: list[str], topic: str, strategy: ExtractionStrategy) -> list[str] | None:
    compact_topic = compact_text(topic)
    if "정당지지도" not in compact_topic:
        return None
    if not strategy.prefer_canonical_party_headers:
        return None

    cleaned = [clean_label(header) for header in raw_headers]
    compact_headers = [compact_text(header) for header in cleaned]
    suspicious = any(
        not header
        or header in {"지지도", "정당"}
        or "민주당국민의힘" in header
        or "진보당개혁신당" in header
        for header in compact_headers
    )
    if not suspicious:
        return None

    if len(raw_headers) == 8:
        return [
            "더불어민주당",
            "국민의힘",
            "조국혁신당",
            "진보당",
            "개혁신당",
            "기타 정당",
            "지지하는 정당이 없다",
            "잘모르겠다",
        ]
    return None


def row_label_before_numbers(row: LogicalRow) -> str:
    numeric_xs = [token.x for token in row.tokens if is_numeric(token.text)]
    if not numeric_xs:
        return row.text
    first_numeric_x = min(numeric_xs)
    labels = [token.text for token in row.tokens if token.x < first_numeric_x and not is_numeric(token.text)]
    return clean_label(" ".join(labels))


def row_label_after_numbers(row: LogicalRow) -> str:
    numeric_xs = [token.x for token in row.tokens if is_numeric(token.text)]
    if not numeric_xs:
        return row.text
    last_numeric_x = max(numeric_xs)
    labels = [token.text for token in row.tokens if token.x > last_numeric_x and not is_numeric(token.text)]
    return clean_label(" ".join(labels))


def detect_row_label_orientation(rows: list[LogicalRow], data_idx: int) -> str:
    before_hits = 0
    after_hits = 0
    checked = 0
    for row in rows[data_idx : data_idx + 8]:
        numeric_tokens = [token.text for token in row.tokens if is_numeric(token.text)]
        if len(numeric_tokens) < 4:
            continue
        checked += 1
        if row_label_before_numbers(row):
            before_hits += 1
        if row_label_after_numbers(row):
            after_hits += 1
    if checked and after_hits > before_hits:
        return "after"
    return "before"


def row_label_text(row: LogicalRow, orientation: str) -> str:
    if orientation == "after":
        return row_label_after_numbers(row)
    return row_label_before_numbers(row)


def parse_cross_column_rows(
    rows: list[LogicalRow],
    topic: str,
    metadata: PollMetadata,
    strategy: ExtractionStrategy,
) -> list[PollingResult]:
    data_idx = first_data_row_index(rows)
    if data_idx is None:
        return []

    headers = build_column_headers(rows, data_idx)
    if len(headers) < 4:
        return []

    raw_response_headers = headers[2:]
    canonical_headers = canonical_party_headers(raw_response_headers, topic, strategy)
    if canonical_headers:
        raw_response_headers = canonical_headers

    response_headers: list[tuple[int, str]] = []
    for idx, header in enumerate(raw_response_headers, start=2):
        candidate = normalize_option_label(header, topic)
        if candidate and not candidate_should_skip(candidate):
            response_headers.append((idx, candidate))

    if len(response_headers) < 2:
        return []

    results: list[PollingResult] = []
    current_group = ""
    label_orientation = detect_row_label_orientation(rows, data_idx)
    for row_idx, row in enumerate(rows[data_idx:], start=data_idx):
        numeric_tokens = [token.text for token in row.tokens if is_numeric(token.text)]
        if len(numeric_tokens) < len(headers):
            label = row_label_text(row, label_orientation)
            if label:
                new_group, category = split_group_and_category(label, current_group)
                current_group = new_group or current_group
                if not category:
                    continue
            continue

        label_text = row_label_text(row, label_orientation)
        current_group, category = split_group_and_category(label_text, current_group)
        if current_group == "" and category not in {"", "전체"} and "-" not in category:
            for next_row in rows[row_idx + 1 : row_idx + 3]:
                next_label = row_label_text(next_row, label_orientation)
                next_group, next_category = split_group_and_category(next_label, current_group)
                if next_group and not next_category:
                    current_group = next_group
                    category = f"{current_group}-{normalize_category_value(label_text)}"
                    break
        if not category:
            continue

        for col_idx, candidate in response_headers:
            if col_idx >= len(numeric_tokens):
                continue
            value = numeric_tokens[col_idx]
            if not is_value_token(value):
                continue
            results.append(
                PollingResult(
                    sponsor=metadata.sponsor,
                    precinct=metadata.precinct,
                    topic=topic,
                    candidate=candidate,
                    category=category,
                    field=value,
                    id=metadata.poll_id,
                )
            )
    return results


def parse_gallup_region_rows(
    rows: list[LogicalRow],
    topic: str,
    metadata: PollMetadata,
    strategy: ExtractionStrategy,
) -> list[PollingResult]:
    results: list[PollingResult] = []
    current_group = ""
    current_category = ""

    for row in rows:
        text = row.text
        if any(keyword in text for keyword in ("표준오차", "신뢰구간", "사례수", "추정치", "[1/2]", "[2/2]")):
            continue
        if text.startswith("● "):
            continue

        tokens = [token.text for token in row.tokens]
        count_idx = next((idx for idx, token in enumerate(tokens) if is_count_token(token)), None)
        percent_indices = [idx for idx, token in enumerate(tokens) if "%" in token]

        if count_idx is not None and percent_indices:
            first_value_idx = percent_indices[0]
            trailing_values = [token for token in tokens[first_value_idx:] if "%" in token]
            if len(trailing_values) < 4:
                continue

            label_text = clean_label(" ".join(tokens[:count_idx]))
            option_text = clean_label(" ".join(tokens[count_idx + 1 : first_value_idx]))
            if label_text:
                current_group, parsed_category = split_group_and_category(label_text, current_group)
                current_category = parsed_category or current_category
            if not current_category:
                continue
            candidate = normalize_option_label(option_text, topic)
            if not candidate or candidate_should_skip(candidate):
                continue
            results.append(
                PollingResult(
                    sponsor=metadata.sponsor,
                    precinct=metadata.precinct,
                    topic=topic,
                    candidate=candidate,
                    category=current_category,
                    field=tokens[first_value_idx],
                    id=metadata.poll_id,
                )
            )
            continue

        if percent_indices:
            first_value_idx = percent_indices[0]
            trailing_values = [token for token in tokens[first_value_idx:] if "%" in token]
            if len(trailing_values) < 4 or not current_category:
                continue
            option_text = clean_label(" ".join(tokens[:first_value_idx]))
            candidate = normalize_option_label(option_text, topic)
            if not candidate or candidate_should_skip(candidate):
                continue
            results.append(
                PollingResult(
                    sponsor=metadata.sponsor,
                    precinct=metadata.precinct,
                    topic=topic,
                    candidate=candidate,
                    category=current_category,
                    field=tokens[first_value_idx],
                    id=metadata.poll_id,
                )
            )
            continue

        label_text = clean_label(text)
        if label_text and is_groupish_label(label_text):
            current_group, parsed_category = split_group_and_category(label_text, current_group)
            if parsed_category:
                current_category = parsed_category

    return results


def parse_gallup_page(page: fitz.Page, metadata: PollMetadata, strategy: ExtractionStrategy) -> list[PollingResult]:
    topic = "정당 지지도"
    regions = [
        (0, page.rect.width / 2 - 5),
        (page.rect.width / 2 + 5, page.rect.width),
    ]
    results: list[PollingResult] = []
    for x_min, x_max in regions:
        rows = build_logical_rows(page, x_min=x_min, x_max=x_max)
        results.extend(parse_gallup_region_rows(rows, topic, metadata, strategy))
    return results


def clean_table_cell(value: str | None) -> str:
    return clean_label((value or "").replace("\n", " "))


def parse_pdfplumber_standard_table(
    table: list[list[str | None]],
    topic: str,
    metadata: PollMetadata,
) -> list[PollingResult]:
    if len(table) < 3:
        return []

    header_row = table[0]
    response_headers: list[tuple[int, str]] = []
    for idx, cell in enumerate(header_row[4:], start=4):
        candidate = normalize_option_label(clean_table_cell(cell), topic)
        if candidate and not candidate_should_skip(candidate):
            response_headers.append((idx, candidate))

    if len(response_headers) < 2:
        return []

    results: list[PollingResult] = []
    current_group = ""
    for raw_row in table[2:]:
        row = [clean_table_cell(cell) for cell in raw_row]
        if not any(row):
            continue

        label_left = row[0] if len(row) > 0 else ""
        label_right = row[1] if len(row) > 1 else ""
        category_label = label_right or label_left
        if label_left and label_right:
            current_group = normalize_group_name(label_left)
        elif label_left and not label_right and not is_numeric(label_left):
            maybe_group = normalize_group_name(label_left)
            if maybe_group == label_left and any(ch.isdigit() for ch in label_left):
                pass
            else:
                current_group = maybe_group
                if not any(row[idx] for idx, _candidate in response_headers):
                    continue

        if category_label in {"전체", "전 체"}:
            category = "전체"
        elif current_group and category_label and category_label != current_group:
            category = f"{current_group}-{normalize_category_value(category_label)}"
        else:
            category = normalize_category_value(category_label)

        if not category:
            continue

        for idx, candidate in response_headers:
            if idx >= len(row):
                continue
            value = row[idx]
            if not is_value_token(value):
                continue
            results.append(
                PollingResult(
                    sponsor=metadata.sponsor,
                    precinct=metadata.precinct,
                    topic=topic,
                    candidate=candidate,
                    category=category,
                    field=value,
                    id=metadata.poll_id,
                )
            )
    return results


def extract_pdfplumber_results(pdf_path: Path, metadata: PollMetadata, strategy: ExtractionStrategy) -> list[PollingResult]:
    results: list[PollingResult] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text(layout=True) or ""
            topic = find_title_from_text(page_text)
            tables = page.extract_tables()
            if not tables:
                continue
            if not topic:
                first_line = next((normalize_text(line) for line in page_text.splitlines() if normalize_text(line)), "")
                topic = clean_topic(first_line)
            if not looks_like_poll_table(topic, normalize_text(page_text)) and strategy.name != "hangil_pdfplumber_matrix":
                continue
            for table in tables:
                results.extend(parse_pdfplumber_standard_table(table, topic, metadata))
    return results


def parse_page(page: fitz.Page, metadata: PollMetadata) -> list[PollingResult]:
    page_text = normalize_text(page.get_text())
    rows = build_logical_rows(page)
    topic = find_title(rows)
    strategy = select_strategy(metadata, page_text, topic)

    if strategy.parser_mode == "gallup_split_columns":
        if is_gallup_result_page(page_text):
            results = parse_gallup_page(page, metadata, strategy)
            if results:
                return results
        if not looks_like_poll_table(topic, page_text):
            return []
        return parse_cross_column_rows(rows, topic, metadata, strategy)
    if not looks_like_poll_table(topic, page_text):
        return []
    return parse_cross_column_rows(rows, topic, metadata, strategy)


def extract_pdf_results(pdf_path: Path, metadata: PollMetadata) -> list[PollingResult]:
    doc_strategy = select_strategy(metadata, "", "")
    if doc_strategy.parser_mode == "pdfplumber_table":
        results = extract_pdfplumber_results(pdf_path, metadata, doc_strategy)
        if results:
            return results

    doc = fitz.open(pdf_path)
    results: list[PollingResult] = []
    for page in doc:
        results.extend(parse_page(page, metadata))
    if results:
        return results
    return extract_pdfplumber_results(pdf_path, metadata, doc_strategy)


def dedupe_results(rows: list[PollingResult]) -> list[PollingResult]:
    seen: set[tuple[str, str, str, str, str, str, str]] = set()
    deduped: list[PollingResult] = []
    for row in rows:
        key = (row.sponsor, row.precinct, row.topic, row.candidate, row.category, row.field, row.id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def write_csv(path: Path, rows: list[PollingResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["sponsor", "precinct", "topic", "candidate", "category", "field", "id"],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(asdict(row))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract polling-result tables from downloaded NESDC result PDFs."
    )
    parser.add_argument(
        "--dataset-root",
        type=Path,
        default=DEFAULT_DATASET_ROOT,
        help="Dataset root containing html/polls and raw_pdfs subdirectories.",
    )
    parser.add_argument(
        "--output-csv",
        type=Path,
        default=None,
        help="Optional override for the final polling-results CSV path.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset_root = args.dataset_root
    html_root = dataset_root / "html" / "polls"
    raw_pdf_root = dataset_root / "raw_pdfs"
    output_csv = args.output_csv or (dataset_root / "csv" / "polling_results_only.csv")

    metadata_map = load_poll_metadata_from_html_root(html_root)
    all_results: list[PollingResult] = []

    for pdf_path in sorted(raw_pdf_root.glob("*/poll_*_result_*.pdf")):
        poll_id = pdf_path.parent.name
        metadata = metadata_map.get(poll_id, PollMetadata(poll_id=poll_id, sponsor="", precinct=""))
        all_results.extend(extract_pdf_results(pdf_path, metadata))

    all_results = dedupe_results(all_results)
    write_csv(output_csv, all_results)
    print(f"Wrote {len(all_results)} rows to {output_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
