from __future__ import annotations

import os
import pathlib
from typing import Any

import numpy as np

from .db import DATA

DEFAULT_THRESHOLD = float(os.environ.get("SPEAKER_MATCH_THRESHOLD", "0.72"))
AMBIGUITY_MARGIN = float(os.environ.get("SPEAKER_AMBIGUITY_MARGIN", "0.05"))
TARGET_SR = 16000

_classifier: Any = None
_load_error: str | None = None


def get_classifier():
    """Lazily load SpeechBrain ECAPA-TDNN model."""
    global _classifier, _load_error
    if _classifier is not None:
        return _classifier
    if _load_error is not None:
        return None
    try:
        from speechbrain.inference.speaker import EncoderClassifier
        from speechbrain.utils.fetching import LocalStrategy

        savedir = DATA / "models" / "ecapa"
        savedir.mkdir(parents=True, exist_ok=True)
        _classifier = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(savedir),
            run_opts={"device": "cpu"},
            local_strategy=LocalStrategy.COPY,
        )
        return _classifier
    except Exception as e:
        _load_error = str(e)
        return None


def is_model_available() -> bool:
    return get_classifier() is not None


def decode_audio_16k(audio_path: pathlib.Path) -> np.ndarray:
    """Decode any audio file to mono 16kHz float32 numpy array using PyAV."""
    import av

    resampler = av.AudioResampler(format="flt", layout="mono", rate=TARGET_SR)
    chunks: list[np.ndarray] = []
    with av.open(str(audio_path)) as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            return np.zeros(0, dtype=np.float32)
        for frame in container.decode(stream):
            for out_frame in resampler.resample(frame):
                arr = out_frame.to_ndarray()
                chunks.append(arr.reshape(-1).astype(np.float32))
        for out_frame in resampler.resample(None):
            arr = out_frame.to_ndarray()
            chunks.append(arr.reshape(-1).astype(np.float32))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks)


def _l2_norm(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-9:
        return vec
    return vec / norm


def is_usable_audio(samples: np.ndarray, min_secs: float = 0.8, min_rms: float = 0.003) -> bool:
    """Check minimum duration and RMS energy to skip silence or ultra-short clips."""
    if len(samples) < int(min_secs * TARGET_SR):
        return False
    rms = float(np.sqrt(np.mean(np.square(samples))))
    return rms >= min_rms


def extract_embedding_from_samples(samples: np.ndarray) -> list[float] | None:
    """Compute a normalized 192-d ECAPA-TDNN embedding from 16kHz mono samples."""
    clf = get_classifier()
    if clf is None or len(samples) < int(0.4 * TARGET_SR):
        return None
    import torch

    with torch.no_grad():
        tensor = torch.from_numpy(samples).unsqueeze(0)
        emb = clf.encode_batch(tensor).squeeze().cpu().numpy().astype(np.float32)
    return _l2_norm(emb).tolist()


def extract_segment_embeddings(audio_path: pathlib.Path, segments: list[dict]) -> dict[str, list[float]]:
    """Extract normalized ECAPA-TDNN embeddings for each usable transcript segment."""
    if not segments:
        return {}
    clf = get_classifier()
    if clf is None:
        return {}
    try:
        audio = decode_audio_16k(audio_path)
    except Exception:
        return {}
    if len(audio) == 0:
        return {}

    seg_embs: dict[str, list[float]] = {}
    for s in segments:
        sid = s.get("id")
        if not sid:
            continue
        start_i = max(0, int(float(s.get("start", 0)) * TARGET_SR))
        end_i = min(len(audio), int(float(s.get("end", 0)) * TARGET_SR))
        clip = audio[start_i:end_i]
        if not is_usable_audio(clip, min_secs=0.8):
            continue
        emb = extract_embedding_from_samples(clip)
        if emb is not None:
            seg_embs[sid] = emb
    return seg_embs


def detect_mixed_clusters(
    seg_embs: dict[str, list[float]],
    segments: list[dict],
    intra_threshold: float = 0.50,
) -> dict[str, float]:
    """
    Detect diarized speaker clusters that likely contain merged speakers.
    Returns {speaker_label: min_pairwise_similarity} for clusters below intra_threshold.
    """
    by_sp: dict[str, list[list[float]]] = {}
    for s in segments:
        sid = s.get("id")
        if sid in seg_embs:
            by_sp.setdefault(s["speaker"], []).append(seg_embs[sid])

    flagged: dict[str, float] = {}
    for sp, embs in by_sp.items():
        if len(embs) < 2:
            continue
        min_sim = 1.0
        for i in range(len(embs)):
            for j in range(i + 1, len(embs)):
                sim = cosine_similarity(embs[i], embs[j])
                if sim < min_sim:
                    min_sim = sim
        if min_sim < intra_threshold:
            flagged[sp] = round(min_sim, 4)
    return flagged


def cluster_segments_ecapa(
    seg_embs: dict[str, list[float]],
    distance_threshold: float = 0.45,
) -> dict[str, int]:
    """Independently cluster segment ECAPA embeddings using agglomerative cosine clustering."""
    if len(seg_embs) < 2:
        return {sid: 1 for sid in seg_embs}
    from scipy.cluster.hierarchy import fclusterdata

    sids = list(seg_embs.keys())
    mat = np.asarray([seg_embs[sid] for sid in sids], dtype=np.float32)
    labels = fclusterdata(mat, t=distance_threshold, criterion="distance", metric="cosine", method="average")
    return {sid: int(lbl) for sid, lbl in zip(sids, labels)}


def compare_diarization(
    segments: list[dict],
    seg_embs: dict[str, list[float]],
    profiles: list[Any] | None = None,
    hint_threshold: float = 0.60,
) -> dict:
    """
    Compare Sarvam diarization against independent ECAPA segment clustering.
    Flags merged speakers (high internal variance), split-speaker candidates,
    and individual segments whose ECAPA embedding strongly resembles a saved profile.
    """
    sarvam_speakers = sorted({s["speaker"] for s in segments})
    mixed = detect_mixed_clusters(seg_embs, segments)
    clusters = cluster_segments_ecapa(seg_embs)
    est_count = len(set(clusters.values())) if clusters else len(sarvam_speakers)

    # Check if two different Sarvam speakers have very similar centroids (split candidate)
    centroids: dict[str, np.ndarray] = {}
    for s in segments:
        sid = s.get("id")
        if sid in seg_embs:
            centroids.setdefault(s["speaker"], []).append(np.asarray(seg_embs[sid], dtype=np.float32))
    avg_centroids = {sp: _l2_norm(np.mean(vecs, axis=0)).tolist() for sp, vecs in centroids.items()}

    split_candidates: list[dict] = []
    sp_list = sorted(avg_centroids.keys())
    for i in range(len(sp_list)):
        for j in range(i + 1, len(sp_list)):
            sim = cosine_similarity(avg_centroids[sp_list[i]], avg_centroids[sp_list[j]])
            if sim >= 0.78:
                split_candidates.append({"a": sp_list[i], "b": sp_list[j], "similarity": round(sim, 4)})

    consented = [p for p in (profiles or []) if getattr(p, "consent_given", False)]
    segment_hints: list[dict] = []
    if consented:
        for s in segments:
            sid = s.get("id")
            if sid not in seg_embs:
                continue
            best_score, best_name = 0.0, ""
            for p in consented:
                samples = [sm.embedding for sm in (getattr(p, "samples", None) or []) if getattr(sm, "embedding", None)]
                if not samples and getattr(p, "embedding", None):
                    samples = [p.embedding]
                if not samples:
                    continue
                sc = max(cosine_similarity(seg_embs[sid], sm) for sm in samples)
                if sc > best_score:
                    best_score, best_name = sc, p.name
            if best_score >= hint_threshold and best_name:
                segment_hints.append(
                    {
                        "segment_id": sid,
                        "speaker": s["speaker"],
                        "suggested_name": best_name,
                        "score": round(best_score, 4),
                    }
                )

    return {
        "sarvam_speaker_count": len(sarvam_speakers),
        "estimated_speaker_count": est_count,
        "mixed_speakers": mixed,
        "split_candidates": split_candidates,
        "segment_hints": segment_hints,
        "has_disagreement": bool(mixed or split_candidates or est_count != len(sarvam_speakers)),
    }


def extract_speaker_embeddings(audio_path: pathlib.Path, segments: list[dict]) -> dict[str, list[float]]:
    """Extract one normalized voice embedding per diarized speaker label."""
    if not segments:
        return {}
    clf = get_classifier()
    if clf is None:
        return {}
    try:
        audio = decode_audio_16k(audio_path)
    except Exception:
        return {}
    if len(audio) == 0:
        return {}

    by_speaker: dict[str, list[dict]] = {}
    for seg in segments:
        by_speaker.setdefault(seg["speaker"], []).append(seg)

    max_samples = 30 * TARGET_SR
    embeddings: dict[str, list[float]] = {}
    for speaker, segs in by_speaker.items():
        parts: list[np.ndarray] = []
        total = 0
        for s in segs:
            start_i = max(0, int(float(s.get("start", 0)) * TARGET_SR))
            end_i = min(len(audio), int(float(s.get("end", 0)) * TARGET_SR))
            if end_i - start_i < int(0.3 * TARGET_SR):
                continue
            parts.append(audio[start_i:end_i])
            total += end_i - start_i
            if total >= max_samples:
                break
        if not parts:
            continue
        clip = np.concatenate(parts)[:max_samples]
        emb = extract_embedding_from_samples(clip)
        if emb is not None:
            embeddings[speaker] = emb
    return embeddings


def cosine_similarity(a: list[float], b: list[float]) -> float:
    va = _l2_norm(np.asarray(a, dtype=np.float32))
    vb = _l2_norm(np.asarray(b, dtype=np.float32))
    if va.shape != vb.shape or va.size == 0:
        return 0.0
    return float(np.dot(va, vb))


def match_speakers(
    speaker_embeddings: dict[str, list[float]],
    profiles: list[Any],
    threshold: float = DEFAULT_THRESHOLD,
    margin: float = AMBIGUITY_MARGIN,
) -> dict[str, dict]:
    """
    Match diarized speakers against consented VoiceProfiles.
    Applies confidence threshold, ambiguity margin, and duplicate-speaker collision safeguards.
    """
    consented = [p for p in profiles if getattr(p, "consent_given", False) and getattr(p, "embedding", None)]
    results: dict[str, dict] = {}
    candidates: list[tuple[float, str, Any]] = []

    unknown_idx = 0

    def next_unknown() -> str:
        nonlocal unknown_idx
        unknown_idx += 1
        return f"Unknown Speaker {unknown_idx}"

    def _profile_score(emb: list[float], prof: Any) -> float:
        samples = [s.embedding for s in (getattr(prof, "samples", None) or []) if getattr(s, "embedding", None)]
        if not samples and getattr(prof, "embedding", None):
            samples = [prof.embedding]
        if not samples:
            return 0.0
        return max(cosine_similarity(emb, s_emb) for s_emb in samples)

    for speaker, emb in speaker_embeddings.items():
        scored = sorted(
            ((_profile_score(emb, p), p) for p in consented),
            key=lambda x: x[0],
            reverse=True,
        )
        if not scored:
            results[speaker] = {"name": next_unknown(), "confidence": 0.0, "profile_id": None}
            continue
        best_score, best_prof = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else -1.0
        if best_score >= threshold and (best_score - second_score) >= margin:
            candidates.append((best_score, speaker, best_prof))
        else:
            results[speaker] = {"name": next_unknown(), "confidence": round(best_score, 4), "profile_id": None}

    # Prevent two different diarized speakers from claiming the same profile
    used_profiles: set[str] = set()
    for score, speaker, prof in sorted(candidates, key=lambda x: x[0], reverse=True):
        if prof.id in used_profiles:
            results[speaker] = {"name": next_unknown(), "confidence": round(score, 4), "profile_id": None}
        else:
            used_profiles.add(prof.id)
            results[speaker] = {"name": prof.name, "confidence": round(score, 4), "profile_id": prof.id}

    return results


def merge_embeddings(old_emb: list[float], new_emb: list[float], old_count: int) -> list[float]:
    va = np.asarray(old_emb, dtype=np.float32)
    vb = np.asarray(new_emb, dtype=np.float32)
    merged = (va * max(1, old_count) + vb) / (max(1, old_count) + 1)
    return _l2_norm(merged).tolist()
