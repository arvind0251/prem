"""Voice-chat watchdog.

Problem: after the bot has joined a voice chat, a network hiccup can kill the audio
connection. py-tgcalls then only clears its own cache and tells nobody, so the bot
stays in the voice chat but nothing is heard until someone ends the chat and plays again.

Fix: every few seconds ask the library how many seconds of the current track were
played. If that number stops growing (or the connection is gone) while the music is
not paused, play the same track again from the last position - what a person would
do by hand.
"""

import asyncio
import logging

from pytgcalls.exceptions import NotInCallError

from IQ_Paid.utils.songcache import cached_path

log = logging.getLogger("IQ_Paid.vcwatchdog")


def _seconds(text):
    try:
        total = 0
        for part in str(text).split(":"):
            total = total * 60 + int(part)
        return total
    except Exception:
        return 0


async def check_chat(chat_id, state, *, db, get_assistant, is_playing, play_again, stuck_limit=2, max_tries=2):
    """Check one chat. Returns a short word describing what happened (used by logs and tests)."""
    queue = db.get(chat_id)
    if not queue:
        state.pop(chat_id, None)
        return "idle"
    track = queue[0]
    vidid = str(track.get("vidid", ""))
    if track.get("streamtype") not in ("audio", "video") or vidid.startswith(("live_", "index_")):
        return "skip"
    if not await is_playing(chat_id):  # paused on purpose
        return "paused"

    key = (track.get("file"), vidid)
    st = state.get(chat_id)
    if not st or st["key"] != key:  # new track: start counting again
        st = state[chat_id] = {"key": key, "last": None, "stuck": 0, "tries": 0}

    assistant = await get_assistant(chat_id)
    try:
        now = await assistant.time(chat_id)
        dead = False
    except NotInCallError:
        now, dead = None, True

    try:
        pos = int(track.get("played") or 0)  # position kept by the bot itself (also right after /seek or a resume)
    except (TypeError, ValueError):
        pos = 0
    total = _seconds(track.get("dur"))
    if total and pos >= total - 8:  # the track is about to end anyway
        return "ending"

    if not dead:
        if st["last"] is None:  # first reading: just remember it
            pass
        elif now == st["last"]:  # exactly the same second again: no audio went out
            st["stuck"] += 1
        else:  # moved on, or the stream was restarted (seek / resume): healthy
            st["stuck"], st["tries"] = 0, 0
            state["_ever_moved"] = True
        st["last"] = now
        # if the library's clock has never moved in this process we cannot trust it: do nothing
        if st["stuck"] < stuck_limit or not state.get("_ever_moved"):
            return "ok"

    if st["tries"] >= max_tries:
        return "gave_up"
    st["tries"] += 1
    st["stuck"], st["last"] = 0, None
    reason = "connection lost" if dead else f"audio stuck at {pos}s"
    source = (cached_path(vidid) if vidid and track.get("streamtype") == "audio" else None) or track.get("file")
    log.warning(f"VC watchdog: {reason} in {chat_id}, playing again from {pos}s (try {st['tries']}/{max_tries})")
    try:
        await play_again(chat_id, source, track.get("streamtype") == "video", pos if pos >= 5 else 0)
        return "recovered"
    except Exception as e:
        log.error(f"VC watchdog: replay failed in {chat_id}: {type(e).__name__}: {str(e)[:150]}")
        return "failed"


async def run_watchdog(*, db, get_assistant, is_playing, play_again, interval=10):
    state = {}
    log.info("VC watchdog started")
    while True:
        await asyncio.sleep(interval)
        for chat_id in list(db.keys()):
            try:
                await check_chat(
                    chat_id, state, db=db, get_assistant=get_assistant, is_playing=is_playing, play_again=play_again
                )
            except Exception as e:  # the watchdog itself must never stop
                log.error(f"VC watchdog error in {chat_id}: {type(e).__name__}: {str(e)[:150]}")
        for gone in [c for c in state if c != "_ever_moved" and c not in db]:
            state.pop(gone, None)
