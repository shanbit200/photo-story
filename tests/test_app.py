"""Offline test: fakes Google Photos and Claude, drives the whole flow through Flask."""
import json
import types

import app as app_module
import storyteller
from google_photos import PickedPhoto


class FakePhotos:
    calls = []

    def __init__(self, creds): pass
    def create_picker_session(self):
        return {"id": "s1", "pickerUri": "https://photos.google.com/picker/abc", "pollingConfig": {"pollInterval": "2s"}}
    def get_picker_session(self, sid): return {"mediaItemsSet": True}
    def delete_picker_session(self, sid): FakePhotos.calls.append(("delete", sid))
    def list_picked_photos(self, sid):
        return [PickedPhoto(f"id{i}", f"https://lh3/x{i}", f"IMG_{i}.jpg", "image/jpeg", f"2026-03-0{i+1}T10:00:00Z") for i in range(3)]
    def download(self, url, size=None): return (b"\xff\xd8jpeg" + url.encode(), "image/jpeg")
    def create_album(self, title):
        FakePhotos.calls.append(("album", title)); return {"id": "alb1", "productUrl": "https://photos.google.com/album/alb1"}
    def upload(self, data, mime): return "tok-" + data[-1:].decode()
    def batch_create(self, album_id, items): FakePhotos.calls.append(("batch", items))
    def add_text_to_album_start(self, album_id, text): FakePhotos.calls.append(("text", text))


class FakeClaude:
    def __init__(self):
        self.kwargs = None
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=self.create))
    def create(self, **kwargs):
        self.kwargs = kwargs
        out = {"title": "Kyoto", "summary": "s", "story": ["P1", "P2"],
               # out of order + missing photo 2, to test alignment
               "captions": [{"photo_number": 3, "caption": "c3", "hashtags": ["a"]},
                            {"photo_number": 1, "caption": "c1", "hashtags": []}]}
        return types.SimpleNamespace(stop_reason="end_turn",
                                     content=[types.SimpleNamespace(type="text", text=json.dumps(out))])


def test_full_flow(monkeypatch):
    fake_claude = FakeClaude()
    monkeypatch.setattr(app_module, "PhotosClient", FakePhotos)
    real = storyteller.generate_story
    monkeypatch.setattr(app_module, "generate_story", lambda *a, **k: real(*a, client=fake_claude, **k))

    c = app_module.app.test_client()
    assert c.post("/api/picker/start").status_code == 401
    assert b"Sign in with Google" in c.get("/").data

    app_module.USERS["u"] = {"credentials": None, "photos": [], "thumbs": {}, "result": None}
    with c.session_transaction() as s:
        s["uid"] = "u"
    assert b"Open Google Photos picker" in c.get("/").data

    start = c.post("/api/picker/start").get_json()
    assert start["pickerUri"].endswith("/abc/autoclose")
    assert c.get("/api/picker/s1").get_json() == {"ready": True}
    items = c.post("/api/picker/s1/items").get_json()
    assert [p["number"] for p in items["photos"]] == [1, 2, 3] and not items["tooMany"]
    assert c.get("/thumb/0").data.startswith(b"\xff\xd8")
    assert c.get("/thumb/9").status_code == 404

    res = c.post("/api/generate", json={"tone": "funny", "language": "Hindi", "context": "trip"}).get_json()
    assert [x["caption"] for x in res["captions"]] == ["c1", "", "c3"]
    kw = fake_claude.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    blocks = kw["messages"][0]["content"]
    assert sum(b["type"] == "image" for b in blocks) == 3
    assert "Hindi" in blocks[-1]["text"] and "trip" in blocks[-1]["text"]

    saved = c.post("/api/save-album", json={"title": "T", "story": ["A", "B"], "captions": ["x", "y", "z"]}).get_json()
    assert saved["albumUrl"].endswith("alb1")
    batch = next(v for k, v in FakePhotos.calls if k == "batch")
    assert [(d) for _, _, d in batch] == ["x", "y", "z"]
    assert [v for k, v in FakePhotos.calls if k == "text"] == ["B", "A"]  # reversed -> A ends on top


def test_refusal_and_limits():
    import pytest
    p = storyteller.PhotoInput(1, "a.jpg", "", b"x", "image/jpeg")
    claude = FakeClaude()
    claude.beta.messages.create = lambda **k: types.SimpleNamespace(stop_reason="refusal", content=[])
    with pytest.raises(storyteller.StoryError, match="declined"):
        storyteller.generate_story([p], client=claude)
    with pytest.raises(storyteller.StoryError, match="at most"):
        storyteller.generate_story([p] * 21, client=claude)
    with pytest.raises(storyteller.StoryError, match="unsupported"):
        storyteller.generate_story([storyteller.PhotoInput(1, "a.heic", "", b"x", "image/heic")], client=claude)
