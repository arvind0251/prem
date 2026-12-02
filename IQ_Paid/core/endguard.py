"""Do not believe a 'stream ended' event blindly.

The bot used to treat every StreamEnded event as "song finished": it dropped the
track and, with an empty queue, left the voice chat. If the audio source dies early
(API cut the stream, a saved file is cut short, ffmpeg lost the network ...) the
song therefore ended in the middle.

Now the event is compared with the real length of the song. If it comes too early the
song is resumed from the position it had reached, first from the best source
available (a complete saved copy, or a fresh stream link from the API).
"""

import logging
import os
import time

from IQ_Paid.utils.songcache import cached_path, is_cache_path

log = logging.getLogger("IQ_Paid.endguard")


async def handle_stream_end(
    chat_id,
    state,
    *,
    db,
    play_again,
    fresh_stream,
    now=time.monotonic,
    max_resumes=2,
    margin=15,
):
    """Returns 'ignored' (spurious event), 'resumed' (song continues) or 'normal' (treat as finished)."""
    quiet = state.setdefault("quiet", {})
    if now() < quiet.get(chat_id, 0):  # echo of a stream we replaced ourselves a moment ago
        return "ignored"

    queue = db.get(chat_id)
    if not queue:
        return "normal"
    track = queue[0]
    vidid = str(track.get("vidid", ""))
    kind = track.get("streamtype")
    if kind not in ("audio", "video") or vidid.startswith(("live_", "index_")):
        return "normal"
    try:
        total = int(track.get("seconds") or 0)
        pos = int(track.get("played") or 0)
    except (TypeError, ValueError):
        return "normal"
    if total < 40 or pos >= total - margin:  # unknown / very short / really finished
        return "normal"

    key = (track.get("file"), vidid)
    resumes = state.setdefault("resume", {})
    r = resumes.get(chat_id)
    if not r or r["key"] != key:
        r = resumes[chat_id] = {"key": key, "n": 0, "pos": pos}
    elif pos >= r["pos"] + 20:  # it played on for a while: a new problem gets a new budget
        r["n"] = 0
    r["pos"] = pos
    if r["n"] >= max_resumes:
        log.error(f"Stream in {chat_id} keeps ending early ({pos}s of {total}s), giving up on this song")
        return "normal"
    r["n"] += 1

    file = track.get("file")
    sources = []
    if is_cache_path(file):  # the saved copy is cut short: throw it away, a new one is saved next time
        try:
            os.remove(file)
        except OSError:
            pass
    elif vidid and kind == "audio":  # saved copies are audio only
        saved = cached_path(vidid)
        if saved:
            sources.append(saved)
    try:
        fresh = await fresh_stream(vidid, "video" if kind == "video" else "audio") if vidid else None
    except Exception:
        fresh = None
    if fresh and fresh not in sources:
        sources.append(fresh)
    if file and not is_cache_path(file) and file not in sources:
        sources.append(file)
    if not sources:
        return "normal"

    source = sources[(r["n"] - 1) % len(sources)]
    seek = pos if pos >= 5 else 0
    log.warning(f"Stream ended early in {chat_id} ({pos}s of {total}s), resuming (try {r['n']}/{max_resumes})")
    try:
        await play_again(chat_id, source, kind == "video", seek)
    except Exception as e:
        log.error(f"Resume failed in {chat_id}: {type(e).__name__}: {str(e)[:150]}")
        return "normal"
    quiet[chat_id] = now() + 2
    return "resumed"
