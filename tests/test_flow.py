from fastapi.testclient import TestClient
from app import providers
from app.main import app
c = TestClient(app)
SEG = [{"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "hello"}, {"id": "s2", "speaker": "Speaker 2", "start": 2, "end": 3, "text": "hi"}]
FILE = {"file": ("a.webm", b"x", "audio/webm")}

def acct(email, **kw):
    r = c.post("/api/auth/register", json={"email": email, "password": "long-password-1", **kw})
    return r, {"Authorization": "Bearer " + r.json().get("token", "")}

def test_auth_and_isolation(monkeypatch):
    monkeypatch.setattr(providers, "transcribe", lambda p, n: SEG)
    monkeypatch.setattr(providers, "summarize", lambda s, n: {"summary": "x", "keyPoints": [], "speakerSummaries": []})
    assert c.get("/api/recordings").status_code == 401
    assert c.get("/api/auth/status").json()["needsSetup"] is True
    r, a = acct("a@x.test"); assert r.status_code == 201 and r.json()["user"]["role"] == "admin"
    assert acct("b@x.test")[0].status_code == 403
    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    r, b = acct("b@x.test"); assert r.json()["user"]["role"] == "member"
    assert acct("a@x.test")[0].status_code == 409
    assert c.post("/api/auth/login", json={"email": "a@x.test", "password": "wrong-password"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "a@x.test", "password": "long-password-1"}).status_code == 200
    assert c.post("/api/recordings", files={"file": ("a.txt", b"x", "text/plain")}, headers=a).status_code == 415
    rid = c.post("/api/recordings", files=FILE, data={"num_speakers": 2}, headers=a).json()["id"]
    assert c.post(f"/api/recordings/{rid}/process", headers=a).status_code == 202
    d = c.get(f"/api/recordings/{rid}", headers=a).json()
    assert d["status"] == "Done" and d["speakerCount"] == 2 and d["summary"]["summary"] == "x"
    assert c.get(f"/api/recordings/{rid}", headers=b).status_code == 404
    assert c.get(f"/api/recordings/{rid}/audio", headers=b).status_code == 404 and c.get(f"/api/recordings/{rid}/audio").status_code == 401
    assert c.get("/api/recordings", headers=b).json() == [] and len(c.get("/api/recordings", headers=a).json()) == 1
    assert c.patch(f"/api/recordings/{rid}/speakers", json={"Speaker 1": "Ravi"}, headers=a).json() == {"Speaker 1": "Ravi"}
    assert c.patch(f"/api/recordings/{rid}/speakers", json={"Speaker 1": "Ravi K"}, headers=a).json() == {"Speaker 1": "Ravi K"}
    assert c.delete(f"/api/recordings/{rid}", headers=b).status_code == 404
    assert c.delete(f"/api/recordings/{rid}", headers=a).status_code == 204

def test_disk_and_restart(monkeypatch, tmp_path):
    from app.db import Session
    from app.models import Recording

    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    monkeypatch.setenv("AUDIO_DISK_ROOT", str(tmp_path))
    _, headers = acct("disk@x.test")
    rid = c.post("/api/recordings", files=FILE, headers=headers).json()["id"]
    url = f"/api/recordings/{rid}"
    with Session.begin() as session:
        session.get(Recording, rid).status = "Processing"
    monkeypatch.setenv("RECOVER_INTERRUPTED_PROCESSING", "1")
    with TestClient(app) as restarted:
        assert restarted.get(url, headers=headers).json()["status"] == "Failed"
        assert restarted.get(url + "/audio", headers=headers).content == b"x"
        (tmp_path / "audio" / f"{rid}.webm").unlink()
        origin = "http://localhost:5180"
        response = restarted.get(url + "/audio", headers={**headers, "Origin": origin})
        assert response.status_code == 404
        assert response.headers["access-control-allow-origin"] == origin
        assert restarted.post(url + "/process", headers=headers).status_code == 202
        assert "Audio file not found" in restarted.get(url, headers=headers).json()["error"]
        monkeypatch.setenv("AUDIO_DISK_ROOT", str(tmp_path / "absent"))
        assert restarted.get(url + "/audio", headers=headers).status_code == 503


def test_failure_keeps_transcript_and_lockout(monkeypatch):
    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    monkeypatch.setattr(providers, "transcribe", lambda p, n: SEG[:1])
    def boom(s, n): raise providers.ProviderError("Gemini is busy.")
    monkeypatch.setattr(providers, "summarize", boom)
    _, a = acct("z@x.test")
    rid = c.post("/api/recordings", files=FILE, headers=a).json()["id"]; c.post(f"/api/recordings/{rid}/process", headers=a)
    d = c.get(f"/api/recordings/{rid}", headers=a).json()
    assert d["status"] == "Failed" and d["error"] == "Gemini is busy." and len(d["segments"]) == 1
    codes = [c.post("/api/auth/login", json={"email": "q@x.test", "password": "nope-nope-nope"}).status_code for _ in range(6)]
    assert codes[-1] == 429


def test_foundation_audit_storage_and_providers():
    from sqlalchemy import select
    from app.db import Session
    from app.models import AuditLog
    from app.providers import GeminiLLMProvider, SarvamSTTProvider, get_llm_provider, get_stt_provider
    from app.storage import LocalStorage, StorageError, get_storage
    import pytest

    assert isinstance(get_stt_provider(), SarvamSTTProvider)
    assert isinstance(get_llm_provider(), GeminiLLMProvider)
    storage = get_storage()
    assert isinstance(storage, LocalStorage)
    with pytest.raises(StorageError):
        storage.save("../escape.txt", b"bad")

    with Session() as s:
        actions = [a.action for a in s.scalars(select(AuditLog))]
    assert "auth.register" in actions
    assert "recording.upload" in actions


def test_stage2_record_library_detail_and_grounding(monkeypatch):
    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    seg_grounded = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 4, "text": "We agreed on 500 units by 12 Dec."},
        {"id": "s2", "speaker": "Speaker 2", "start": 4, "end": 8, "text": "Okay, let us proceed."},
    ]
    monkeypatch.setattr(providers, "transcribe", lambda p, n, language_hint="auto": seg_grounded)
    monkeypatch.setattr(
        providers,
        "summarize",
        lambda s, n, section=None: (
            {"keyPoints": [{"text": "Regenerated point", "sources": ["s2"]}]}
            if section == "keyPoints"
            else {
                "summary": "Short neutral summary.",
                "keyPoints": [
                    {"text": "Agreed on 500 units by 12 Dec", "sources": ["s1"]},
                    {"text": "Budget is ₹9999", "sources": ["s2"]},
                ],
                "decisions": [],
                "datesAndNumbers": [],
                "openQuestions": [],
                "actionItems": [],
                "speakerSummaries": [],
            }
        ),
    )

    _, admin_h = acct("s2admin@x.test")
    # Reuse first admin if a@x.test already exists; check role via /api/auth/me
    # Actually a@x.test is the first user in this test session, so let's log in as a@x.test for admin!
    admin_tok = c.post("/api/auth/login", json={"email": "a@x.test", "password": "long-password-1"}).json()["token"]
    admin_hdr = {"Authorization": "Bearer " + admin_tok}
    _, member_hdr = acct("s2member@x.test")

    # Org recording notice: off by default, admin-only update
    org = c.get("/api/settings/org", headers=member_hdr).json()
    assert org["recording_notice_enabled"] is False
    assert c.patch("/api/admin/settings/org", json={"recording_notice_enabled": True, "recording_notice_text": "Notice"}, headers=member_hdr).status_code == 403
    assert c.patch("/api/admin/settings/org", json={"recording_notice_enabled": True, "recording_notice_text": "Notice"}, headers=admin_hdr).json()["recording_notice_enabled"] is True

    # Upload with tags and language_hint
    r1 = c.post(
        "/api/recordings",
        files=FILE,
        data={"num_speakers": 2, "title": "Sprint Sync", "tags": "sprint,product", "language_hint": "tanglish", "duration": 8},
        headers=member_hdr,
    )
    assert r1.status_code == 201
    rid = r1.json()["id"]
    c.post(f"/api/recordings/{rid}/process", headers=member_hdr)

    detail = c.get(f"/api/recordings/{rid}", headers=member_hdr).json()
    assert detail["tags"] == ["sprint", "product"]
    assert detail["language_hint"] == "tanglish"
    assert detail["summary"]["keyPoints"][0]["unsupported"] is False
    assert detail["summary"]["keyPoints"][1]["unsupported"] is True
    assert "₹9999" in detail["summary"]["keyPoints"][1]["unsupportedTokens"]

    # Library filter & pagination
    lib = c.get("/api/recordings?tag=sprint&status=Done&page=1&page_size=5", headers=member_hdr).json()
    assert lib["total"] == 1 and lib["items"][0]["id"] == rid

    # Transcript edit
    edited = c.patch(f"/api/recordings/{rid}/segments", json={"segments": [{"id": "s2", "text": "Approved 9999."}]}, headers=member_hdr).json()
    assert edited["segments"][1]["text"] == "Approved 9999."

    # Speaker split & merge
    split_res = c.post(f"/api/recordings/{rid}/speakers/split", json={"segment_ids": ["s2"], "new_speaker": "Speaker 3"}, headers=member_hdr).json()
    assert split_res["segments"][1]["speaker"] == "Speaker 3"
    merge_res = c.post(f"/api/recordings/{rid}/speakers/merge", json={"source": "Speaker 3", "target": "Speaker 1"}, headers=member_hdr).json()
    assert all(s["speaker"] == "Speaker 1" for s in merge_res["segments"])

    # Summary edit & section regenerate
    upd = c.patch(f"/api/recordings/{rid}/summary", json={"summary": "Edited summary."}, headers=member_hdr).json()
    assert upd["summary"]["summary"] == "Edited summary."
    reg = c.post(f"/api/recordings/{rid}/summary/regenerate", json={"section": "keyPoints"}, headers=member_hdr).json()
    assert reg["summary"]["keyPoints"][0]["text"] == "Regenerated point"

    # Bulk delete
    bd = c.post("/api/recordings/bulk-delete", json={"ids": [rid]}, headers=member_hdr).json()
    assert bd["deleted"] == 1
    assert c.get(f"/api/recordings/{rid}", headers=member_hdr).status_code == 404


def test_stage3_action_items_search_exports_and_style(monkeypatch):
    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    segs = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 5, "text": "நன்றி. Send Q4 budget report by Friday."},
        {"id": "s2", "speaker": "Speaker 2", "start": 5, "end": 9, "text": "Will do, priority high."},
    ]
    monkeypatch.setattr(providers, "transcribe", lambda p, n, language_hint="auto": segs)
    monkeypatch.setattr(
        providers,
        "summarize",
        lambda s, n, section=None, style="standard": {
            "summary": f"Summary in {style} style about Q4 budget.",
            "keyPoints": [{"text": "Discuss Q4 budget", "sources": ["s1"]}],
            "decisions": [],
            "datesAndNumbers": [],
            "openQuestions": [],
            "actionItems": [
                {"task": "Send Q4 budget report", "owner": "Ravi", "dueDate": "Friday", "priority": "high", "sources": ["s1"]}
            ],
            "speakerSummaries": [],
        },
    )

    _, hdr = acct("s3user@x.test")
    assert c.patch("/api/auth/preferences", json={"summary_style": "detailed"}, headers=hdr).json()["summary_style"] == "detailed"

    rid = c.post("/api/recordings", files=FILE, data={"title": "Q4 Planning", "num_speakers": 2}, headers=hdr).json()["id"]
    c.post(f"/api/recordings/{rid}/process", headers=hdr)

    # Action items extracted & CRUD
    ais = c.get("/api/action-items?priority=high", headers=hdr).json()
    assert len(ais) == 1 and ais[0]["task"] == "Send Q4 budget report" and ais[0]["status"] == "pending"
    aid = ais[0]["id"]
    assert c.patch(f"/api/action-items/{aid}", json={"status": "in_progress"}, headers=hdr).json()["status"] == "in_progress"

    # Global search across title, transcript, summary, actionItems
    sr = c.get("/api/search?q=budget", headers=hdr).json()
    assert len(sr["transcripts"]) == 1
    assert len(sr["summaries"]) == 1
    assert len(sr["actionItems"]) == 1

    # Exports: TXT, DOCX, PDF (with Tamil text)
    txt = c.get(f"/api/recordings/{rid}/export?format=txt", headers=hdr)
    assert txt.status_code == 200 and "Q4 Planning" in txt.text
    docx = c.get(f"/api/recordings/{rid}/export?format=docx", headers=hdr)
    assert docx.status_code == 200 and len(docx.content) > 100
    pdf = c.get(f"/api/recordings/{rid}/export?format=pdf", headers=hdr)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    # Delete action item
    assert c.delete(f"/api/action-items/{aid}", headers=hdr).status_code == 204


def test_stage4_dashboard_analytics_settings_and_admin():
    admin_tok = c.post("/api/auth/login", json={"email": "a@x.test", "password": "long-password-1"}).json()["token"]
    admin_hdr = {"Authorization": "Bearer " + admin_tok}

    # Dashboard & Analytics
    dash = c.get("/api/dashboard", headers=admin_hdr).json()
    assert "totals" in dash and "activity" in dash and "statusChart" in dash
    ana = c.get("/api/analytics", headers=admin_hdr).json()
    assert "usageOverTime" in ana and "durationDistribution" in ana and "languages" in ana

    # Profile & Password change
    prof = c.patch(
        "/api/auth/profile",
        json={"name": "Admin User", "default_language": "tanglish", "default_speakers": 3},
        headers=admin_hdr,
    ).json()
    assert prof["name"] == "Admin User" and prof["default_language"] == "tanglish"

    # Admin: create, disable, audit logs, usage, providers (no keys exposed)
    cu = c.post(
        "/api/admin/users",
        json={"email": "managed@x.test", "name": "Managed", "password": "long-password-2", "role": "member"},
        headers=admin_hdr,
    )
    assert cu.status_code == 201
    uid = cu.json()["id"]

    assert c.patch(f"/api/admin/users/{uid}", json={"is_active": False}, headers=admin_hdr).json()["is_active"] is False
    assert c.post("/api/auth/login", json={"email": "managed@x.test", "password": "long-password-2"}).status_code == 403

    prov = c.get("/api/admin/providers", headers=admin_hdr).json()
    assert "configured" in prov["stt"] and "configured" in prov["llm"]
    assert "key" not in str(prov).lower()
    assert len(c.get("/api/admin/audit-logs", headers=admin_hdr).json()) >= 1
    assert len(c.get("/api/admin/usage", headers=admin_hdr).json()) >= 1


def test_stage5_security_refresh_logout_headers_and_retention(monkeypatch):
    import time
    from app.db import Session
    from app.models import Recording

    monkeypatch.setenv("ALLOW_SIGNUP", "true")

    # Login, refresh, and logout revocation
    tok = c.post("/api/auth/login", json={"email": "a@x.test", "password": "long-password-1"}).json()["token"]
    hdr = {"Authorization": "Bearer " + tok}
    res = c.get("/api/auth/me", headers=hdr)
    assert res.status_code == 200
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("Cache-Control") == "no-store"

    ref = c.post("/api/auth/refresh", headers=hdr)
    assert ref.status_code == 200 and ref.json()["token"]

    assert c.post("/api/auth/logout", headers=hdr).status_code == 200
    assert c.get("/api/auth/me", headers=hdr).status_code == 401

    # Fresh admin token & member token
    admin_tok = c.post("/api/auth/login", json={"email": "a@x.test", "password": "long-password-1"}).json()["token"]
    admin_hdr = {"Authorization": "Bearer " + admin_tok}
    _, member_hdr = acct("s5member@x.test")

    # Admin permission checks
    for path in ("/api/admin/users", "/api/admin/audit-logs", "/api/admin/providers"):
        assert c.get(path, headers=member_hdr).status_code == 403
    assert c.post("/api/admin/retention/run", headers=member_hdr).status_code == 403

    # Upload validation: empty file -> 422
    assert c.post("/api/recordings", files={"file": ("empty.webm", b"", "audio/webm")}, headers=member_hdr).status_code == 422

    # Retention auto-delete
    rid = c.post("/api/recordings", files=FILE, data={"title": "Old Meeting"}, headers=member_hdr).json()["id"]
    with Session() as s:
        rec = s.get(Recording, rid)
        rec.created = time.time() - (5 * 86400)
        s.commit()

    c.patch(
        "/api/admin/settings/org",
        json={"recording_notice_enabled": False, "recording_notice_text": "Notice", "retention_days": 2},
        headers=admin_hdr,
    )
    ret = c.post("/api/admin/retention/run", headers=admin_hdr).json()
    assert ret["deleted"] >= 1
    assert c.get(f"/api/recordings/{rid}", headers=member_hdr).status_code == 404


def test_hybrid_speaker_id_2_and_4_speakers(monkeypatch):
    from app import speaker_id

    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    _, hdr = acct("hybrid@x.test")

    # Deterministic 192-d unit vectors for 4 distinct speakers
    def vec(idx):
        v = [0.0] * 192
        v[idx] = 1.0
        return v

    embs_2 = {"Speaker 1": vec(0), "Speaker 2": vec(1)}
    embs_4 = {"Speaker 1": vec(0), "Speaker 2": vec(1), "Speaker 3": vec(2), "Speaker 4": vec(3)}

    segs_2 = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 3, "text": "Hello team."},
        {"id": "s2", "speaker": "Speaker 2", "start": 3, "end": 6, "text": "Hi there."},
    ]
    segs_4 = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "One."},
        {"id": "s2", "speaker": "Speaker 2", "start": 2, "end": 4, "text": "Two."},
        {"id": "s3", "speaker": "Speaker 3", "start": 4, "end": 6, "text": "Three."},
        {"id": "s4", "speaker": "Speaker 4", "start": 6, "end": 8, "text": "Four."},
    ]

    monkeypatch.setattr(
        providers,
        "summarize",
        lambda s, n, section=None, style="standard": {
            "summary": "Summary with " + ", ".join(n.values()),
            "keyPoints": [],
            "decisions": [],
            "datesAndNumbers": [],
            "openQuestions": [],
            "actionItems": [],
            "speakerSummaries": [],
        },
    )

    # 1) 2-person recording: no profiles yet -> Unknown Speaker
    monkeypatch.setattr(providers, "transcribe", lambda p, n, language_hint="auto": segs_2)
    monkeypatch.setattr(speaker_id, "extract_speaker_embeddings", lambda p, s: embs_2)

    r1 = c.post("/api/recordings", files=FILE, data={"num_speakers": 2, "title": "2P Meeting 1"}, headers=hdr).json()["id"]
    c.post(f"/api/recordings/{r1}/process", headers=hdr)
    d1 = c.get(f"/api/recordings/{r1}", headers=hdr).json()
    assert d1["speakers"]["Speaker 1"] == "Unknown Speaker 1"
    assert d1["speakers"]["Speaker 2"] == "Unknown Speaker 2"

    # Confirm with consent & save profiles
    conf = c.post(
        f"/api/recordings/{r1}/speakers/confirm",
        json={"speakers": {"Speaker 1": "Ravi", "Speaker 2": "Priya"}, "consent": True, "save_profiles": True, "regenerate_summary": True},
        headers=hdr,
    )
    assert conf.status_code == 200
    assert "Ravi" in conf.json()["summary"]["summary"]

    profs = c.get("/api/voice-profiles", headers=hdr).json()
    assert len(profs) == 2
    assert "embedding" not in profs[0]

    # 2) 4-person recording: Speaker 1 & 2 auto-match Ravi & Priya; Speaker 3 & 4 -> Unknown Speaker
    monkeypatch.setattr(providers, "transcribe", lambda p, n, language_hint="auto": segs_4)
    monkeypatch.setattr(speaker_id, "extract_speaker_embeddings", lambda p, s: embs_4)

    r2 = c.post("/api/recordings", files=FILE, data={"num_speakers": 4, "title": "4P Meeting"}, headers=hdr).json()["id"]
    c.post(f"/api/recordings/{r2}/process", headers=hdr)
    d2 = c.get(f"/api/recordings/{r2}", headers=hdr).json()
    assert d2["speakers"]["Speaker 1"] == "Ravi"
    assert d2["speakers"]["Speaker 2"] == "Priya"
    assert d2["speakers"]["Speaker 3"] == "Unknown Speaker 1"
    assert d2["speakers"]["Speaker 4"] == "Unknown Speaker 2"

    # Delete a voice profile
    pid = profs[0]["id"]
    assert c.delete(f"/api/voice-profiles/{pid}", headers=hdr).status_code == 204
    assert len(c.get("/api/voice-profiles", headers=hdr).json()) == 1


def test_auto_speaker_detection_without_num_speakers(monkeypatch):
    from app import speaker_id

    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    _, hdr = acct("autosp@x.test")

    seen = {}
    segs_3 = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "Hi."},
        {"id": "s2", "speaker": "Speaker 2", "start": 2, "end": 4, "text": "Hello."},
        {"id": "s3", "speaker": "Speaker 3", "start": 4, "end": 6, "text": "Hey."},
    ]

    def fake_transcribe(p, n, language_hint="auto"):
        seen["num_speakers"] = n
        return segs_3

    monkeypatch.setattr(providers, "transcribe", fake_transcribe)
    monkeypatch.setattr(speaker_id, "extract_speaker_embeddings", lambda p, s: {})
    monkeypatch.setattr(
        providers,
        "summarize",
        lambda s, n, section=None, style="standard": {"summary": "Auto", "keyPoints": [], "speakerSummaries": []},
    )

    r = c.post("/api/recordings", files=FILE, data={"title": "Auto Detect"}, headers=hdr)
    assert r.status_code == 201
    rid = r.json()["id"]
    c.post(f"/api/recordings/{rid}/process", headers=hdr)

    assert seen["num_speakers"] is None
    detail = c.get(f"/api/recordings/{rid}", headers=hdr).json()
    assert detail["speakerCount"] == 3

    # Rename recording title
    renamed = c.patch(f"/api/recordings/{rid}", json={"title": "Renamed Meeting"}, headers=hdr)
    assert renamed.status_code == 200 and renamed.json()["title"] == "Renamed Meeting"

    # Confirm a speaker, then reprocess: failed reprocess preserves old segments
    c.post(
        f"/api/recordings/{rid}/speakers/confirm",
        json={"speakers": {"Speaker 1": "ConfirmedName"}, "consent": False, "save_profiles": False, "regenerate_summary": False},
        headers=hdr,
    )
    def fail_transcribe(p, n, language_hint="auto"):
        raise providers.ProviderError("Temporary STT error")
    monkeypatch.setattr(providers, "transcribe", fail_transcribe)
    assert c.post(f"/api/recordings/{rid}/reprocess", headers=hdr).status_code == 202
    after_fail = c.get(f"/api/recordings/{rid}", headers=hdr).json()
    assert after_fail["status"] == "Failed" and len(after_fail["segments"]) == 3


def test_phase1_audio_quality_and_mixed_cluster_detection():
    import numpy as np
    from app import speaker_id

    # Silence and ultra-short clips rejected
    silence = np.zeros(16000, dtype=np.float32)
    short = np.ones(int(0.3 * 16000), dtype=np.float32) * 0.1
    good = np.ones(16000, dtype=np.float32) * 0.1
    assert speaker_id.is_usable_audio(silence) is False
    assert speaker_id.is_usable_audio(short) is False
    assert speaker_id.is_usable_audio(good) is True

    # Mixed cluster detection
    v1 = [1.0] + [0.0] * 191
    v2 = [0.0, 1.0] + [0.0] * 190
    segs = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "A"},
        {"id": "s2", "speaker": "Speaker 1", "start": 2, "end": 4, "text": "B"},
        {"id": "s3", "speaker": "Speaker 2", "start": 4, "end": 6, "text": "C"},
        {"id": "s4", "speaker": "Speaker 2", "start": 6, "end": 8, "text": "D"},
    ]
    flagged = speaker_id.detect_mixed_clusters({"s1": v1, "s2": v2, "s3": v1, "s4": v1}, segs)
    assert "Speaker 1" in flagged and flagged["Speaker 1"] == 0.0
    assert "Speaker 2" not in flagged


def test_phase2_multi_sample_voice_profiles():
    from types import SimpleNamespace
    from app import speaker_id

    v_a = [1.0] + [0.0] * 191
    v_b = [0.0, 1.0] + [0.0] * 190
    # Profile has an older sample v_a and a newer sample v_b; query matches v_b
    prof = SimpleNamespace(
        id="p1",
        name="Aslam",
        consent_given=True,
        embedding=v_a,
        samples=[SimpleNamespace(embedding=v_a), SimpleNamespace(embedding=v_b)],
    )
    res = speaker_id.match_speakers({"Speaker 1": v_b}, [prof])
    assert res["Speaker 1"]["name"] == "Aslam"
    assert res["Speaker 1"]["confidence"] >= 0.99


def test_phase3_diarization_cross_check():
    from app import speaker_id

    v1 = [1.0] + [0.0] * 191
    v2 = [0.0, 1.0] + [0.0] * 190
    segs = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "A"},
        {"id": "s2", "speaker": "Speaker 1", "start": 2, "end": 4, "text": "B"},
        {"id": "s3", "speaker": "Speaker 2", "start": 4, "end": 6, "text": "C"},
    ]
    chk = speaker_id.compare_diarization(segs, {"s1": v1, "s2": v2, "s3": v2})
    assert chk["sarvam_speaker_count"] == 2
    assert chk["estimated_speaker_count"] == 2
    assert "Speaker 1" in chk["mixed_speakers"]
    assert chk["has_disagreement"] is True


def test_grounding_time_normalization_and_fabricated_claims():
    from app import grounding

    segs = [
        {"id": "s1", "text": "Meeting starts at 11 PM and ends at 11:30."},
        {"id": "s2", "text": "Midnight deployment at 00:00 and follow up at 1."},
    ]
    data = {
        "summary": "Time test.",
        "keyPoints": [
            {"text": "Starts at 11:00 PM and ends at 11:30 PM", "sources": ["s1"]},
            {"text": "Deploy at 12:00 AM and follow up at 1:00 AM", "sources": ["s2"]},
            {"text": "Budget is ₹5000 at 4:00 PM", "sources": ["s1"]},
        ],
        "speakerSummaries": [],
    }
    res = grounding.verify_summary(data, segs)
    assert res["keyPoints"][0]["unsupported"] is False
    assert res["keyPoints"][1]["unsupported"] is False
    assert res["keyPoints"][2]["unsupported"] is True
    assert "₹5000" in res["keyPoints"][2]["unsupportedTokens"]
    assert "4:00 PM" in res["keyPoints"][2]["unsupportedTokens"]


def test_segment_level_profile_hints_in_diarization_check():
    from types import SimpleNamespace
    from app import speaker_id

    v1 = [1.0] + [0.0] * 191
    v2 = [0.0, 1.0] + [0.0] * 190
    prof = SimpleNamespace(id="p1", name="Aslam", consent_given=True, embedding=v2, samples=[])
    segs = [
        {"id": "s1", "speaker": "Speaker 1", "start": 0, "end": 2, "text": "A"},
        {"id": "s2", "speaker": "Speaker 1", "start": 2, "end": 4, "text": "B"},
    ]
    chk = speaker_id.compare_diarization(segs, {"s1": v1, "s2": v2}, profiles=[prof])
    assert any(h["segment_id"] == "s2" and h["suggested_name"] == "Aslam" for h in chk["segment_hints"])


def test_conflicting_voice_profile_samples():
    from types import SimpleNamespace
    from app import speaker_id

    v_a = [1.0] + [0.0] * 191
    v_b = [0.99, 0.14] + [0.0] * 190
    p1 = SimpleNamespace(id="p1", name="Aslam", consent_given=True, embedding=v_a, samples=[SimpleNamespace(embedding=v_a)])
    p2 = SimpleNamespace(id="p2", name="Other", consent_given=True, embedding=v_b, samples=[SimpleNamespace(embedding=v_b)])

    # Ambiguous match within 0.05 margin -> must fall back to Unknown Speaker 1
    res = speaker_id.match_speakers({"Speaker 1": v_a}, [p1, p2])
    assert res["Speaker 1"]["name"] == "Unknown Speaker 1"
    assert res["Speaker 1"]["profile_id"] is None
