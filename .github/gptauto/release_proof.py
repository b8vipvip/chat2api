"""Strict evidence helpers for GPTAuto release reconciliation."""
from __future__ import annotations
import re
_VERSION_RE = re.compile(r"(?<![A-Za-z0-9_.])v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?(?![A-Za-z0-9_.])", re.I)
_SUPERSEDED_RE = re.compile(r"\bsupersed(?:ed|es|ing)?\b", re.I)
_ALREADY_PUBLISHED_RE = re.compile(r"\balready\s+(?:been\s+)?published\b|\bpublished\s+already\b|\brelease\s+already\s+exists\b", re.I)

def extract_release_tag(*texts: object) -> str:
    for value in texts:
        match = _VERSION_RE.search(str(value or ""))
        if match:
            return "v" + match.group(0).lstrip("vV")
    return ""

def is_superseded_release_pr(*texts: object) -> bool:
    combined = "\n".join(str(value or "") for value in texts)
    return bool(_SUPERSEDED_RE.search(combined) and _ALREADY_PUBLISHED_RE.search(combined))

def release_covers_merge(tag_sha: str, merge_sha: str, main_sha: str,
                         tag_to_merge_status: str, merge_to_tag_status: str,
                         tag_to_main_status: str, merge_to_main_status: str,
                         *, superseded: bool = False) -> bool:
    """Accept exact/descendant release proof, or an explicitly superseding ancestor tag."""
    tag_sha = str(tag_sha or "").strip().lower()
    merge_sha = str(merge_sha or "").strip().lower()
    main_sha = str(main_sha or "").strip().lower()
    if not tag_sha or not merge_sha or not main_sha:
        return False
    tag_to_main = str(tag_to_main_status or "").strip().lower()
    merge_to_main = str(merge_to_main_status or "").strip().lower()
    if not ((tag_sha == main_sha or tag_to_main in {"ahead", "identical"})
            and (merge_sha == main_sha or merge_to_main in {"ahead", "identical"})):
        return False
    if tag_sha == merge_sha:
        return True
    if str(merge_to_tag_status or "").strip().lower() == "ahead":
        return True
    return bool(superseded and str(tag_to_merge_status or "").strip().lower() == "ahead")
