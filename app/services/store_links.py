"""Read-only public recording lookup. Only fixed provider endpoints are called."""

import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx

from app.services import distribution as d

SERVICES = {
    "spotify": "spotify_track",
    "appleMusic": "apple_music",
    "youtube": "youtube_video",
    "youtubeMusic": "youtube_music",
    "deezer": "deezer",
}


def _get(client: httpx.Client, url: str, **kwargs) -> dict:
    with client.stream("GET", url, **kwargs) as response:
        if response.status_code == 404:
            return {}
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > 512_000:
                raise ValueError("Oversized lookup response")
            body.extend(chunk)
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("Invalid lookup response")
        return data


def _add(links: dict, kind: str, value: object) -> None:
    if not isinstance(value, str) or not value or len(value) > 1024:
        return
    try:
        url = urlsplit(value)
        if "\\" in value or any(c.isspace() for c in value):
            return
        if kind.startswith("youtube") and not (
            (url.hostname == "youtu.be" and url.path.strip("/"))
            or (url.path == "/watch" and parse_qs(url.query).get("v"))
        ):
            return
        if kind == "deezer" and "/track/" not in url.path:
            return
        if kind == "apple_music" and not (
            "/song/" in url.path or parse_qs(url.query).get("i")
        ):
            return
        links[kind] = d.normalize_identifier(kind, value, True)
    except ValueError:
        return


def _apple(client: httpx.Client, recording: dict, links: dict) -> str:
    album = recording.get("album")
    album_id = album.get("id") if isinstance(album, dict) else None
    if not isinstance(album_id, int):
        return ""
    upc = _get(client, f"https://api.deezer.com/album/{album_id}").get("upc")
    if not isinstance(upc, str) or not re.fullmatch(r"[0-9]{12,13}", upc):
        return ""
    data = _get(
        client,
        "https://itunes.apple.com/lookup",
        params={"upc": upc, "country": "IT", "entity": "song", "limit": 100},
    )
    matches = [
        item
        for item in data.get("results", [])
        if isinstance(item, dict)
        and item.get("kind") == "song"
        and isinstance(recording.get("title"), str)
        and isinstance(recording.get("track_position"), int)
        and isinstance(recording.get("disk_number"), int)
        and item.get("trackName") == recording.get("title")
        and item.get("trackNumber") == recording.get("track_position")
        and item.get("discNumber") == recording.get("disk_number")
        and isinstance(item.get("artistName"), str)
    ]
    if len(matches) == 1:
        _add(links, "apple_music", matches[0].get("trackViewUrl"))
        name = matches[0]["artistName"]
        if "apple_music" in links and name != recording["artist"].get("name"):
            return name[:255]
    return ""


def lookup(isrc: str, token: str) -> dict:
    code = d.normalize_identifier("isrc", isrc, True)
    links: dict[str, str] = {}
    title: object = ""
    partial = False
    apple_artist = ""
    errors = (httpx.HTTPError, ValueError, TypeError, RecursionError)
    with httpx.Client(timeout=5, follow_redirects=False) as client:
        if token:
            try:
                data = _get(
                    client,
                    "https://api.musicfetch.io/isrc",
                    params={
                        "isrc": code, "services": ",".join(SERVICES), "country": "IT"
                    },
                    headers={"x-token": token},
                )
                result = data.get("result")
                if isinstance(result, dict) and result.get("isrc") == code:
                    title = result.get("name")
                    services = result.get("services")
                    if isinstance(services, dict):
                        for service, kind in SERVICES.items():
                            item = services.get(service)
                            if isinstance(item, dict):
                                _add(links, kind, item.get("link"))
            except errors:
                partial = True
        if "deezer" not in links or "apple_music" not in links:
            try:
                track = _get(client, f"https://api.deezer.com/track/isrc:{code}")
                if track.get("isrc") == code and isinstance(track.get("id"), int):
                    title = track.get("title")
                    links["deezer"] = f"https://www.deezer.com/track/{track['id']}"
                    if "apple_music" not in links and isinstance(
                        track.get("artist"), dict
                    ):
                        apple_artist = _apple(client, track, links)
                elif not isinstance(track.get("error"), dict) or (
                    track["error"].get("code") != 800
                ):
                    partial = True
            except errors:
                partial = True
    apple = links.get("apple_music")
    if apple:
        url = urlsplit(apple)
        _add(links, "itunes", url._replace(netloc="itunes.apple.com").geturl())
    return {
        "title": title[:255] if isinstance(title, str) else "",
        "links": links,
        "partial": partial,
        "apple_artist": apple_artist,
    }
