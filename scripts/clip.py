"""YouTube link -> ~10 vertical Reels in queue/, all on a GitHub runner (no PC, no OpenShorts).

    python scripts/clip.py <youtube-url> [credit]   # one link
    python scripts/clip.py --links                  # every links.txt line not yet in state/sources.txt

Gemini watches the video from its URL and picks the moments (start/end, where the action is for the
vertical crop) and writes caption, cover text, keywords and a Hinglish voiceover. yt-dlp downloads,
ffmpeg cuts: 3 s teaser + clip, 1080x1920, voiceover over ducked game audio. post.yml posts them.
Env: GEMINI_API_KEY; optional GEMINI_MODEL, TTS_MODEL, CLIPS, YOUTUBE_COOKIES (cookies.txt text).
"""
import base64
import http.client
import json
import os
import pathlib
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORK = ROOT / "_work"
KEY = os.environ["GEMINI_API_KEY"]
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
TTS_MODEL = os.environ.get("TTS_MODEL") or "gemini-3.8-flash-tts"
CLIPS = int(os.environ.get("CLIPS") or 10)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
TEASER = 3.0

PROMPT = """You are a viral Instagram Reels / YouTube Shorts editor for a gaming page.
Watch this video and pick the {n} best moments for vertical Reels: each 25-35 seconds long, a complete
moment (setup -> payoff), the most action-packed, funny, shocking or impressive parts (driving, chases,
missions, fights, big reactions). No overlap, no intros/outros/sponsor reads.
For each moment return:
"start", "end": seconds from the start of the video.
"x": where the main action sits horizontally, 0 = left edge, 0.5 = centre, 1 = right edge (the Reel is a
  vertical crop of the frame around this point).
"game": the game's short name (e.g. "GTA 6", "GTA 5"), "" if none.
"best": seconds from the moment's start where its most gripping 3 seconds begin. They are replayed as a
  teaser BEFORE the clip, so they must make people need to see what happens. At most length - 3.
"cover": 2-5 word cover text, punchy, curiosity-driven, no emojis, no hashtags (e.g. "HE DID WHAT?!").
"caption": line 1 a scroll-stopping hook naming the game with 1-2 emojis (first 125 characters make
  people tap "more"); a blank line; 2-3 short punchy lines building the story; a blank line; a call to
  action (debate question, "save this", "tag a friend who...") ending in 👇; a blank line; 10-12
  hashtags on one line mixing broad and niche, add #gtaindia for GTA.
  Hook, cover and caption in Hinglish: casual Hindi in Roman letters mixed with English gaming words.
"keywords": 12-15 lowercase search phrases for THIS moment, most specific first, no "#". Only what it
  really shows: never "leak", "trailer", "free download" or other bait unless true.
"voiceover": what an excited Indian gaming YouTuber says over THIS Reel in Hinglish, fast and hyped,
  reacting to what happens: about 2.3 words per second of (length + 3) seconds, a hook line first,
  ending in a comment bait ("comment karo..."). No emojis, hashtags or stage directions.
Never invent what is not in the video. Return a JSON array of objects with keys
start, end, x, game, best, cover, caption, keywords, voiceover.
The video is titled: "{title}"."""


def run(*cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def gemini(model, parts, config, waits=(30, 90, 180, 0)):
    for wait in waits:  # 503 "high demand" passes within minutes; 429 = no quota, don't retry
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            json.dumps({"contents": [{"parts": parts}], "generationConfig": config}).encode(),
            {"Content-Type": "application/json", "x-goog-api-key": KEY})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())["candidates"][0]["content"]["parts"]
        except urllib.error.HTTPError as e:
            msg, retry = f"{model} -> {e.code}: {e.read().decode()[:300]}", e.code in (500, 503)
        except (OSError, http.client.HTTPException) as e:  # dropped connection or timeout
            msg, retry = f"{model} -> {e!r}", True
        if not wait or not retry:
            raise SystemExit(msg)
        print(f"  Gemini busy, retrying in {wait}s")
        time.sleep(wait)


def ytdlp(*args):
    cookies = []
    if os.environ.get("YOUTUBE_COOKIES"):
        p = WORK / "cookies.txt"
        p.write_text(os.environ["YOUTUBE_COOKIES"])
        cookies = ["--cookies", str(p)]
    r = subprocess.run(["yt-dlp", "--no-playlist", "--no-warnings", *cookies, *args], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("yt-dlp: " + r.stderr.strip()[-800:])
    return r.stdout


def duration(path):
    return float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                     str(path), capture_output=True, text=True).stdout)


def render(src, m, out):
    """Moment m of src -> out: 1080x1920 crop around m['x'], best 3 s as a cold open, then the clip."""
    t0, t1 = float(m["start"]), float(m["end"])
    length = t1 - t0
    try:
        b = float(m.get("best"))
    except (TypeError, ValueError):
        b = length * 0.4
    b = min(max(b, 0.0), max(length - TEASER, 0.0))
    x = min(max(float(m.get("x") or 0.5), 0.0), 1.0)
    crop = f"crop=ih*9/16:ih:max(0\\,min(iw-ih*9/16\\,iw*{x:.3f}-ih*9/32)):0"  # full height, 9:16 around x
    graph = (f"[0:v]{crop},scale=1080:1920:flags=lanczos,setsar=1,split[a][b];"
             f"[a]trim={b:.2f}:{b + TEASER:.2f},setpts=PTS-STARTPTS[tv];[b]setpts=PTS-STARTPTS[mv];"
             f"[0:a]aresample=48000,asplit[x][y];[x]atrim={b:.2f}:{b + TEASER:.2f},asetpts=PTS-STARTPTS[ta];"
             f"[y]asetpts=PTS-STARTPTS[ma];[tv][ta][mv][ma]concat=n=2:v=1:a=1[v][a]")
    kw = ", ".join(m.get("keywords") or [])
    meta = {"title": m["caption"].splitlines()[0], "description": kw, "comment": kw, "keywords": kw}
    run("ffmpeg", "-y", "-v", "error", "-ss", f"{t0:.2f}", "-t", f"{length:.2f}", "-i", str(src),
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-profile:v", "high", "-maxrate", "12M",
        "-bufsize", "24M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
        *[a for k, v in meta.items() for a in ("-metadata", f"{k}={v}")],
        "-movflags", "+faststart+use_metadata_tags", str(out))


def voiceover(reel, text):
    """Gemini TTS voice on top, game audio ducked under it. Leaves reel as is when TTS is unavailable."""
    try:
        parts = gemini(TTS_MODEL, [{"text": "Say fast, hyped and excited, like an Indian gaming YouTuber "
                                             "reacting live: " + text}],
                       {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {
                           "prebuiltVoiceConfig": {"voiceName": os.environ.get("TTS_VOICE") or "Puck"}}}})
    except SystemExit as e:
        print(f"  voiceover unavailable ({str(e)[:120]})")
        return
    data, wav = base64.b64decode(parts[0]["inlineData"]["data"]), reel.with_suffix(".wav")
    if data[:4] == b"RIFF":
        wav.write_bytes(data)
    else:  # raw 16-bit PCM, 24 kHz mono
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000), w.writeframes(data)
    tmp = reel.with_suffix(".vo.mp4")
    run("ffmpeg", "-y", "-v", "error", "-i", str(reel), "-i", str(wav), "-filter_complex",
        "[1:a]aresample=48000,adelay=200|200,volume=1.8,asplit[v][k];"
        "[0:a][k]sidechaincompress=threshold=0.03:ratio=6:attack=10:release=300[bg];"
        "[bg][v]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]",
        "-map", "0:v", "-map", "[a]", "-map_metadata", "0", "-c:v", "copy",
        "-c:a", "aac", "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart+use_metadata_tags", str(tmp))
    tmp.replace(reel)


def cover(reel, out, game, words):
    """Punched-up teaser frame + big game label + cover text."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
    frame = reel.with_suffix(".frame.jpg")
    run("ffmpeg", "-y", "-v", "error", "-ss", "1.5", "-i", str(reel), "-frames:v", "1", "-q:v", "2", str(frame))
    img = Image.open(frame).convert("RGB").resize((1080, 1920))
    img = ImageEnhance.Color(ImageEnhance.Contrast(img).enhance(1.25)).enhance(1.35)
    img = img.filter(ImageFilter.UnsharpMask(3, 120, 3))
    W, H = img.size
    shade = Image.new("L", (W, H), 0)  # dark top and lower band so the text pops
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        f = y / H
        sd.line([(0, y), (W, y)], fill=int(min(170 * max(0, 1 - f / 0.22) + 150 * max(0, 1 - abs(f - 0.72) / 0.16), 200)))
    img = Image.composite(Image.new("RGB", (W, H)), img, shade)
    d = ImageDraw.Draw(img)
    def text(s, y, size, fill):
        d.multiline_text((W / 2, y), s, font=ImageFont.truetype(FONT, size), fill=fill, anchor="ma",
                         align="center", stroke_width=size // 12, stroke_fill="black", spacing=size // 10)
    if game:
        text(game, H * 0.05, W // 6, "#FFD400")
    words = "".join(ch for ch in words if ord(ch) < 0x2000).strip(" \"'“”").upper()
    if words:
        text(textwrap.fill(words, 12), H * 0.62, W // 8, "white")
    img.save(out, quality=92)


def with_credit(caption, credit):
    """'🎥 Credit: @name' just above the trailing hashtag line."""
    line = f"🎥 Credit: @{credit.lstrip('@')}"
    body, _, last = caption.rstrip().rpartition("\n")
    return f"{body}\n\n{line}\n{last}" if body and last.lstrip().startswith("#") else f"{caption.rstrip()}\n\n{line}"


def git(*args):
    run("git", "-C", str(ROOT), *args)


def clip(url, credit=""):
    WORK.mkdir(exist_ok=True)
    title = ytdlp("--print", "title", "--skip-download", url).strip()
    print(f"{title}\n  asking Gemini for {CLIPS} moments")
    parts = gemini(MODEL, [{"file_data": {"file_uri": url}}, {"text": PROMPT.format(n=CLIPS, title=title)}],
                   {"responseMimeType": "application/json", "mediaResolution": "MEDIA_RESOLUTION_LOW"})
    moments = [m for m in json.loads(parts[0]["text"]) if 8 <= float(m["end"]) - float(m["start"]) <= 90]
    if not moments:
        raise SystemExit("Gemini found no usable moments")
    src = WORK / "src.mp4"
    src.unlink(missing_ok=True)
    print("  downloading")
    ytdlp("-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b", "--merge-output-format", "mp4",
          "-o", str(src), url)
    end = duration(src)
    moments = [m for m in moments if float(m["start"]) < end - 8]
    for m in moments:
        m["end"] = min(float(m["end"]), end)

    manifest_path = ROOT / "queue" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    n = max((int(p["id"][1:]) for p in manifest), default=0)
    new = []
    for m in moments:
        n += 1
        rid = f"r{n:03d}"
        reel = ROOT / "queue" / f"{rid}.mp4"
        render(src, m, reel)
        if m.get("voiceover"):
            voiceover(reel, m["voiceover"])
        cover(reel, ROOT / "queue" / f"{rid}.jpg", m.get("game") or "", m.get("cover") or "")
        for tmp in (reel.with_suffix(".wav"), reel.with_suffix(".frame.jpg")):
            tmp.unlink(missing_ok=True)
        caption = with_credit(m["caption"], credit) if credit else m["caption"]
        new.append({"id": rid, "video": f"queue/{rid}.mp4", "cover": f"queue/{rid}.jpg", "caption": caption,
                    "source": url, "keywords": m.get("keywords") or []})
        print(f"  {rid}: {float(m['start']):.0f}-{float(m['end']):.0f}s '{m.get('cover', '')}'")
    src.unlink()

    # new links go before the queued Reels that haven't posted yet, so they publish next
    posted = {p["id"] for p in json.loads((ROOT / "state" / "posted.json").read_text())["posted"]}
    i = next((k for k, p in enumerate(manifest) if p["id"] not in posted), len(manifest))
    manifest[i:i] = new
    if os.environ.get("DRY_RUN") == "true":  # test: the Reels stay on the runner (uploaded as an artifact)
        print(json.dumps(new, indent=2, ensure_ascii=False))
        return
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with open(ROOT / "state" / "sources.txt", "a", encoding="utf-8") as f:
        f.write(url + "\n")
    git("add", "queue", "state/sources.txt")
    git("commit", "-q", "-m", f"Queue {len(new)} reels from {url}")
    for _ in range(5):  # post.yml commits state/posted.json meanwhile
        if subprocess.run(["git", "-C", str(ROOT), "pull", "--rebase", "-q"]).returncode == 0 and \
           subprocess.run(["git", "-C", str(ROOT), "push", "-q"]).returncode == 0:
            break
        time.sleep(10)
    else:
        raise SystemExit("push failed")
    print(f"queued {len(new)} reels")


def main():
    if sys.argv[1:] == ["--links"]:
        done = set((ROOT / "state" / "sources.txt").read_text().split()) if (ROOT / "state" / "sources.txt").exists() else set()
        for line in (ROOT / "links.txt").read_text(encoding="utf-8").splitlines():
            url, _, credit = line.strip().partition(" ")
            if url.startswith("http") and url not in done:
                clip(url, credit.strip())
    elif sys.argv[1:]:
        clip(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
