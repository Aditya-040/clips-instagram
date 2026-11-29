"""Images + voiceover -> narrated video with slow zooms and captions, on a GitHub runner.

    python scripts/story.py <google-drive-folder-link | local folder>   # -> drafts/<id>.mp4 .jpg .json
    python scripts/story.py --publish <id|latest>                       # draft -> front of queue/

The folder holds the images, one audio file and optionally script.txt (the narration's exact text).
Whisper times the words, Gemini picks the image and caption text for each phrase and writes the post
caption. Up to 3 minutes renders vertical 1080x1920, longer renders 1920x1080.
Env: GEMINI_API_KEY; optional GEMINI_MODEL, FFMPEG.
"""
import base64
import io
import json
import os
import pathlib
import subprocess
import sys

from clip import MODEL, ROOT, WORK, gemini, git

FFMPEG = os.environ.get("FFMPEG") or "ffmpeg"
FPS, FADE = 30, 0.25
IMAGES, AUDIO = (".png", ".jpg", ".jpeg", ".webp"), (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".mp4")
FONTS = "/usr/share/fonts/truetype/noto/"

PROMPT = """You are editing a narrated story video from the numbered images and the timed narration phrases below.
Return JSON: {{"phrases": [{{"image": n, "x": f, "caption": "..."}}, ...], "title": "...", "description": "...",
"keywords": [...]}}
"phrases": exactly {n} entries, one per narration phrase, in order.
  "image": the number of the image that best shows what that phrase says. Follow the story; use as many
    different images as fit, and repeat one only when nothing else fits. The image must show the person
    or event that phrase names. The first phrase gets the most striking image (it is the hook).
  "x": horizontal position of that image's main subject, 0 = left edge, 0.5 = centre, 1 = right edge.
  "caption": that phrase's words in the narration's language and script. The phrase text below is rough
    speech recognition full of spelling mistakes: do NOT copy it. Listen to the attached audio{script} and
    write every word in correct, dictionary-standard spelling, names of people and deities included. Keep
    each phrase's own words (don't move words between phrases), no additions, no emojis.
"title": a scroll-stopping title in the narration's language, 1-2 emojis, under 80 characters.
"description": in the narration's language: 2-3 short lines about the story, a comment call to action, a
  line saying the visuals are AI-made, then 8-10 hashtags on one line.
"keywords": 10-12 search phrases for this story, no "#".
{extra}
Narration phrases:
{phrases}"""


def phrases_of(audio):
    """Whisper word times grouped into short caption phrases: [(start, text)], and the audio length."""
    from faster_whisper import WhisperModel
    segments, info = WhisperModel("small", device="cpu", compute_type="int8").transcribe(
        str(audio), word_timestamps=True)
    out, words, last = [], [], 0.0
    for w in (w for s in segments for w in s.words):
        if words and (w.start - last > 0.25 or len(words) >= 6 or words[-1][1].rstrip()[-1:] in ".!?।"):
            out.append((words[0][0], "".join(t for _, t in words).strip()))
            words = []
        words.append((w.start, w.word))
        last = w.end
    if words:
        out.append((words[0][0], "".join(t for _, t in words).strip()))
    if not out:
        raise SystemExit("no speech found in the audio")
    return out, info.duration


def plan(images, audio, phrases, script):
    from PIL import Image
    parts = []
    for i, f in enumerate(images):
        buf = io.BytesIO()
        im = Image.open(f).convert("RGB")
        im.thumbnail((640, 640))
        im.save(buf, "JPEG", quality=80)
        parts += [{"text": f"Image {i}:"},
                  {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}]
    text = PROMPT.format(n=len(phrases), script=" and follow the exact script below" if script else "",
                         extra=f"Exact script:\n{script}\n" if script else "",
                         phrases="\n".join(f"{i}. [{t:.2f}s] {p}" for i, (t, p) in enumerate(phrases, 1)))
    small = WORK / "voice.mp3"  # the narration itself, so Gemini hears what Whisper misspelled
    small.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(audio), "-vn", "-ac", "1", "-b:a", "48k", str(small)], check=True)
    parts += [{"text": "Narration audio:"},
              {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(small.read_bytes()).decode()}}]
    out = gemini(os.environ.get("STORY_MODEL") or MODEL, parts + [{"text": text}],
                 {"responseMimeType": "application/json"})
    out = json.loads(out[0]["text"])
    if len(out["phrases"]) != len(phrases):
        raise SystemExit(f"Gemini returned {len(out['phrases'])} entries for {len(phrases)} phrases; run again")
    return out


def render(images, audio, phrases, picks, length, out, thumb):
    from PIL import Image, ImageDraw, ImageFont, features
    assert features.check("raqm"), "Hindi captions need libraqm/fribidi"
    W, H = (1080, 1920) if length <= 180 else (1920, 1080)
    end = length + 0.3
    shots = []  # consecutive phrases on the same image are one shot: [start, image index, x]
    caps = []
    for k, ((t, heard), p) in enumerate(zip(phrases, picks)):
        t = 0.0 if k == 0 else t
        i = min(max(int(p.get("image", 0)), 0), len(images) - 1)
        if not shots or shots[-1][1] != i:
            shots.append([t, i, min(max(float(p.get("x", 0.5)), 0.0), 1.0)])
        text = str(p.get("caption") or heard).strip()
        size = 90 if H > W else 64
        name = "NotoSansDevanagari-Bold.ttf" if any("ऀ" <= c <= "ॿ" for c in text) else "NotoSans-Bold.ttf"
        font = ImageFont.truetype(FONTS + name, size, layout_engine=ImageFont.Layout.RAQM)
        lines = [""]
        for word in text.split():
            trial = f"{lines[-1]} {word}".strip()
            if lines[-1] and font.getlength(trial) > W * 0.82:
                lines.append(word)
            else:
                lines[-1] = trial
        layer = Image.new("RGBA", (W, H))
        ImageDraw.Draw(layer).multiline_text(
            (W / 2, H * (0.72 if H > W else 0.84)), "\n".join(lines), font=font, anchor="mm", align="center",
            spacing=24, fill="#FFD400" if k in (0, len(phrases) - 1) else "white",
            stroke_width=size // 10, stroke_fill="black")
        box = layer.getbbox()
        if box:
            caps.append((t, layer.crop(box), box[:2]))
    pictures = {i: Image.open(images[i]).convert("RGB") for _, i, _ in shots}

    def frame(s, t):
        t0, i, x = shots[s]
        t1 = shots[s + 1][0] if s + 1 < len(shots) else end
        p = min(max((t - t0) / (t1 - t0 + FADE), 0), 1)
        z = 1.04 + 0.16 * (p if s % 2 == 0 else 1 - p)  # alternate zoom in / zoom out
        im = pictures[i]
        sw, sh = im.size
        base = min(sh, sw * H / W)  # tallest W:H box that fits
        h, w = base / z, base / z * W / H
        # subject-centred crop; a wide picture also drifts sideways around the subject
        cx = sw * x + (sw - w) * 0.12 * (p - 0.5) * (-1 if s % 2 else 1)
        cx = min(max(cx, w / 2), sw - w / 2)
        top = (sh - h) * (0.25 if H > W else 0.5)  # keep heads in frame
        return im.resize((W, H), Image.BICUBIC, box=(cx - w / 2, top, cx + w / 2, top + h))

    rate = min(4000, int(85 * 8192 / end))  # kbit/s: the file must stay under GitHub's 100 MB
    ff = subprocess.Popen(
        [FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-i", str(audio), "-map", "0:v", "-map", "1:a", "-af", "loudnorm=I=-14:TP=-1.5",
         "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-maxrate", f"{rate}k", "-bufsize", f"{rate * 2}k",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-b:a", "160k", "-movflags", "+faststart", str(out)],
        stdin=subprocess.PIPE)
    s = c = 0
    for n in range(int(end * FPS)):
        t = n / FPS
        while s + 1 < len(shots) and shots[s + 1][0] <= t:
            s += 1
        while c + 1 < len(caps) and caps[c + 1][0] <= t:
            c += 1
        f = frame(s, t)
        if s and t - shots[s][0] < FADE:
            f = Image.blend(frame(s - 1, t), f, (t - shots[s][0]) / FADE)
        if caps:
            f.paste(caps[c][1], caps[c][2], caps[c][1])
        if n == FPS:
            f.save(thumb, quality=92)
        ff.stdin.write(f.tobytes())
    ff.stdin.close()
    if ff.wait():
        raise SystemExit("ffmpeg failed")
    return len(shots), H > W


def next_id():
    ids = [0]
    for f in ("queue/manifest.json", "state/posted.json"):
        data = json.loads((ROOT / f).read_text(encoding="utf-8"))
        ids += [int(p["id"][1:]) for p in (data["posted"] if isinstance(data, dict) else data)]
    ids += [int(p.stem[1:]) for p in (ROOT / "drafts").glob("r*.json")]
    return f"r{max(ids) + 1:03d}"


def natural(path):
    import re
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", path.name)]


def make(source):
    if source.startswith("http"):
        folder = WORK / "story"
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(["gdown", "--folder", source, "-O", str(folder)], check=True)
    else:
        folder = pathlib.Path(source)
    files = sorted((p for p in folder.rglob("*") if p.is_file()), key=natural)
    images = [p for p in files if p.suffix.lower() in IMAGES]
    audio = [p for p in files if p.suffix.lower() in AUDIO]
    scripts = [p for p in files if p.suffix.lower() == ".txt"]
    if not images or len(audio) != 1:
        raise SystemExit(f"the folder needs images and exactly one audio file; found {len(images)} images, "
                         f"{len(audio)} audio files")
    print(f"{len(images)} images, voice {audio[0].name}")
    phrases, length = phrases_of(audio[0])
    print(f"{length:.0f}s of narration in {len(phrases)} phrases; asking Gemini to storyboard")
    board = plan(images, audio[0], phrases, scripts[0].read_text(encoding="utf-8-sig") if scripts else "")
    drafts = ROOT / "drafts"
    drafts.mkdir(exist_ok=True)
    rid = next_id()
    shots, short = render(images, audio[0], phrases, board["phrases"], length,
                          drafts / f"{rid}.mp4", drafts / f"{rid}.jpg")
    caption = f"{board['title'].strip()}\n\n{board['description'].strip()}"
    entry = {"id": rid, "video": f"queue/{rid}.mp4", "cover": f"queue/{rid}.jpg", "caption": caption,
             "source": "own AI story", "keywords": board.get("keywords") or [], "category": "27",
             "synthetic": True, "short": short}
    (drafts / f"{rid}.json").write_text(json.dumps(entry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"draft {rid}: {shots} shots\n\n{caption}\n")
    return rid


def publish(rid):
    """Move a draft to the front of the unposted queue."""
    drafts = ROOT / "drafts"
    if rid == "latest":
        rid = max((p.stem for p in drafts.glob("r*.json")), key=lambda s: int(s[1:]), default="")
    if rid[1:].isdigit() and (ROOT / "queue" / f"{rid}.mp4").is_file():
        return print(f"{rid} is already queued")  # a post that failed: run publish with its id again
    if not (drafts / f"{rid}.json").is_file() or not rid[1:].isdigit():
        raise SystemExit(f"no draft '{rid}'")
    entry = json.loads((drafts / f"{rid}.json").read_text(encoding="utf-8"))
    for ext in ("mp4", "jpg"):
        (drafts / f"{rid}.{ext}").replace(ROOT / "queue" / f"{rid}.{ext}")
    (drafts / f"{rid}.json").unlink()
    path = ROOT / "queue" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    posted = {p["id"] for p in json.loads((ROOT / "state" / "posted.json").read_text())["posted"]}
    i = next((k for k, p in enumerate(manifest) if p["id"] not in posted), len(manifest))
    manifest.insert(i, entry)
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{rid} is next in the queue")


def push(message):
    git("add", "-A", "queue", *(["drafts"] if (ROOT / "drafts").exists() else []))
    if subprocess.run(["git", "-C", str(ROOT), "diff", "--cached", "--quiet"]).returncode:
        git("commit", "-q", "-m", message)
    git("pull", "--rebase", "-q")
    git("push", "-q")


def main():
    args = sys.argv[1:]
    if args[:1] == ["--publish"] and len(args) == 2:
        publish(args[1])
        push(f"Queue story {args[1]}")
    elif len(args) == 1:
        rid = make(args[0])
        if os.environ.get("GITHUB_ACTIONS"):
            push(f"Story draft {rid}")
            url = f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}/main/drafts/{rid}.mp4"
            print(f"::notice title=Draft {rid} ready::{url}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
