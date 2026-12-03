"""Sends the picked photos to Claude and gets back captions plus a story."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

import anthropic

MODEL = "claude-opus-5-5"
MAX_PHOTOS = 20  # keeps the request well under the API's size limits
SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

TONES = {
    "heartfelt": "warm, nostalgic and heartfelt",
    "funny": "playful and funny, with light humor",
    "travel": "like a vivid travel-blog post",
    "instagram": "short, punchy social-media style",
    "kids": "a simple bedtime story a young child would enjoy",
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Album title, under 60 characters"},
        "summary": {"type": "string", "description": "One-sentence summary"},
        "story": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Story paragraphs, in order",
        },
        "captions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "photo_number": {"type": "integer"},
                    "caption": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["photo_number", "caption", "hashtags"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "summary", "story", "captions"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You write captions and short stories for personal photo albums.

You receive numbered photos in the order they were taken, with their date and
filename, plus optional context from the album owner.

- Write one caption per photo: 1-2 sentences about what is actually visible.
- Write a story of 3-6 paragraphs (each under 600 characters) that follows the
  photos in order and connects them into one narrative.
- Use names, places and events only if the owner's context gives them or they
  are clearly visible (signs, landmarks). Otherwise describe people neutrally
  ("a friend", "the kids") and don't invent facts.
- Give 2-4 relevant hashtags per photo, without the # sign.
"""


@dataclass
class PhotoInput:
    number: int
    filename: str
    taken_at: str
    data: bytes
    mime_type: str


class StoryError(RuntimeError):
    pass


def generate_story(
    photos: list[PhotoInput],
    tone: str = "heartfelt",
    language: str = "English",
    context: str = "",
    client: anthropic.Anthropic | None = None,
) -> dict:
    if not photos:
        raise StoryError("Pick at least one photo.")
    if len(photos) > MAX_PHOTOS:
        raise StoryError(f"Pick at most {MAX_PHOTOS} photos per story.")

    client = client or anthropic.Anthropic()

    content: list[dict] = []
    for photo in photos:
        if photo.mime_type not in SUPPORTED_IMAGE_TYPES:
            raise StoryError(f"{photo.filename}: unsupported image type {photo.mime_type}")
        content.append(
            {
                "type": "text",
                "text": f"Photo {photo.number} - taken {photo.taken_at or 'unknown date'}, file {photo.filename}",
            }
        )
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": photo.mime_type,
                    "data": base64.standard_b64encode(photo.data).decode("ascii"),
                },
            }
        )

    instructions = (
        f"Write the captions and story in {language}. "
        f"Tone: {TONES.get(tone, TONES['heartfelt'])}."
    )
    if context.strip():
        instructions += f"\n\nContext from the album owner:\n{context.strip()}"
    content.append({"type": "text", "text": instructions})

    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            # If the model declines, the API retries on a fallback model in the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
            },
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as e:
        raise StoryError("Anthropic API key is missing or invalid (set ANTHROPIC_API_KEY).") from e
    except anthropic.RateLimitError as e:
        raise StoryError("Rate limited by the Claude API - try again in a minute.") from e
    except anthropic.BadRequestError as e:
        raise StoryError(f"Claude API rejected the request: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise StoryError(f"Claude API error ({e.status_code}). Try again later.") from e
    except anthropic.APIConnectionError as e:
        raise StoryError("Could not reach the Claude API.") from e

    if response.stop_reason == "refusal":
        raise StoryError("Claude declined to write about these photos.")
    if response.stop_reason == "max_tokens":
        raise StoryError("The response was cut off - try fewer photos.")

    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise StoryError("Claude returned no text.")
    result = json.loads(text)

    # Line captions up with photos, even if one is missing or out of order.
    by_number = {c["photo_number"]: c for c in result["captions"]}
    result["captions"] = [
        by_number.get(p.number, {"photo_number": p.number, "caption": "", "hashtags": []})
        for p in photos
    ]
    return result
