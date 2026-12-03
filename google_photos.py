"""Thin wrapper around the Google Photos Picker API and Library API.

Since March 2025 apps can no longer read a user's whole library. Instead:
  * Picker API  - the user selects photos (e.g. everything in one album) in
                  Google's own picker UI, and we get read access to just those.
  * Library API - we can create albums and upload into them ("appendonly").
"""

from __future__ import annotations

from dataclasses import dataclass

from google.auth.transport.requests import AuthorizedSession

PICKER_API = "https://photospicker.googleapis.com/v1"
LIBRARY_API = "https://photoslibrary.googleapis.com/v1"

SCOPES = [
    "https://www.googleapis.com/auth/photospicker.mediaitems.readonly",
    "https://www.googleapis.com/auth/photoslibrary.appendonly",
]

# Library API limits
MAX_BATCH_CREATE = 50
MAX_DESCRIPTION_CHARS = 1000


@dataclass
class PickedPhoto:
    id: str
    base_url: str  # valid for ~60 minutes, must be fetched with the OAuth token
    filename: str
    mime_type: str
    create_time: str  # RFC 3339, when the photo was taken
    camera: str | None = None


class PhotosClient:
    def __init__(self, credentials):
        # AuthorizedSession attaches the bearer token and refreshes it when needed.
        self.http = AuthorizedSession(credentials)

    def _json(self, method: str, url: str, **kwargs) -> dict:
        resp = self.http.request(method, url, timeout=60, **kwargs)
        if not resp.ok:
            raise GooglePhotosError(f"{method} {url} -> {resp.status_code}: {resp.text[:500]}")
        return resp.json() if resp.content else {}

    # ---- Picker API -------------------------------------------------------

    def create_picker_session(self) -> dict:
        """Returns {id, pickerUri, pollingConfig, mediaItemsSet, ...}."""
        return self._json("POST", f"{PICKER_API}/sessions", json={})

    def get_picker_session(self, session_id: str) -> dict:
        return self._json("GET", f"{PICKER_API}/sessions/{session_id}")

    def delete_picker_session(self, session_id: str) -> None:
        self.http.delete(f"{PICKER_API}/sessions/{session_id}", timeout=30)

    def list_picked_photos(self, session_id: str) -> list[PickedPhoto]:
        photos: list[PickedPhoto] = []
        page_token = None
        while True:
            params = {"sessionId": session_id, "pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            data = self._json("GET", f"{PICKER_API}/mediaItems", params=params)
            for item in data.get("mediaItems", []):
                if item.get("type") != "PHOTO":
                    continue  # videos are skipped
                media = item["mediaFile"]
                meta = media.get("mediaFileMetadata", {})
                photo_meta = meta.get("photoMetadata", {})
                camera = " ".join(
                    p for p in (meta.get("cameraMake"), meta.get("cameraModel")) if p
                ) or None
                photos.append(
                    PickedPhoto(
                        id=item["id"],
                        base_url=media["baseUrl"],
                        filename=media.get("filename", "photo.jpg"),
                        mime_type=media.get("mimeType", "image/jpeg"),
                        create_time=item.get("createTime", ""),
                        camera=camera or photo_meta.get("cameraModel"),
                    )
                )
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        photos.sort(key=lambda p: p.create_time)  # chronological order reads best as a story
        return photos

    def download(self, base_url: str, max_size: int | None = None) -> tuple[bytes, str]:
        """Download a picked photo. max_size resizes it (JPEG); None = original bytes."""
        suffix = f"=w{max_size}-h{max_size}" if max_size else "=d"
        resp = self.http.get(base_url + suffix, timeout=120)
        if not resp.ok:
            raise GooglePhotosError(f"Download failed ({resp.status_code}). Links expire after 60 min; pick again.")
        mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
        return resp.content, mime

    # ---- Library API (albums this app creates) ----------------------------

    def create_album(self, title: str) -> dict:
        return self._json("POST", f"{LIBRARY_API}/albums", json={"album": {"title": title[:500]}})

    def upload(self, data: bytes, mime_type: str) -> str:
        """Upload raw bytes, returns an upload token for batch_create."""
        resp = self.http.post(
            f"{LIBRARY_API}/uploads",
            data=data,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Goog-Upload-Content-Type": mime_type,
                "X-Goog-Upload-Protocol": "raw",
            },
            timeout=300,
        )
        if not resp.ok:
            raise GooglePhotosError(f"Upload failed ({resp.status_code}): {resp.text[:300]}")
        return resp.text

    def batch_create(self, album_id: str, items: list[tuple[str, str, str]]) -> None:
        """items: (upload_token, filename, description). Keeps the given order."""
        for start in range(0, len(items), MAX_BATCH_CREATE):
            chunk = items[start : start + MAX_BATCH_CREATE]
            self._json(
                "POST",
                f"{LIBRARY_API}/mediaItems:batchCreate",
                json={
                    "albumId": album_id,
                    "newMediaItems": [
                        {
                            "description": description[:MAX_DESCRIPTION_CHARS],
                            "simpleMediaItem": {"uploadToken": token, "fileName": filename},
                        }
                        for token, filename, description in chunk
                    ],
                },
            )

    def add_text_to_album_start(self, album_id: str, text: str) -> None:
        """Add a text block ("enrichment") at the top of an app-created album."""
        self._json(
            "POST",
            f"{LIBRARY_API}/albums/{album_id}:addEnrichment",
            json={
                "newEnrichmentItem": {"textEnrichment": {"text": text}},
                "albumPosition": {"position": "FIRST_IN_ALBUM"},
            },
        )


class GooglePhotosError(RuntimeError):
    pass
