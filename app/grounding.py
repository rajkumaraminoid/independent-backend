from __future__ import annotations

import re

# Matches numbers, currency amounts, percentages, times, and common date patterns.
_TOKEN_RE = re.compile(
    r"(?:"
    r"(?:₹|\$|€|£|Rs\.?|INR|USD)\s*\d[\d,]*(?:\.\d+)?"
    r"|\b\d{1,4}[-/]\d{1,2}(?:[-/]\d{2,4})?\b"
    r"|\b\d{1,2}:\d{2}(?:\s*[ap]m)?\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}(?:,?\s+\d{2,4})?\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?:\s+\d{2,4})?\b"
    r"|\b\d[\d,]*(?:\.\d+)?%?"
    r")",
    re.IGNORECASE,
)


def _norm(val: str) -> str:
    return re.sub(r"[\s,]+", "", val.lower()).replace("rs.", "rs")


def extract_fact_tokens(text: str) -> list[str]:
    return [m.group(0).strip() for m in _TOKEN_RE.finditer(text or "") if m.group(0).strip()]


_TIME_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\s*$", re.IGNORECASE)


def _time_matches_cited(tok: str, cited_raw: str, cited_norm: str) -> bool:
    m = _TIME_RE.match(tok)
    if not m:
        return False
    hr = int(m.group(1))
    mn = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if hr > 23 or mn > 59:
        return False
    # Only treat as time if it has ':' or AM/PM
    if m.group(2) is None and not ampm:
        return False

    h12 = hr % 12 or 12
    h24 = hr
    if ampm == "pm" and hr < 12:
        h24 = hr + 12
    elif ampm == "am" and hr == 12:
        h24 = 0

    candidates = {
        f"{h12}:{mn:02d}",
        f"{h24}:{mn:02d}",
        f"{h24:02d}:{mn:02d}",
    }
    if ampm:
        candidates.add(f"{h12}:{mn:02d}{ampm}")
        if mn == 0:
            candidates.add(f"{h12}{ampm}")
    if any(c in cited_norm for c in candidates):
        return True
    if mn == 0 and re.search(rf"\b(?:{h12}|{h24}|{h24:02d})\b", cited_raw):
        return True
    return False


def find_unsupported_tokens(text: str, sources: list[str], seg_map: dict[str, str]) -> list[str]:
    tokens = extract_fact_tokens(text)
    if not tokens:
        return []
    if not sources:
        return tokens
    cited_text = " ".join(seg_map.get(sid, "") for sid in sources)
    cited_norm = _norm(cited_text)
    if not cited_norm:
        return tokens
    unsupported: list[str] = []
    for tok in tokens:
        t_norm = _norm(tok)
        # Also allow bare digits if currency/percent prefix differs
        digits = re.sub(r"[^\d.]", "", t_norm)
        if t_norm in cited_norm:
            continue
        if _time_matches_cited(tok, cited_text, cited_norm):
            continue
        if digits and digits in cited_norm and len(digits) >= 1 and not any(c.isalpha() for c in t_norm):
            continue
        unsupported.append(tok)
    return unsupported


def _normalize_point(item, seg_map: dict[str, str]) -> dict:
    if isinstance(item, str):
        text = item
        sources: list[str] = []
    elif isinstance(item, dict):
        text = str(item.get("text") or "")
        sources = [str(s) for s in (item.get("sources") or []) if str(s) in seg_map]
    else:
        text = str(item)
        sources = []
    bad = find_unsupported_tokens(text, sources, seg_map)
    return {
        "text": text,
        "sources": sources,
        "unsupported": len(bad) > 0,
        "unsupportedTokens": bad,
    }


def _normalize_action(item, seg_map: dict[str, str]) -> dict:
    if isinstance(item, str):
        task, owner, due_date, priority, sources = item, "", "", "medium", []
    elif isinstance(item, dict):
        task = str(item.get("task") or item.get("text") or "")
        owner = str(item.get("owner") or "")
        due_date = str(item.get("dueDate") or item.get("due_date") or "")
        prio = str(item.get("priority") or "medium").lower()
        priority = prio if prio in ("low", "medium", "high") else "medium"
        sources = [str(s) for s in (item.get("sources") or []) if str(s) in seg_map]
    else:
        task, owner, due_date, priority, sources = str(item), "", "", "medium", []
    bad = find_unsupported_tokens(task, sources, seg_map)
    return {
        "task": task,
        "owner": owner,
        "dueDate": due_date,
        "priority": priority,
        "sources": sources,
        "unsupported": len(bad) > 0,
        "unsupportedTokens": bad,
    }


def verify_summary(data: dict, segments: list[dict]) -> dict:
    """Normalize summary structure and flag numbers/dates/amounts missing from cited lines."""
    if not isinstance(data, dict):
        return {}
    seg_map = {s["id"]: s.get("text", "") for s in segments if "id" in s}
    out = dict(data)
    out["summary"] = str(data.get("summary") or "")

    for key in ("keyPoints", "decisions", "datesAndNumbers", "openQuestions"):
        if key in data and isinstance(data[key], list):
            out[key] = [_normalize_point(x, seg_map) for x in data[key]]

    if "actionItems" in data and isinstance(data["actionItems"], list):
        out["actionItems"] = [_normalize_action(x, seg_map) for x in data["actionItems"]]

    if "speakerSummaries" in data and isinstance(data["speakerSummaries"], list):
        speakers_out = []
        for entry in data["speakerSummaries"]:
            if not isinstance(entry, dict):
                continue
            pts = entry.get("points") or []
            speakers_out.append(
                {
                    "speaker": str(entry.get("speaker") or ""),
                    "points": [_normalize_point(p, seg_map) for p in pts],
                }
            )
        out["speakerSummaries"] = speakers_out

    return out
