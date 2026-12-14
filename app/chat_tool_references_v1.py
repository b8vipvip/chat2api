"""Bounded extraction and validation of citation cards from native tool metadata."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .native_content_v1 import _safe_external_link


MAX_TOOL_REFERENCES = 32
_MAX_METADATA_NODES = 2048
_MAX_METADATA_DEPTH = 6
_ROOT_KEYS = (
    "citations",
    "content_references",
    # Citation-bearing Responses envelopes must be visited before large
    # unrelated search-result payloads consume the bounded traversal budget.
    "annotations",
    "citation_annotations",
    "url_citation",
    "source_references",
    "tool_references",
    "references",
    "sources",
    "web_search_results",
    "search_result_groups",
    "search_results",
)
_ROOT_KEY_PRIORITY = {key: index for index, key in enumerate(_ROOT_KEYS)}
_URL_KEYS = (
    "url", "href", "safe_url", "source_url", "web_url", "link_url",
    "canonical_url", "resolved_url", "target_url",
)
_URL_LIST_KEYS = ("safe_urls", "urls")
_TITLE_KEYS = (
    "title", "display_title", "name", "label", "source_name",
    "source_title", "site_name", "publisher",
)
_SNIPPET_KEYS = ("snippet", "description", "excerpt", "summary", "matched_text")
_ID_KEYS = (
    "ref_id", "citation_id", "reference_id", "source_id", "result_id",
    "annotation_id", "source_ref", "id",
)
_REFERENCE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _plain_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    return " ".join(cleaned.split())[:limit]


def _reference_id(value: Any) -> str:
    candidate = _plain_text(value, 128)
    return candidate if _REFERENCE_ID_RE.fullmatch(candidate) else ""


def _citation_offset(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 1_000_000 else None


_TRACKING_REFERENCE_QUERY_PARAM = re.compile(
    r"^(?:utm_.+|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|_hsenc|_hsmi|yclid|igshid|mkt_tok|vero_id|ref_src|srsltid)$",
    re.I,
)


def _canonical_reference_url(value: str) -> str:
    """Normalize tracking-only URL differences for source-card identity."""
    try:
        parts = urlsplit(str(value or ""))
        host = (parts.hostname or "").lower()
        if not host:
            return str(value or "")
        scheme = parts.scheme.lower()
        port = parts.port
        default_port = 443 if scheme == "https" else 80 if scheme == "http" else None
        display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        netloc = display_host if port is None or port == default_port else f"{display_host}:{port}"
        query = [
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if not _TRACKING_REFERENCE_QUERY_PARAM.match(key)
        ]
        query.sort(key=lambda pair: (pair[0].lower(), pair[1]))
        return urlunsplit((scheme, netloc, parts.path or "/", urlencode(query, doseq=True), ""))
    except (TypeError, ValueError):
        return str(value or "")


def normalize_tool_references(value: Any) -> list[dict[str, Any]]:
    """Validate and deduplicate source cards while retaining all inline citation IDs."""
    if not isinstance(value, list):
        return []
    rows: list[dict[str, Any]] = []
    ids_by_row: list[list[str]] = []
    ranges_by_row: list[list[dict[str, Any]]] = []
    index_by_url: dict[str, int] = {}
    index_by_id: dict[str, int] = {}

    for item in value[: MAX_TOOL_REFERENCES * 4]:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not _safe_external_link(url):
            continue
        title = str(item.get("title") or "").strip()[:300]
        snippet = str(item.get("snippet") or "").strip()[:1200]
        reference_id = _reference_id(item.get("id"))

        ids: list[str] = []
        raw_ids = item.get("ids")
        if isinstance(raw_ids, list):
            for raw_id in raw_ids[:MAX_TOOL_REFERENCES]:
                safe_id = _reference_id(raw_id)
                if safe_id and safe_id not in ids:
                    ids.append(safe_id)
        if reference_id and reference_id not in ids:
            ids.insert(0, reference_id)

        ranges: list[dict[str, Any]] = []
        raw_ranges = item.get("ranges")
        if isinstance(raw_ranges, list):
            for raw_range in raw_ranges[:MAX_TOOL_REFERENCES]:
                if not isinstance(raw_range, dict):
                    continue
                range_id = _reference_id(raw_range.get("id"))
                range_start = _citation_offset(raw_range.get("start_index"))
                range_end = _citation_offset(raw_range.get("end_index"))
                if not range_id or range_start is None or range_end is None or range_end <= range_start:
                    continue
                candidate = {"id": range_id, "start_index": range_start, "end_index": range_end}
                if candidate not in ranges:
                    ranges.append(candidate)
                if range_id not in ids:
                    ids.append(range_id)

        start_index = _citation_offset(item.get("start_index"))
        end_index = _citation_offset(item.get("end_index"))
        if reference_id and start_index is not None and end_index is not None and end_index > start_index:
            candidate = {"id": reference_id, "start_index": start_index, "end_index": end_index}
            if candidate not in ranges:
                ranges.append(candidate)

        canonical_url = _canonical_reference_url(url)
        row_index = index_by_url.get(canonical_url)
        if row_index is None:
            row_index = next((index_by_id[safe_id] for safe_id in ids if safe_id in index_by_id), None)

        if row_index is None:
            if len(rows) >= MAX_TOOL_REFERENCES:
                continue
            row_index = len(rows)
            rows.append({"url": url, "title": title, "snippet": snippet})
            ids_by_row.append([])
            ranges_by_row.append([])
        else:
            existing = rows[row_index]
            if not existing.get("title") and title:
                existing["title"] = title
            if not existing.get("snippet") and snippet:
                existing["snippet"] = snippet

        for safe_id in ids:
            if safe_id not in ids_by_row[row_index]:
                ids_by_row[row_index].append(safe_id)
            index_by_id[safe_id] = row_index
        for candidate in ranges:
            if candidate not in ranges_by_row[row_index]:
                ranges_by_row[row_index].append(candidate)
        index_by_url[canonical_url] = row_index

    normalized: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        result = dict(row)
        if not result.get("title"):
            result["title"] = urlsplit(str(result.get("url") or "")).netloc
        ids = ids_by_row[index]
        if ids:
            result["id"] = ids[0]
            if len(ids) > 1:
                result["ids"] = ids
        ranges = ranges_by_row[index]
        if len(ranges) == 1 and (not ids or ranges[0]["id"] == ids[0]):
            result["start_index"] = ranges[0]["start_index"]
            result["end_index"] = ranges[0]["end_index"]
        elif ranges:
            result["ranges"] = ranges
        normalized.append(result)
    return normalized


def extract_tool_references(metadata: Any) -> list[dict[str, Any]]:
    """Extract only bounded citation/search-result roots from Worker metadata."""
    if not isinstance(metadata, dict):
        return []
    candidates: list[dict[str, Any]] = []
    visited = 0

    def visit(value: Any, depth: int = 0, inherited_title: str = "",
              inherited_snippet: str = "", inherited_start: int | None = None,
              inherited_end: int | None = None) -> None:
        nonlocal visited
        if depth > _MAX_METADATA_DEPTH or visited >= _MAX_METADATA_NODES or len(candidates) >= 128:
            return
        visited += 1
        if isinstance(value, list):
            for item in value[:32]:
                visit(item, depth + 1, inherited_title, inherited_snippet, inherited_start, inherited_end)
            return
        if not isinstance(value, dict):
            return

        title = next(
            (_plain_text(value.get(key), 180) for key in _TITLE_KEYS
             if _plain_text(value.get(key), 180)),
            inherited_title,
        )
        snippet = next(
            (_plain_text(value.get(key), 420) for key in _SNIPPET_KEYS
             if _plain_text(value.get(key), 420)),
            inherited_snippet,
        )
        reference_id = next(
            (_reference_id(value.get(key)) for key in _ID_KEYS
             if _reference_id(value.get(key))),
            "",
        )
        start_index = _citation_offset(value.get("start_index"))
        end_index = _citation_offset(value.get("end_index"))
        if start_index is None:
            start_index = inherited_start
        if end_index is None:
            end_index = inherited_end

        def add_candidate(raw_url: str) -> None:
            candidate: dict[str, Any] = {"url": raw_url, "title": title, "snippet": snippet}
            if reference_id:
                candidate["id"] = reference_id
            if start_index is not None and end_index is not None and start_index < end_index:
                candidate["start_index"] = start_index
                candidate["end_index"] = end_index
            candidates.append(candidate)

        for key in _URL_KEYS:
            raw_url = value.get(key)
            if isinstance(raw_url, str):
                add_candidate(raw_url)
            elif isinstance(raw_url, list):
                for item in raw_url[:16]:
                    if isinstance(item, str):
                        add_candidate(item)
                    elif isinstance(item, (dict, list)):
                        visit(item, depth + 1, title, snippet, start_index, end_index)

        for key in _URL_LIST_KEYS:
            raw_urls = value.get(key)
            if isinstance(raw_urls, list):
                for item in raw_urls[:16]:
                    if isinstance(item, str):
                        add_candidate(item)
                    elif isinstance(item, (dict, list)):
                        visit(item, depth + 1, title, snippet, start_index, end_index)

        # Visit citation-bearing nested envelopes before large search-result
        # arrays; URL values have already been handled by the direct-key pass.
        for child_key in sorted(value, key=lambda key: _ROOT_KEY_PRIORITY.get(key, len(_ROOT_KEYS))):
            if child_key in _URL_KEYS or child_key in _URL_LIST_KEYS:
                continue
            child = value[child_key]
            if isinstance(child, (dict, list)):
                visit(child, depth + 1, title, snippet, start_index, end_index)

    for key in _ROOT_KEYS:
        if key in metadata:
            visit(metadata[key])
    return normalize_tool_references(candidates)



def _utf16_to_codepoint_offset(text: str, offset: int) -> int | None:
    """Convert a browser/Responses UTF-16 offset without splitting a surrogate pair."""
    units = 0
    for index, character in enumerate(text):
        if units == offset:
            return index
        units += 2 if ord(character) > 0xFFFF else 1
        if units > offset:
            return None
    return len(text) if units == offset else None


def apply_inline_citation_markers(
    text: str, references: Any,
) -> str:
    """Insert the renderer's inert citation marker after validated annotation spans."""
    if not isinstance(text, str) or not text or len(text) > 1_000_000:
        return text if isinstance(text, str) else ""
    if "\uE200cite\uE202" in text:
        # Preserve native markers already embedded upstream; never double-link.
        return text
    rows = normalize_tool_references(references)
    by_end: dict[int, list[str]] = {}
    for reference in rows:
        raw_ranges = reference.get("ranges")
        ranges = raw_ranges if isinstance(raw_ranges, list) else [{
            "id": reference.get("id"),
            "start_index": reference.get("start_index"),
            "end_index": reference.get("end_index"),
        }]
        for span in ranges[:MAX_TOOL_REFERENCES]:
            if not isinstance(span, dict):
                continue
            reference_id = _reference_id(span.get("id"))
            start_index = _citation_offset(span.get("start_index"))
            end_index = _citation_offset(span.get("end_index"))
            if not reference_id or start_index is None or end_index is None or end_index <= start_index:
                continue
            start = _utf16_to_codepoint_offset(text, start_index)
            end = _utf16_to_codepoint_offset(text, end_index)
            if start is None or end is None or start >= end or end > len(text):
                continue
            ids = by_end.setdefault(end, [])
            if reference_id not in ids:
                ids.append(reference_id)
    result = text
    marker_open = "\uE200cite\uE202"
    marker_separator = "\uE202"
    marker_close = "\uE201"
    for end in sorted(by_end, reverse=True):
        marker = marker_open + marker_separator.join(by_end[end]) + marker_close
        result = result[:end] + marker + result[end:]
    return result
