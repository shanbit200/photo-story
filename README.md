# Photo Story

Pick photos from a Google Photos album, and Claude writes a caption for each photo and a short story. You can edit the text, copy it, or save everything back to Google Photos as a new album with the story at the top and the captions as photo descriptions.

## How it works

```
Sign in with Google
   -> Google Photos Picker (you open your album and select photos)
   -> app downloads resized copies (1024px)
   -> Claude (claude-opus-5-5, vision + structured JSON output)
   -> title, story paragraphs, a caption and hashtags per photo
   -> optional: Library API creates a new album with the captions and story
```

Since March 2025, Google no longer lets apps read your whole library. So the app uses:
- the **Picker API** to read only the photos you select, and
- the **Library API** (`appendonly` scope) to create the new album.

The app can't edit your existing album. "Save" uploads copies into a new album, and Google Photos usually recognizes identical files.

## Setup

### 1. Google Cloud (one time, about 10 minutes)

1. Go to https://console.cloud.google.com and create a project.
2. Under **APIs & Services -> Library**, enable **Google Photos Picker API** and **Photos Library API**.
3. Under **APIs & Services -> OAuth consent screen**:
   - choose **External** and fill in the app name and your email;
   - add the scopes `.../auth/photospicker.mediaitems.readonly` and `.../auth/photoslibrary.appendonly`;
   - under **Test users**, add your own Google account.
4. Under **APIs & Services -> Credentials -> Create credentials -> OAuth client ID**:
   - Application type: **Web application**
   - Authorized redirect URI: `http://localhost:5000/oauth2callback`
   - Download the JSON file and save it in this folder as `client_secret.json`.

### 2. Anthropic API key

Create a key at https://platform.claude.com.

### 3. Run it

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then put your ANTHROPIC_API_KEY in .env
python app.py
```

Open **http://localhost:5000**. Use `localhost`, not `127.0.0.1`, so it matches the redirect URI.

## Using it

1. **Sign in with Google.**
2. Click **Open Google Photos picker**. In the new tab, go to **Albums**, open your album, select photos (up to 20) and click **Done**. The tab closes by itself.
3. Choose a tone (heartfelt, funny, travel blog, Instagram, kids' story) and a language. You can also add context such as names and places, so the AI doesn't have to guess.
4. Click **Generate**, edit anything you like, then **Copy everything** or **Save as a new Google Photos album**.

## Files

| File | What it does |
|---|---|
| `app.py` | Flask routes for OAuth, the picker flow, generating and saving |
| `google_photos.py` | Picker API and Library API calls |
| `storyteller.py` | Builds the Claude request (images, prompt, JSON schema) |
| `templates/index.html` | The single-page UI |
| `tests/test_app.py` | Offline test of the whole flow with Google and Claude faked (`pytest`) |

## Limits and notes

- **20 photos per story** (`MAX_PHOTOS` in `storyteller.py`). Videos are skipped.
- Photo links from the picker expire after **60 minutes**. If saving fails, pick the photos again.
- On `claude-opus-5-5`, a 20-photo story costs roughly $0.10-0.20 (each image is about 1,000-1,500 input tokens, plus a few thousand output tokens).
- If Claude declines a request, the API automatically retries on a fallback model (the `fallbacks="default"` setting).
- User state is kept in memory, which is fine for running locally. To deploy, use a real session store, serve over HTTPS, remove the `OAUTHLIB_INSECURE_TRANSPORT` line in `app.py`, and get the OAuth app verified by Google.

## Ideas to extend

- Export the story as a PDF photo book.
- Read the story aloud with text-to-speech and make a slideshow video.
- Support more than 20 photos by captioning in batches, then writing the story from the captions.
- Use EXIF GPS data to add a map of where each photo was taken.
