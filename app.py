"""Photo Story: pick photos from a Google Photos album, get AI captions and a story."""

from __future__ import annotations

import os
import secrets
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, session, url_for
from google_auth_oauthlib.flow import Flow

from google_photos import SCOPES, GooglePhotosError, PhotosClient
from storyteller import MAX_PHOTOS, TONES, PhotoInput, StoryError, generate_story

load_dotenv()
# Local development over http://localhost only. Remove both lines when deploying behind HTTPS.
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

CLIENT_SECRETS_FILE = os.environ.get("GOOGLE_CLIENT_SECRETS", "client_secret.json")
AI_IMAGE_SIZE = 1024  # px on the long edge sent to Claude
THUMB_SIZE = 256

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)

# In-memory per-user state. Fine for a single-process local app; use a real store to deploy.
USERS: dict[str, dict] = {}


def current_user() -> dict | None:
    uid = session.get("uid")
    return USERS.get(uid) if uid else None


def require_user() -> dict:
    user = current_user()
    if not user:
        abort(401)
    return user


def photos_client(user: dict) -> PhotosClient:
    return PhotosClient(user["credentials"])


def make_flow(**kwargs) -> Flow:
    return Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=SCOPES,
        redirect_uri=url_for("oauth2callback", _external=True),
        **kwargs,
    )


@app.errorhandler(GooglePhotosError)
@app.errorhandler(StoryError)
def handle_known_error(e):
    return jsonify(error=str(e)), 400


@app.errorhandler(401)
def handle_unauthorized(_e):
    return jsonify(error="Not signed in."), 401


# ---- Pages & auth ----------------------------------------------------------


@app.get("/")
def index():
    return render_template("index.html", signed_in=current_user() is not None, tones=TONES, max_photos=MAX_PHOTOS)


@app.get("/login")
def login():
    flow = make_flow()
    auth_url, state = flow.authorization_url(access_type="offline", prompt="consent")
    session["oauth_state"] = state
    session["code_verifier"] = flow.code_verifier
    return redirect(auth_url)


@app.get("/oauth2callback")
def oauth2callback():
    flow = make_flow(state=session.pop("oauth_state", None), code_verifier=session.pop("code_verifier", None))
    flow.fetch_token(authorization_response=request.url)
    uid = secrets.token_hex(16)
    USERS[uid] = {"credentials": flow.credentials, "photos": [], "thumbs": {}, "result": None}
    session["uid"] = uid
    return redirect(url_for("index"))


@app.get("/logout")
def logout():
    USERS.pop(session.pop("uid", ""), None)
    return redirect(url_for("index"))


# ---- Picker ----------------------------------------------------------------


@app.post("/api/picker/start")
def picker_start():
    user = require_user()
    picker = photos_client(user).create_picker_session()
    return jsonify(
        sessionId=picker["id"],
        # "/autoclose" makes Google close the picker tab when the user is done.
        pickerUri=picker["pickerUri"].rstrip("/") + "/autoclose",
        pollInterval=picker.get("pollingConfig", {}).get("pollInterval", "3s"),
    )


@app.get("/api/picker/<session_id>")
def picker_status(session_id: str):
    user = require_user()
    picker = photos_client(user).get_picker_session(session_id)
    return jsonify(ready=bool(picker.get("mediaItemsSet")))


@app.post("/api/picker/<session_id>/items")
def picker_items(session_id: str):
    user = require_user()
    client = photos_client(user)
    photos = client.list_picked_photos(session_id)
    client.delete_picker_session(session_id)
    user.update(photos=photos, thumbs={}, result=None)
    return jsonify(
        photos=[
            {"number": i + 1, "filename": p.filename, "takenAt": p.create_time, "thumb": url_for("thumb", index=i)}
            for i, p in enumerate(photos)
        ],
        tooMany=len(photos) > MAX_PHOTOS,
    )


@app.get("/thumb/<int:index>")
def thumb(index: int):
    user = require_user()
    if index >= len(user["photos"]):
        abort(404)
    if index not in user["thumbs"]:
        user["thumbs"][index] = photos_client(user).download(user["photos"][index].base_url, THUMB_SIZE)
    data, mime = user["thumbs"][index]
    return Response(data, mimetype=mime, headers={"Cache-Control": "private, max-age=3000"})


# ---- AI --------------------------------------------------------------------


@app.post("/api/generate")
def generate():
    user = require_user()
    body = request.get_json(force=True)
    photos = user["photos"]
    if len(photos) > MAX_PHOTOS:
        raise StoryError(f"You picked {len(photos)} photos; the limit is {MAX_PHOTOS}. Pick again.")

    client = photos_client(user)
    with ThreadPoolExecutor(max_workers=6) as pool:
        downloads = list(pool.map(lambda p: client.download(p.base_url, AI_IMAGE_SIZE), photos))

    inputs = [
        PhotoInput(number=i + 1, filename=p.filename, taken_at=p.create_time[:10], data=data, mime_type=mime)
        for i, (p, (data, mime)) in enumerate(zip(photos, downloads))
    ]
    result = generate_story(
        inputs,
        tone=body.get("tone", "heartfelt"),
        language=(body.get("language") or "English")[:40],
        context=(body.get("context") or "")[:2000],
    )
    user["result"] = result
    return jsonify(result)


# ---- Save back to Google Photos -------------------------------------------


@app.post("/api/save-album")
def save_album():
    """Creates a new album: the story at the top, each photo with its caption as description.

    The Library API cannot edit albums or photos this app didn't create, so we upload
    copies into a new album. Google Photos usually recognizes identical files and
    doesn't store them twice.
    """
    user = require_user()
    body = request.get_json(force=True)  # the (possibly edited) title, story and captions
    photos = user["photos"]
    captions = body.get("captions", [])
    if not photos or len(captions) != len(photos):
        raise StoryError("Generate a story first.")

    client = photos_client(user)
    album = client.create_album(body.get("title") or "Photo story")

    def upload(photo):
        data, mime = client.download(photo.base_url)  # original quality
        return client.upload(data, mime)

    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens = list(pool.map(upload, photos))

    client.batch_create(
        album["id"],
        [(token, p.filename, caption) for token, p, caption in zip(tokens, photos, captions)],
    )
    # Each insert goes to the top, so add paragraphs in reverse to keep them in order.
    for paragraph in reversed([p for p in body.get("story", []) if p.strip()]):
        client.add_text_to_album_start(album["id"], paragraph)

    return jsonify(albumUrl=album.get("productUrl"))


if __name__ == "__main__":
    # Use "localhost" (not 127.0.0.1) so it matches the OAuth redirect URI.
    app.run(host="localhost", port=int(os.environ.get("PORT", 5000)), debug=True)
