from __future__ import annotations

import json
import os
import time
import httpx

from .base import LLMProvider, ProviderError

S = {"type": "STRING"}
arr = lambda i: {"type": "ARRAY", "items": i}
obj = lambda p, r: {"type": "OBJECT", "properties": p, "required": r}

POINT = obj({"text": S, "sources": arr(S)}, ["text", "sources"])
ACTION = obj(
    {"task": S, "owner": S, "dueDate": S, "priority": S, "sources": arr(S)},
    ["task", "sources"],
)
SPEAKER_SUM = obj({"speaker": S, "points": arr(POINT)}, ["speaker", "points"])

FULL_SCHEMA = obj(
    {
        "summary": S,
        "keyPoints": arr(POINT),
        "decisions": arr(POINT),
        "datesAndNumbers": arr(POINT),
        "openQuestions": arr(POINT),
        "actionItems": arr(ACTION),
        "speakerSummaries": arr(SPEAKER_SUM),
    },
    ["summary", "keyPoints", "speakerSummaries"],
)

SECTION_SCHEMAS = {
    "summary": obj({"summary": S}, ["summary"]),
    "keyPoints": obj({"keyPoints": arr(POINT)}, ["keyPoints"]),
    "decisions": obj({"decisions": arr(POINT)}, ["decisions"]),
    "datesAndNumbers": obj({"datesAndNumbers": arr(POINT)}, ["datesAndNumbers"]),
    "openQuestions": obj({"openQuestions": arr(POINT)}, ["openQuestions"]),
    "actionItems": obj({"actionItems": arr(ACTION)}, ["actionItems"]),
    "speakerSummaries": obj({"speakerSummaries": arr(SPEAKER_SUM)}, ["speakerSummaries"]),
}

STYLE_INSTRUCTIONS = {
    "short": "Style: SHORT — keep 'summary' to 2 concise sentences and include only the most critical points.",
    "standard": "Style: STANDARD — provide a clear, balanced paragraph for 'summary' and cover all main points.",
    "detailed": "Style: DETAILED — provide a comprehensive 'summary' and thorough bullet points preserving nuance.",
}


class GeminiLLMProvider(LLMProvider):
    """Google Gemini summarization provider."""

    def summarize(
        self,
        segments: list[dict],
        names: dict[str, str],
        section: str | None = None,
        style: str = "standard",
    ) -> dict:
        key, model = os.environ.get("GEMINI_API_KEY"), os.environ.get("GEMINI_MODEL")
        if not key or not model:
            raise ProviderError("Set GEMINI_API_KEY and GEMINI_MODEL in backend/.env")

        if section and section not in SECTION_SCHEMAS:
            raise ProviderError(f"Unknown summary section: {section}")

        style_key = (style or "standard").lower()
        style_hint = STYLE_INSTRUCTIONS.get(style_key, STYLE_INSTRUCTIONS["standard"])

        lines = "\n".join(
            f"[{s['id']} | {s['start']:.0f}s] {names.get(s['speaker'], s['speaker'])}: {s['text']}"
            for s in segments
        )
        base_rules = (
            "Summarise this conversation using ONLY the transcript content. Do NOT invent names, dates, amounts, or facts. "
            "Every transcript line has an ID like s1, s2. For every point or action item, include `sources` "
            "listing the exact segment IDs (e.g. [\"s1\", \"s3\"]) that support it. "
            "CRITICAL: Do NOT mention 'Speaker 1', 'Speaker 2', etc. in summary, keyPoints, decisions, actionItems, "
            "datesAndNumbers, or openQuestions; put speaker-specific points ONLY in speakerSummaries. "
            "For actionItems, extract owner, dueDate (empty string if none stated), and priority ('low', 'medium', or 'high'). "
            f"Keep Tamil, Tanglish and English terms as spoken. {style_hint}"
        )
        if section:
            prompt = f"{base_rules}\nGenerate ONLY the `{section}` section.\n\nTRANSCRIPT:\n{lines}"
            schema = SECTION_SCHEMAS[section]
        else:
            prompt = (
                f"{base_rules}\n"
                "'keyPoints', 'decisions', 'actionItems', 'datesAndNumbers', 'openQuestions': "
                "extract every item that appears, empty list only if none.\n\n"
                f"TRANSCRIPT:\n{lines}"
            )
            schema = FULL_SCHEMA

        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 8192,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(4):
            try:
                r = httpx.post(url, json=body, headers={"x-goog-api-key": key}, timeout=120)
            except httpx.HTTPError:
                r = None
            if r is not None and r.status_code == 200:
                try:
                    c = r.json()["candidates"][0]
                    if c.get("finishReason") == "MAX_TOKENS":
                        raise ProviderError("Summary was cut off. Try again.")
                    text = "".join(
                        p.get("text", "")
                        for p in c["content"]["parts"]
                        if not p.get("thought")
                    )
                    return json.loads(text)
                except ProviderError:
                    raise
                except Exception:
                    raise ProviderError("Gemini returned an unreadable answer.")
            code = r.status_code if r is not None else None
            if code in (401, 403):
                raise ProviderError("Gemini key rejected.")
            if code == 404:
                raise ProviderError("Gemini model name not found. Check GEMINI_MODEL.")
            if code is not None and code not in (429, 500, 502, 503, 504):
                raise ProviderError(f"Gemini error ({code}).")
            if attempt < 3:
                time.sleep((2, 5, 12)[attempt])
            elif code == 429:
                raise ProviderError("Gemini quota or rate limit reached. Wait and retry.")
        raise ProviderError("Gemini is busy. Please try again in a few minutes.")
