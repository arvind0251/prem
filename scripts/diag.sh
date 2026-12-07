#!/usr/bin/env bash
# Why does the bot join the voice chat but play no sound?
# Run on the VPS from the repo folder:   bash scripts/diag.sh [VIDEO_ID]
# API keys are never printed (everything goes through hide()).

cd "$(dirname "$0")/.." || exit 1
set -a; [ -f .env ] && . ./.env; set +a
hide() { sed -E 's/(api_key|api|token)=[^&" )]+/\1=HIDDEN/g'; }
PY="venv/bin/python"; [ -x "$PY" ] || PY="python3"
VID="${1:-}"
[ -z "$VID" ] && VID="$(ls -t songs 2>/dev/null | grep -v '\.part$' | head -1 | cut -d. -f1)"
[ -z "$VID" ] && VID="zWEOx7TSM6I"
ART="${ARTIST_API_URL:-https://api.artistbotsapi.bond}"
BAB="${YTPROXY_URL2:-https://api.babiesiq.tech}"

echo "=== 1) ffmpeg / ffprobe (the bot needs both)"
for t in ffmpeg ffprobe; do printf "%s: " "$t"; command -v "$t" || echo "MISSING"; done
ffmpeg -version 2>/dev/null | head -1

echo; echo "=== 2) libraries"
venv/bin/pip list 2>/dev/null | grep -iE "^(kurigram|pyrogram|py-tgcalls|ntgcalls) " || echo "(venv/bin/pip not found)"

echo; echo "=== 3) bot process and settings"
echo "bot processes running: $(ps aux | grep -c '[I]Q_Paid')   (must be 1)"
for k in RICH_CARD VC_WATCHDOG SONG_CACHE_MB; do echo "$k=${!k:-<not set>}"; done
df -h . | tail -1

echo; echo "=== 4) saved songs (songs/)"
ls -lh songs 2>/dev/null | head -6
for f in $(ls -t songs/* 2>/dev/null | grep -v '\.part$' | head -2); do
  echo "--- $f"
  ffprobe -v error -show_entries format=format_name,duration:stream=codec_name,channels -of default=nw=1 "$f" 2>&1 | hide | head -6
  if ffmpeg -v error -t 5 -i "$f" -f null - 2>&1 | hide | grep -q .; then echo "decode test: PROBLEM (see above)"; else echo "decode test: OK (first 5 s decode fine)"; fi
done

echo; echo "=== 5) ArtistBots stream for $VID"
if [ -n "$ARTIST_API_KEY" ]; then
  curl -s -m 25 -r 0-200000 -o /dev/null -w "HTTP %{http_code} | %{content_type} | %{size_download} bytes | %{time_total}s\n" \
    "$ART/stream?url=$VID&type=audio&api_key=$ARTIST_API_KEY" 2>&1 | hide
else echo "ARTIST_API_KEY is not set in .env"; fi

echo; echo "=== 6) BabiesIQ for $VID"
if [ -n "$YT_API_KEY2" ]; then
  curl -s -m 25 -o /tmp/diag_song.json -w "/api/song: HTTP %{http_code} | %{time_total}s\n" "$BAB/api/song?query=$VID&api=$YT_API_KEY2" 2>&1 | hide
  BSTREAM="$($PY -c "import json;d=json.load(open('/tmp/diag_song.json'));print(d.get('stream') or '')" 2>/dev/null)"
  if [ -n "$BSTREAM" ]; then
    echo "stream link received: $(echo "$BSTREAM" | hide)"
    curl -s -m 25 -r 0-200000 -o /dev/null -w "stream WITHOUT key : HTTP %{http_code} | %{content_type} | %{size_download} bytes\n" "$BSTREAM" 2>&1 | hide
    curl -s -m 25 -r 0-200000 -o /dev/null -w "stream WITH key    : HTTP %{http_code} | %{content_type} | %{size_download} bytes\n" "$BSTREAM?api=$YT_API_KEY2" 2>&1 | hide
  else echo "no stream link in the answer: $(head -c 200 /tmp/diag_song.json | hide)"; fi
else echo "YT_API_KEY2 is not set in .env"; fi

echo; echo "=== 7) what ffprobe sees on the live stream (the bot does this first, 20 s limit)"
[ -n "$ARTIST_API_KEY" ] && { printf "ArtistBots: "; timeout 25 ffprobe -v error -show_entries format=duration -of csv=p=0 "$ART/stream?url=$VID&type=audio&api_key=$ARTIST_API_KEY" 2>&1 | hide | head -3; }
[ -n "$BSTREAM" ] && { printf "BabiesIQ  : "; timeout 25 ffprobe -v error -show_entries format=duration -of csv=p=0 "$BSTREAM" 2>&1 | hide | head -3; }

echo; echo "=== 8) latest bot problems (keys hidden)"
pm2 logs musicbot --lines 250 --nostream 2>&1 | hide | grep -iE "error|traceback|failed|early|watchdog|ffmpeg|ffprobe|via " | grep -v "user_id" | tail -25
echo; echo "=== done. Send this whole output (it contains no keys)."
