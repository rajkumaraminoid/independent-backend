from __future__ import annotations

import json
import os
import pathlib
import tempfile

from .base import ProviderError, STTProvider

_LANG_MAP = {
    "auto": "unknown",
    "tanglish": "unknown",
    "ta": "ta-IN",
    "en": "en-IN",
}


class SarvamSTTProvider(STTProvider):
    """Sarvam AI speech-to-text provider with diarization."""

    def transcribe(self, path: pathlib.Path, num_speakers: int | None = None, language_hint: str = "auto") -> list[dict]:
        key = os.environ.get("SARVAM_API_KEY")
        if not key:
            raise ProviderError("SARVAM_API_KEY is not set in backend/.env")
        lang_code = _LANG_MAP.get((language_hint or "auto").lower(), "unknown")
        try:
            from sarvamai import SarvamAI

            job_kwargs = {
                "model": os.environ.get("SARVAM_MODEL", "saaras:v3"),
                "mode": "codemix",
                "language_code": lang_code,
                "with_diarization": True,
            }
            if num_speakers is not None and num_speakers > 0:
                job_kwargs["num_speakers"] = num_speakers
            job = SarvamAI(api_subscription_key=key).speech_to_text_job.create_job(**job_kwargs)
            job.upload_files(file_paths=[str(path)])
            job.start()
            job.wait_until_complete(timeout=1800)
            with tempfile.TemporaryDirectory() as d:
                job.download_outputs(output_dir=d)
                files = list(pathlib.Path(d).glob("*.json"))
                if not files:
                    raise ProviderError("Sarvam returned no transcript.")
                raw = json.loads(files[0].read_text(encoding="utf-8"))
        except ProviderError:
            raise
        except Exception as e:
            code = getattr(e, "status_code", None)
            raise ProviderError(
                "Sarvam has no credits left."
                if code == 402
                else f"Speech-to-text failed ({code or type(e).__name__})."
            )

        ids, segs = {}, []
        for i, entry in enumerate((raw.get("diarized_transcript") or {}).get("entries") or []):
            n = ids.setdefault(str(entry.get("speaker_id")), len(ids) + 1)
            segs.append(
                {
                    "id": f"s{i + 1}",
                    "speaker": f"Speaker {n}",
                    "start": float(entry.get("start_time_seconds") or 0),
                    "end": float(entry.get("end_time_seconds") or 0),
                    "text": str(entry.get("transcript") or ""),
                }
            )
        if not segs and raw.get("transcript"):
            segs = [
                {
                    "id": "s1",
                    "speaker": "Speaker 1",
                    "start": 0.0,
                    "end": 0.0,
                    "text": str(raw["transcript"]),
                }
            ]
        if not segs:
            raise ProviderError("No speech was found in the recording.")
        return segs
