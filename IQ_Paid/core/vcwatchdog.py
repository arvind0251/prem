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
        st = state[chat_id] = {"key": key, "last": None, "base": 0, "pos": 0, "stuck": 0, "tries": 0}

    assistant = await get_assistant(chat_id)
    try:
        now = await assistant.time(chat_id)
        dead = False
    except NotInCallError:
        now, dead = None, True

    if not dead:
        total = _seconds(track.get("dur"))
        if total and st["base"] + now >= total - 8:  # the track is about to end anyway
            return "ending"
        if st["last"] is None:  # first reading (or first after a replay): just remember it
            pass
        elif now <= st["last"]:
            st["stuck"] += 1
        else:  # time is moving: all good
            st["stuck"], st["tries"] = 0, 0
        if st["last"] is None or now > st["last"]:
            st["pos"] = st["base"] + now
        st["last"] = now
        if st["stuck"] < stuck_limit:
            return "ok"

    if st["tries"] >= max_tries:
        return "gave_up"
    st["tries"] += 1
    st["stuck"], st["last"] = 0, None
    reason = "connection lost" if dead else f"audio stuck at {st['pos']}s"
    source = (cached_path(vidid) if vidid else None) or track.get("file")
    log.warning(f"VC watchdog: {reason} in {chat_id}, playing again from {st['pos']}s (try {st['tries']}/{max_tries})")
    seek = st["pos"] if st["pos"] >= 5 else 0
    try:
        await play_again(chat_id, source, track.get("streamtype") == "video", seek)
        st["base"] = seek  # the library counts time from the start of the new stream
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
        for gone in [c for c in state if c not in db]:
            state.pop(gone, None)
