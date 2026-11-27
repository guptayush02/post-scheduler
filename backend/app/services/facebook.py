import asyncio
import json
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app.core.config import settings

INSTAGRAM_CONTAINER_POLL_INTERVAL_SECONDS = 2
INSTAGRAM_CONTAINER_MAX_POLLS = 30
# Reels are transcoded by Instagram before they can be published, which
# routinely takes several minutes - far longer than an image.
INSTAGRAM_VIDEO_POLL_INTERVAL_SECONDS = 5
INSTAGRAM_VIDEO_MAX_POLLS = 120  # 10 minutes


class FacebookAPIError(Exception):
    def __init__(self, message: str, code: int | None = None, creation_id: str | None = None):
        super().__init__(message)
        self.code = code
        # Set when Instagram accepted the media but we gave up waiting on
        # it, so a retry can publish that container instead of re-uploading.
        self.creation_id = creation_id

    @property
    def is_auth_error(self) -> bool:
        # 190 = OAuthException (invalid/expired token), 102/463/467 = session issues.
        return self.code in (190, 102, 463, 467)


def _graph_url(path: str) -> str:
    return f"https://graph.facebook.com/{settings.fb_graph_version}/{path}"


def _raise_for_error(data: dict) -> None:
    error = data.get("error")
    if error:
        raise FacebookAPIError(error.get("message", "Facebook API error"), code=error.get("code"))


def build_oauth_url(state: str) -> str:
    params = {
        "client_id": settings.fb_app_id or "",
        "redirect_uri": settings.fb_oauth_redirect_uri,
        "state": state,
        "scope": settings.fb_oauth_scopes,
        "response_type": "code",
    }
    if settings.config_id is not None:
        params["config_id"] = settings.config_id
    return f"https://www.facebook.com/{settings.fb_graph_version}/dialog/oauth?{urlencode(params)}"


async def _get(path: str, params: dict) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(_graph_url(path), params=params)
    data = resp.json()
    _raise_for_error(data)
    return data


async def _post_form(path: str, data: dict) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(_graph_url(path), data=data)
    body = resp.json()
    _raise_for_error(body)
    return body


async def _post_multipart(path: str, data: dict, file_path: str, file_field: str) -> dict:
    with open(file_path, "rb") as f:
        files = {file_field: (Path(file_path).name, f)}
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(_graph_url(path), data=data, files=files)
    body = resp.json()
    _raise_for_error(body)
    return body


async def exchange_code_for_user_token(code: str) -> dict:
    """Returns {access_token, token_type, expires_in} for a short-lived user token."""
    return await _get(
        "oauth/access_token",
        {
            "client_id": settings.fb_app_id,
            "redirect_uri": settings.fb_oauth_redirect_uri,
            "client_secret": settings.fb_app_secret,
            "code": code,
        },
    )


async def exchange_for_long_lived_token(short_lived_or_current_token: str) -> dict:
    """Exchanges a short-lived (or still-valid long-lived) user token for a
    fresh long-lived one (~60 days). Returns {access_token, token_type, expires_in}.
    """
    return await _get(
        "oauth/access_token",
        {
            "grant_type": "fb_exchange_token",
            "client_id": settings.fb_app_id,
            "client_secret": settings.fb_app_secret,
            "fb_exchange_token": short_lived_or_current_token,
        },
    )


async def get_pages(user_token: str) -> list[dict]:
    """Returns the user's Facebook Pages, each with its own Page access token."""
    data = await _get("me/accounts", {"access_token": user_token})
    return data.get("data", [])


async def get_linked_instagram(page_id: str, page_token: str) -> dict | None:
    """Returns {id, username} for the Page's linked Instagram professional
    account, or None if it has none.
    """
    data = await _get(
        page_id,
        {"fields": "instagram_business_account{id,username}", "access_token": page_token},
    )
    return data.get("instagram_business_account")


async def publish_page_feed(page_id: str, page_token: str, message: str) -> dict:
    """Text-only Page post. Returns {id: '<page_id>_<post_id>'}."""
    return await _post_form(f"{page_id}/feed", {"message": message, "access_token": page_token})


async def publish_page_photo(page_id: str, page_token: str, caption: str, file_path: str) -> dict:
    """Uploads a local image and creates a proper feed post with it attached.

    Posting straight to /{page_id}/photos (with published defaulting to true)
    only reliably adds the image to the Page's "Photos" album rather than
    creating a normal timeline post - this two-step flow (upload unpublished,
    then attach it to a /feed post) is Meta's documented way to get a real
    feed post out of a single photo.
    """
    photo = await _post_multipart(
        f"{page_id}/photos",
        {"published": "false", "access_token": page_token},
        file_path,
        "source",
    )
    return await _post_form(
        f"{page_id}/feed",
        {
            "message": caption,
            "attached_media": json.dumps([{"media_fbid": photo["id"]}]),
            "access_token": page_token,
        },
    )


async def publish_page_photos(page_id: str, page_token: str, caption: str, file_paths: list[str]) -> dict:
    """Multi-photo feed post: same unpublished-upload-then-attach flow as
    publish_page_photo, with every image attached (in order) to one post."""
    ids = []
    for file_path in file_paths:
        photo = await _post_multipart(
            f"{page_id}/photos",
            {"published": "false", "access_token": page_token},
            file_path,
            "source",
        )
        ids.append(photo["id"])
    return await _post_form(
        f"{page_id}/feed",
        {
            "message": caption,
            "attached_media": json.dumps([{"media_fbid": i} for i in ids]),
            "access_token": page_token,
        },
    )


async def publish_page_video(page_id: str, page_token: str, description: str, file_path: str) -> dict:
    """Direct-upload a local video file as a Page video post. Returns {id}."""
    return await _post_multipart(
        f"{page_id}/videos",
        {"description": description, "access_token": page_token},
        file_path,
        "source",
    )


async def create_instagram_container(
    ig_user_id: str, ig_token: str, caption: str, media_url: str, is_video: bool
) -> str:
    """Starts Instagram's async media processing for a publicly-fetchable
    media_url. Returns a creation_id (container) to poll and then publish.
    """
    data = {"caption": caption, "access_token": ig_token}
    if is_video:
        data["video_url"] = media_url
        data["media_type"] = "REELS"
    else:
        data["image_url"] = media_url

    result = await _post_form(f"{ig_user_id}/media", data)
    return result["id"]


async def get_container_status(creation_id: str, ig_token: str) -> str:
    data = await _get(creation_id, {"fields": "status_code", "access_token": ig_token})
    return data.get("status_code", "UNKNOWN")


async def publish_instagram_container(ig_user_id: str, ig_token: str, creation_id: str) -> dict:
    return await _post_form(
        f"{ig_user_id}/media_publish", {"creation_id": creation_id, "access_token": ig_token}
    )


async def publish_to_instagram(
    ig_user_id: str,
    ig_token: str,
    caption: str,
    media_url: str,
    is_video: bool,
    existing_creation_id: str | None = None,
) -> str:
    """Full create-container -> poll -> publish flow. Returns the published media id.

    existing_creation_id: a container from an earlier attempt that timed out
    while Instagram was still processing it - reused if it's still usable.
    """
    creation_id = None
    if existing_creation_id:
        try:
            status_code = await get_container_status(existing_creation_id, ig_token)
        except FacebookAPIError:
            status_code = "UNKNOWN"
        if status_code == "PUBLISHED":
            raise FacebookAPIError("This media was already published to Instagram")
        if status_code in ("FINISHED", "IN_PROGRESS"):
            creation_id = existing_creation_id
    if not creation_id:
        creation_id = await create_instagram_container(ig_user_id, ig_token, caption, media_url, is_video)

    if is_video:
        await _wait_for_container(
            creation_id, ig_token, INSTAGRAM_VIDEO_MAX_POLLS, INSTAGRAM_VIDEO_POLL_INTERVAL_SECONDS
        )
    else:
        await _wait_for_container(creation_id, ig_token)

    result = await publish_instagram_container(ig_user_id, ig_token, creation_id)
    return result.get("id", "")


async def _wait_for_container(
    creation_id: str,
    ig_token: str,
    max_polls: int = INSTAGRAM_CONTAINER_MAX_POLLS,
    interval: float = INSTAGRAM_CONTAINER_POLL_INTERVAL_SECONDS,
) -> None:
    for _ in range(max_polls):
        status_code = await get_container_status(creation_id, ig_token)
        if status_code == "FINISHED":
            return
        if status_code in ("ERROR", "EXPIRED"):
            raise FacebookAPIError(f"Instagram media processing failed ({status_code})")
        await asyncio.sleep(interval)
    raise FacebookAPIError(
        "Timed out waiting for Instagram to finish processing the media", creation_id=creation_id
    )


async def publish_carousel_to_instagram(
    ig_user_id: str, ig_token: str, caption: str, media_urls: list[str]
) -> str:
    """Image carousel: one item container per image, then a CAROUSEL
    container with them as children -> poll -> publish. Returns the media id."""
    children = []
    for media_url in media_urls:
        item = await _post_form(
            f"{ig_user_id}/media",
            {"image_url": media_url, "is_carousel_item": "true", "access_token": ig_token},
        )
        await _wait_for_container(item["id"], ig_token)
        children.append(item["id"])
    carousel = await _post_form(
        f"{ig_user_id}/media",
        {
            "media_type": "CAROUSEL",
            "children": ",".join(children),
            "caption": caption,
            "access_token": ig_token,
        },
    )
    await _wait_for_container(carousel["id"], ig_token)
    result = await publish_instagram_container(ig_user_id, ig_token, carousel["id"])
    return result.get("id", "")
