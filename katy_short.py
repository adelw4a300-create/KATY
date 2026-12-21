#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KATY — short video generator (free stack, KIE optional)
  Config : config.json (idea, script, scenes, voice, language, duration, mode, kie)
  TTS    : edge-tts (Microsoft neural voices, free)
  Images : pollinations.ai (free, no key) OR custom image_url per scene
  KIE    : OPTIONAL — only when kie.enabled AND kie.approved AND KIE_API_KEY set.
           Any KIE error / no credits -> falls back to free animated images, never stops.
  Video  : ffmpeg (Ken Burns + burned-in subtitles in the video language + progress bar)
Output: out/katy_short.mp4 — 9:16 up to 60s, 16:9 above 60s. No watermark.
"""
import asyncio, json, os, subprocess, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "Cairo.ttf")
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)
FPS = 30

CFG_PATH = os.path.join(HERE, "config.json")
DEFAULTS = {
    "enabled": False,
    "schedule_time": "08:00",
    "timezone": "Africa/Cairo",
    "mode": "cinematic",
    "language": "ar",
    "duration_sec": 50,
    "voice": "ar-EG-SalmaNeural",
    "voice_rate": "-8%",
    "title": "KATY",
    "intro_sub": "",
    "outro_sub": "",
    "idea": "",
    "script": "",
    "scenes": [],
    "description": "",
    "hashtags": "",
    "character": "",
    "kie": {},
}


def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CFG_PATH):
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


CFG = load_config()
LANG = (CFG.get("language") or "ar").lower()
IS_EN = LANG.startswith("en")
DURATION = int(CFG.get("duration_sec") or 50)
# aspect: <= 60s -> vertical 9:16, > 60s -> horizontal 16:9
if DURATION <= 60:
    W, H = 1080, 1920
else:
    W, H = 1920, 1080

VOICE = CFG.get("voice") or ("en-US-AriaNeural" if IS_EN else "ar-EG-SalmaNeural")
VOICE_RATE = CFG.get("voice_rate") or "-8%"
TITLE = CFG.get("title") or "KATY"
INTRO_SUB = CFG.get("intro_sub") or ("Short story" if IS_EN else "قصة قصيرة")
OUTRO_SUB = CFG.get("outro_sub") or ("One video every day" if IS_EN else "فيديو واحد كل يوم")
CHARACTER = (CFG.get("character") or "").strip()
if not CHARACTER:
    CHARACTER = ("same main character in every scene: a young Egyptian woman in her late twenties, "
                 "shoulder-length dark hair, plain light beige shirt, no glasses, consistent face and clothes"
                 if not IS_EN else
                 "same main character in every scene: a young woman in her late twenties, "
                 "shoulder-length dark hair, plain light beige shirt, consistent face and clothes")

SCENES = []
for s in CFG.get("scenes") or []:
    if not isinstance(s, dict):
        continue
    text = (s.get("text") or "").strip()
    if not text:
        continue
    SCENES.append({
        "text": text,
        "image_prompt": (s.get("image_prompt") or "").strip(),
        "image_url": (s.get("image_url") or "").strip(),
    })

if not SCENES:
    lines = [l.strip() for l in (CFG.get("script") or "").splitlines() if l.strip()]
    for l in lines:
        SCENES.append({"text": l, "image_prompt": "", "image_url": ""})

if not SCENES:
    print("ERROR: no scenes and no script in config.json", file=sys.stderr)
    sys.exit(1)

# --- remove exact duplicate scene texts (never repeat a sentence) ---
_seen = set()
_dedup = []
for _s in SCENES:
    _key = " ".join(_s["text"].split())
    if _key in _seen:
        continue
    _seen.add(_key)
    _dedup.append(_s)
SCENES = _dedup
if not SCENES:
    print("ERROR: all scenes were duplicates", file=sys.stderr)
    sys.exit(1)

INTRO = 2.2
OUTRO = 2.6
GAP = 0.35

# ---------------- KIE (optional) ----------------
KIE_TOOLS = {
    "seedance-2-mini": {"model": "bytedance/seedance-2-mini", "per_sec": {"480p": 3.8, "720p": 8.2}},
    "wan-3-0": {"model": "wan/3-0-video", "per_sec": {"480p": 8, "720p": 16, "1080p": 32}},
    "kling-3-0": {"model": "kling-3.0/video", "per_sec": {"720p": 15.1}},
    "veo-3-1-lite": {"model": "veo-3-1", "per_video": {"720p": 30, "1080p": 35}},
}
KIE_API = "https://api.kie.ai/api/v1"
KIE_KEY = (os.environ.get("KIE_API_KEY") or "").strip()
KIE_CFG = CFG.get("kie") or {}
KIE_ON = bool(KIE_CFG.get("enabled")) and bool(KIE_CFG.get("approved")) and bool(KIE_KEY)
KIE_REASON = ""
if KIE_CFG.get("enabled") and not KIE_CFG.get("approved"):
    KIE_REASON = "KIE mode is on but not approved (cost not confirmed) — using free animated images."
elif KIE_CFG.get("enabled") and not KIE_KEY:
    KIE_REASON = "KIE mode is on but no KIE_API_KEY is set — using free animated images."
KIE_TOOL = KIE_TOOLS.get(KIE_CFG.get("tool") or "seedance-2-mini", KIE_TOOLS["seedance-2-mini"])
KIE_QUALITY = KIE_CFG.get("quality") or "720p"
KIE_MAX_SCENES = int(KIE_CFG.get("max_scenes") or 0)
KIE_CAP = float(KIE_CFG.get("credit_cap") or 0)
KIE_TASKS_PATH = os.path.join(HERE, "kie_tasks.json")


def kie_headers():
    return {"Authorization": "Bearer " + KIE_KEY, "Content-Type": "application/json"}


def kie_http(method, path, body=None, timeout=60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(KIE_API + path, data=data, method=method,
                                 headers=kie_headers())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def kie_credits():
    try:
        r = kie_http("GET", "/chat/credit")
        return float(r.get("data"))
    except Exception as e:
        print("KIE credit check failed:", e, flush=True)
        return None


def kie_cost(seconds):
    if "per_video" in KIE_TOOL:
        return float(KIE_TOOL["per_video"].get(KIE_QUALITY, 30))
    return float(KIE_TOOL["per_sec"].get(KIE_QUALITY, 8)) * max(1, int(round(seconds)))


def load_kie_tasks():
    if os.path.exists(KIE_TASKS_PATH):
        try:
            return json.load(open(KIE_TASKS_PATH, encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_kie_tasks(t):
    json.dump(t, open(KIE_TASKS_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def kie_scene_clip(i, prompt, seconds, work):
    """Return path to a KIE-generated mp4 clip for scene i, or None (fallback)."""
    global KIE_REASON
    if not KIE_ON:
        return None
    if i >= KIE_MAX_SCENES:
        return None
    tasks = load_kie_tasks()
    key = f"scene_{i}"
    entry = tasks.get(key)
    clip = os.path.join(work, f"kie{i}.mp4")
    if entry and entry.get("status") == "done" and os.path.exists(clip) and os.path.getsize(clip) > 10000:
        return clip
    try:
        if not entry or not entry.get("taskId"):
            bal = kie_credits()
            cost = kie_cost(seconds)
            if bal is not None and bal < cost:
                KIE_REASON = f"KIE credits ({bal:.1f}) are below the scene cost ({cost:.1f}) — using free animated images."
                return None
            if KIE_CAP and cost > KIE_CAP:
                KIE_REASON = f"Scene cost ({cost:.1f}) exceeds the credit cap ({KIE_CAP:.1f}) — using free animated images."
                return None
            body = {
                "model": KIE_TOOL["model"],
                "input": {
                    "prompt": prompt,
                    "aspect_ratio": "9:16" if H > W else "16:9",
                    "duration": max(4, min(8, int(round(seconds)))),
                    "resolution": KIE_QUALITY,
                },
            }
            r = kie_http("POST", "/jobs/createTask", body)
            tid = (r.get("data") or {}).get("taskId")
            if not tid:
                KIE_REASON = f"KIE createTask returned no taskId: {r.get('msg')}"
                return None
            entry = {"taskId": tid, "status": "pending", "cost": cost, "created": time.time()}
            tasks[key] = entry
            save_kie_tasks(tasks)
            print(f"  KIE scene {i}: task {tid} created", flush=True)
        tid = entry["taskId"]
        # poll (resume if page/run was closed — never re-create the task)
        for _ in range(60):
            r = kie_http("GET", "/jobs/recordInfo?taskId=" + urllib.parse.quote(tid))
            d = r.get("data") or {}
            st = (d.get("state") or "").lower()
            if st in ("success", "succeeded", "completed"):
                url = d.get("resultJson") or ""
                try:
                    rj = json.loads(url) if isinstance(url, str) and url.strip().startswith("{") else {}
                    urls = rj.get("resultUrls") or []
                    url = urls[0] if urls else d.get("videoUrl") or ""
                except Exception:
                    url = d.get("videoUrl") or ""
                if not url:
                    KIE_REASON = "KIE task succeeded but returned no video URL — using free animated images."
                    return None
                req = urllib.request.Request(url, headers={"User-Agent": "KATY/1.0"})
                with urllib.request.urlopen(req, timeout=300) as resp:
                    open(clip, "wb").write(resp.read())
                entry["status"] = "done"
                save_kie_tasks(tasks)
                return clip
            if st in ("fail", "failed", "error"):
                KIE_REASON = f"KIE task failed: {d.get('failMsg') or d.get('msg') or st} — using free animated images."
                entry["status"] = "failed"
                save_kie_tasks(tasks)
                return None
            time.sleep(10)
        KIE_REASON = "KIE task timed out — using free animated images."
        return None
    except Exception as e:
        KIE_REASON = f"KIE error: {e} — using free animated images."
        print("  KIE fallback:", KIE_REASON, flush=True)
        return None


# ---------------- helpers ----------------
def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:], file=sys.stderr)
        raise SystemExit(f"cmd failed: {' '.join(cmd[:6])}")
    return r


def dur(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path])
    return float(r.stdout.strip())


async def tts_line(text, voice, path):
    import edge_tts
    c = edge_tts.Communicate(text, voice, rate=VOICE_RATE, boundary="WordBoundary")
    words = []
    with open(path, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append({"t": ch["offset"] / 1e7, "d": ch["duration"] / 1e7, "w": ch["text"]})
    return words


def download(url, path, attempts=3):
    last = None
    for k in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "KATY/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if len(data) > 2000 and data[:2] == b"\xff\xd8":
                open(path, "wb").write(data)
                return
            last = f"bad payload {len(data)}B"
        except Exception as e:
            last = str(e)
        print(f"  custom image retry {k+1}/{attempts} ({last})", flush=True)
        time.sleep(5)
    raise SystemExit(f"custom image download failed: {last}")


def fetch_image(prompt, path, seed, attempts=10):
    if os.path.exists(path) and os.path.getsize(path) > 200000:
        return
    q = urllib.parse.quote(prompt)
    url = (f"https://image.pollinations.ai/prompt/{q}"
           f"?width={W}&height={H}&nologo=true&seed={seed}")
    last = None
    for k in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "KATY/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if len(data) > 20000 and data[:2] == b"\xff\xd8":
                open(path, "wb").write(data)
                return
            last = f"bad payload {len(data)}B"
        except Exception as e:
            last = str(e)
        print(f"  image {seed}: retry {k+1}/{attempts} in 50s ({last})", flush=True)
        time.sleep(50)
    raise SystemExit(f"image fetch failed for seed {seed}: {last}")


def ass_time(t):
    h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(segments, path):
    sub_size = 74 if H > W else 62
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Cairo,{sub_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,5,3,2,70,70,{300 if H > W else 120},1
Style: Title,Cairo,{120 if H > W else 100},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,6,4,5,60,60,0,1
Style: Small,Cairo,46,&H00D8D8E8,&H00D8D8E8,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,2,2,60,60,120,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for s, e, txt in segments:
        txt = txt.replace("\n", "\\N")
        lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Sub,,0,0,0,,{{\\fad(180,180)}}{txt}")
    open(path, "w", encoding="utf-8").write(head + "\n".join(lines) + "\n")


def main():
    work = os.path.join(OUT, "work")
    os.makedirs(work, exist_ok=True)
    print(f"KATY build: lang={LANG} duration={DURATION}s size={W}x{H} scenes={len(SCENES)}", flush=True)

    audio_paths, img_paths, kie_clips = [], [], []
    for i, sc in enumerate(SCENES):
        ap = os.path.join(work, f"v{i}.mp3")
        if not os.path.exists(ap):
            asyncio.run(tts_line(sc["text"], VOICE, ap))
        audio_paths.append(ap)
        ip = os.path.join(work, f"img{i}.jpg")
        prompt = sc["image_prompt"] or "cinematic dark moody scene"
        if CHARACTER:
            prompt = prompt + ", " + CHARACTER
        if sc["image_url"]:
            if not (os.path.exists(ip) and os.path.getsize(ip) > 2000):
                download(sc["image_url"], ip)
        else:
            fetch_image(prompt, ip, seed=100 + i * 7)
        img_paths.append(ip)
        kc = kie_scene_clip(i, prompt, dur(ap), work)
        kie_clips.append(kc)
        print(f"scene {i}: audio {dur(ap):.2f}s img {os.path.getsize(ip)//1024}KB kie={'yes' if kc else 'no'}", flush=True)

    t = INTRO
    segs, scene_times = [], []
    for i, ap in enumerate(audio_paths):
        d = dur(ap)
        scene_times.append((t, t + d))
        segs.append((t, t + d, SCENES[i]["text"]))
        t += d + GAP
    total = t - GAP + OUTRO
    print(f"total duration: {total:.2f}s", flush=True)

    parts = []
    for i, ap in enumerate(audio_paths):
        parts.append(ap)
        if i < len(audio_paths) - 1:
            sil = os.path.join(work, f"gap{i}.mp3")
            if not os.path.exists(sil):
                run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                     "-t", str(GAP), "-q:a", "9", sil])
            parts.append(sil)
    lst = os.path.join(work, "audio.txt")
    open(lst, "w").write("".join(f"file '{p}'\n" for p in parts))
    voice_track = os.path.join(work, "voice.mp3")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
         "-c:a", "libmp3lame", "-q:a", "4", voice_track])

    ass = os.path.join(work, "subs.ass")
    build_ass(segs, ass)

    clips = []
    for i, ip in enumerate(img_paths):
        s, e = scene_times[i]
        d = e - s
        cp = os.path.join(work, f"clip{i}.mp4")
        if kie_clips[i]:
            # KIE clip: loop/trim to scene duration, scale to target
            run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", kie_clips[i], "-t", f"{d:.3f}",
                 "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p",
                 "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", cp])
        else:
            frames = max(1, int(round(d * FPS)))
            if i % 2 == 0:
                z = f"zoompan=z='min(zoom+0.0009,1.18)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS}"
            else:
                z = f"zoompan=z='if(lte(zoom,1.0),1.18,max(1.001,zoom-0.0009))':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS}"
            run(["ffmpeg", "-y", "-loop", "1", "-i", ip, "-t", f"{d:.3f}",
                 "-vf", f"scale={W*2}:{H*2}:force_original_aspect_ratio=increase,crop={W*2}:{H*2},{z},format=yuv420p",
                 "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", cp])
        clips.append(cp)

    def card(text, sub, path, d):
        def esc_dt(s):
            return (str(s).replace("\\", "\\\\").replace(":", "\\:")
                    .replace("'", "\u2019").replace("%", "\\%"))
        t_esc = esc_dt(text)
        s_esc = esc_dt(sub)
        # auto-fit title: shrink font until the text fits inside the frame width
        max_w = W - 120
        base = 150 if H > W else 120
        size = base
        # rough width estimate: ~0.55 * fontsize per char (Arabic ~0.5)
        while size > 40 and len(str(text)) * size * 0.55 > max_w:
            size -= 4
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x08080f:s={W}x{H}:d={d}:r={FPS}",
             "-vf", f"drawtext=fontfile={FONT}:text='{t_esc}':fontcolor=white:fontsize={size}:"
                    f"x=(w-text_w)/2:y=(h/2)-120:alpha='if(lt(t,0.6),t/0.6,1)',"
                    f"drawtext=fontfile={FONT}:text='{s_esc}':fontcolor=0x9a9ab0:fontsize=52:"
                    f"x=(w-text_w)/2:y=(h/2)+90:alpha='if(lt(t,0.9),t/0.9,1)'",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", path])

    intro = os.path.join(work, "intro.mp4")
    outro = os.path.join(work, "outro.mp4")
    card(TITLE, INTRO_SUB, intro, INTRO)
    card(TITLE, OUTRO_SUB, outro, OUTRO)

    vlst = os.path.join(work, "video.txt")
    open(vlst, "w").write("".join(f"file '{p}'\n" for p in [intro] + clips + [outro]))
    silent = os.path.join(work, "silent.mp4")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", vlst,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", silent])

    final = os.path.join(OUT, "katy_short.mp4")
    vf = (f"ass={ass}:fontsdir={os.path.join(HERE,'fonts')},"
          f"drawbox=x=0:y=0:w='iw*t/{total:.3f}':h=10:color=0xff3d7f@0.95:t=fill")
    run(["ffmpeg", "-y", "-i", silent, "-i", voice_track,
         "-filter_complex", f"[0:v]{vf}[v];[1:a]apad,atrim=0:{total:.3f},volume=1.0[a]",
         "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", final])

    meta = {
        "file": "shorts/katy_short.mp4",
        "duration_sec": round(dur(final), 2),
        "size_bytes": os.path.getsize(final),
        "width": W, "height": H, "fps": FPS,
        "language": LANG, "mode": CFG.get("mode"),
        "title": TITLE,
        "description": CFG.get("description") or "",
        "hashtags": CFG.get("hashtags") or "",
        "kie_used": sum(1 for c in kie_clips if c),
        "kie_note": KIE_REASON,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    json.dump(meta, open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("DONE:", final, f"{os.path.getsize(final)/1e6:.1f} MB", f"{dur(final):.2f}s", flush=True)


if __name__ == "__main__":
    main()