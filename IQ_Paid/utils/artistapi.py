import asyncio
import logging
import time
from urllib.parse import urlencode

import requests

from config import ARTIST_API_URL, ARTIST_API_KEY, YT_API_KEY2, YTPROXY_URL2

logger = logging.getLogger(__name__)

_JSON_KEYS = ("stream", "stream_url", "url", "audio_url", "video_url", "download_url", "link")
_MEDIA_HINTS = ("audio/", "video/", "octet-stream", "mpegurl", "mp2t")

# When an API rejects our key, stop calling it for a while (and say so once in the log)
_DOWN = {}
DOWN_MINUTES = 10


def is_down(name: str) -> bool:
    return time.monotonic() < _DOWN.get(name, 0)


def mark_down(name: str, why: str) -> None:
    first = not is_down(name)
    _DOWN[name] = time.monotonic() + DOWN_MINUTES * 60
    if first:
        logger.error(f"{name} paused for {DOWN_MINUTES} min: {why}")


def _find_url(data):
    if isinstance(data, dict):
        for key in _JSON_KEYS:
            val = data.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val
        for val in data.values():
            if isinstance(val, dict):
                found = _find_url(val)
                if found:
                    return found
    return None


def _fetch(video_id: str, kind: str):
    if not (ARTIST_API_URL and ARTIST_API_KEY) or kind not in ("audio", "video") or is_down("ArtistBots"):
        return None
    params = {"url": video_id, "type": kind, "api_key": ARTIST_API_KEY}
    full_url = f"{ARTIST_API_URL.rstrip('/')}/stream?{urlencode(params)}"
    try:
        resp = requests.get(
            full_url,
            stream=True,
            timeout=20,
            allow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        try:
            if resp.status_code in (401, 403):
                mark_down("ArtistBots", f"HTTP {resp.status_code}, the API key is rejected - check ARTIST_API_KEY in .env")
                return None
            if resp.status_code != 200:
                logger.error(f"ArtistBots {kind} HTTP {resp.status_code}: {video_id}")
                return None
            ctype = resp.headers.get("Content-Type", "").lower()
            if "json" in ctype:
                return _find_url(resp.json())
            if "html" in ctype:
                return None
            if any(h in ctype for h in _MEDIA_HINTS) or not ctype:
                return full_url
            return None
        finally:
            resp.close()
    except Exception as e:
        logger.error(f"ArtistBots {kind} failed: {type(e).__name__}")
        return None


async def get_artist_stream(video_id: str, kind: str = "audio"):
    """Playable stream URL from ArtistBots API, or None."""
    return await asyncio.to_thread(_fetch, video_id, kind)


def _playable(url: str) -> bool:
    """A tiny range request: does this link really give audio (what ffmpeg will need)?"""
    for attempt in range(4):  # 423/425/503 = "not ready yet": wait a moment and ask again
        try:
            resp = requests.get(url, stream=True, timeout=12, headers={"Range": "bytes=0-1023", "User-Agent": "Mozilla/5.0"})
            try:
                if resp.status_code in (423, 425, 503) and attempt < 3:
                    time.sleep(1.2)
                    continue
                ctype = resp.headers.get("Content-Type", "").lower()
                return resp.status_code in (200, 206) and (
                    ctype.startswith(("audio/", "video/")) or "octet-stream" in ctype or "mpegurl" in ctype
                )
            finally:
                resp.close()
        except Exception:
            return False
    return False


def _fetch_babies(video_id: str):
    if not (YT_API_KEY2 and YTPROXY_URL2) or is_down("BabiesIQ"):
        return None
    try:
        resp = requests.get(
            f"{YTPROXY_URL2.rstrip('/')}/api/song",
            params={"query": video_id, "api": YT_API_KEY2},
            timeout=12,
        )
        if resp.status_code in (401, 403):
            mark_down("BabiesIQ", f"HTTP {resp.status_code}, the API key is rejected - check YT_API_KEY2 in .env")
            return None
        if resp.status_code != 200:
            logger.error(f"BabiesIQ audio HTTP {resp.status_code}: {video_id}")
            return None
        stream = resp.json().get("stream")
        if not (isinstance(stream, str) and stream.startswith("http")):
            return None
        # the link must really play; some links only work with the api key attached
        keyed = stream + ("&" if "?" in stream else "?") + "api=" + YT_API_KEY2
        for candidate in (stream, keyed):
            if _playable(candidate):
                return candidate
        logger.error(f"BabiesIQ link is not playable (with or without key): {video_id}")
        return None
    except Exception as e:
        logger.error(f"BabiesIQ audio failed: {type(e).__name__}")
        return None


async def _tag(name, coro):
    return name, await coro


async def get_fast_stream(video_id: str, kind: str = "audio", timeout: float = 15):
    """Ask every configured API at the same time; return the first working stream URL."""
    started = time.monotonic()
    pending = {asyncio.create_task(_tag("ArtistBots", get_artist_stream(video_id, kind)))}
    if kind == "audio":
        pending.add(asyncio.create_task(_tag("BabiesIQ", asyncio.to_thread(_fetch_babies, video_id))))
    result, winner = None, None
    try:
        while pending and result is None:
            left = timeout - (time.monotonic() - started)
            if left <= 0:
                break
            done, pending = await asyncio.wait(pending, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break
            for task in done:
                try:
                    name, value = task.result()
                except Exception:
                    name, value = None, None
                if value:
                    result, winner = value, name
                    break
    finally:
        for task in pending:
            task.cancel()
    if result:
        logger.info(f"Fast {kind} stream ready in {time.monotonic() - started:.1f}s via {winner}: {video_id}")
    return result


def artist_download_url(video_id: str):
    """ArtistBots /download link (a real file, meant for saving). None if the API is not configured."""
    if not (ARTIST_API_URL and ARTIST_API_KEY) or is_down("ArtistBots"):
        return None
    params = {"url": video_id, "type": "audio", "api_key": ARTIST_API_KEY}
    return f"{ARTIST_API_URL.rstrip('/')}/download?{urlencode(params)}"
