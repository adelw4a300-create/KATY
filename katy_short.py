#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KATY — short video generator (free stack, KIE optional)
  Config : config.json (idea, auto_generate, voice, language, duration_sec, mode, kie)
  Story  : Free AI story writer (text.pollinations.ai, no key) -> cohesive, zero-repeat scenes
  TTS    : edge-tts (Microsoft neural voices, free — default ar-EG-SalmaNeural at natural speed)
  Images : pollinations.ai (free, no key, same as RITA) OR custom image_url per scene
  KIE    : OPTIONAL — only when kie.enabled AND kie.approved AND KIE_API_KEY set.
           Any KIE error / no credits -> falls back to free animated images, never stops.
  Video  : ffmpeg (Ken Burns + burned-in subtitles + progress bar)
Output: out/katy_short.mp4 — 9:16 up to 60s, 16:9 above 60s. No watermark.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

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
    "voice_rate": "+0%",
    "auto_generate": True,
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

INTRO = 1.6
OUTRO = 1.8
GAP = 0.25


def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CFG_PATH):
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


CFG = load_config()
LANG = (CFG.get("language") or "ar").lower()
IS_EN = LANG.startswith("en")
DURATION = max(20, int(CFG.get("duration_sec") or 50))
MODE = (CFG.get("mode") or "cinematic").lower()
# aspect: <= 60s -> vertical 9:16, > 60s -> horizontal 16:9
if DURATION <= 60:
    W, H = 1080, 1920
else:
    W, H = 1920, 1080

# Natural female Egyptian voice by default for Arabic, natural female voice for English
VOICE = (CFG.get("voice") or "").strip() or ("en-US-AriaNeural" if IS_EN else "ar-EG-SalmaNeural")
if IS_EN and VOICE.startswith("ar-"):
    VOICE = "en-US-AriaNeural"
elif not IS_EN and VOICE.startswith("en-"):
    VOICE = "ar-EG-SalmaNeural"

VOICE_RATE = (CFG.get("voice_rate") or "+0%").strip()
IDEA = (CFG.get("idea") or "").strip()
TITLE = (CFG.get("title") or "").strip() or "KATY"
DESCRIPTION = (CFG.get("description") or "").strip()
HASHTAGS = (CFG.get("hashtags") or "").strip()
CHARACTER = (CFG.get("character") or "").strip()
AUTO_GEN = bool(CFG.get("auto_generate", True))

INTRO_SUB = (CFG.get("intro_sub") or "").strip() or ("Short story" if IS_EN else "قصة قصيرة")
OUTRO_SUB = (CFG.get("outro_sub") or "").strip() or ("KATY" if IS_EN else "فيديو جديد كل يوم")

# ---------------- Text normalization & anti-repetition ----------------
_AR_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_PUNCT = re.compile(r"[^\u0600-\u06FFa-zA-Z0-9\s]")


def normalize_text(s):
    s = (s or "").strip().lower()
    s = _AR_DIACRITICS.sub("", s)
    s = re.sub(r"[إأآا]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه")
    s = _PUNCT.sub(" ", s)
    return " ".join(s.split())


def clean_for_tts(s):
    s = (s or "").strip()
    # Replace decorative quotes/brackets that cause awkward TTS pauses
    s = s.replace("«", "").replace("»", "").replace('"', "").replace("“", "").replace("”", "")
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _word_set(s):
    return {w for w in normalize_text(s).split() if len(w) > 1}


def is_similar(a, b, threshold=0.72):
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return True
    if na == nb or na in nb or nb in na:
        return True
    wa, wb = _word_set(a), _word_set(b)
    if not wa or not wb:
        return False
    inter = len(wa & wb)
    union = len(wa | wb)
    return (inter / union) >= threshold


def dedupe_scenes(scenes):
    """Remove exact, normalized, and near-duplicate scenes so narration never repeats."""
    out = []
    for sc in scenes:
        text = clean_for_tts(sc.get("text") or "")
        if len(text) < 4:
            continue
        if any(is_similar(text, prev["text"]) for prev in out):
            print(f"  skip duplicate scene: {text[:60]}", flush=True)
            continue
        out.append({
            "text": text,
            "image_prompt": (sc.get("image_prompt") or "").strip(),
            "image_url": (sc.get("image_url") or "").strip(),
        })
    return out


def is_old_filler_script(scenes):
    """Detect the legacy hardcoded 'Salma' filler template so we always replace it."""
    joined = " ".join((s.get("text") or "") for s in scenes)
    markers = [
        "اللي حصل بدأ كده:",
        "سلمى كانت موجودة في المكان، وشافت ده بعينها",
        "سلمى سكتت، وقررت تراقب لوحدها",
        "سلمى عرفت إن اللي شافته كان حقيقي",
        "It started like this:",
        "Salma was there and saw it happen with her own eyes",
        "Salma stayed quiet and decided to watch alone",
    ]
    return any(m in joined for m in markers)


# ---------------- Free AI Story Generator (no API key needed) ----------------
def target_scene_count(duration_sec):
    return max(3, min(18, round(duration_sec / 8.5)))


def target_word_budget(duration_sec, n_scenes):
    speech = max(10.0, duration_sec - INTRO - OUTRO - max(0, n_scenes - 1) * GAP)
    wps = 2.55 if IS_EN else 2.20
    total = max(24, int(round(speech * wps)))
    per_scene = max(7, int(round(total / n_scenes)))
    return total, per_scene


def _extract_json_obj(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    # Strip markdown code fences if present
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # Fallback: find first {...} block
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(raw[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _build_story_prompt(idea, n_scenes, total_words, per_scene):
    style_note = (
        "dialogue-driven mystery/story with crisp back-and-forth energy"
        if MODE == "dialogue"
        else "cinematic suspenseful storytelling with strong atmosphere and momentum"
    )
    if IS_EN:
        lang_rules = (
            "Write ALL narration (`text`), `title`, `description`, and `hashtags` in natural, "
            "vivid, spoken English (no robotic phrasing, no generic filler)."
        )
    else:
        lang_rules = (
            "اكتب كل جمل السرد (`text`) والعنوان (`title`) والوصف (`description`) والهاشتاجات (`hashtags`) "
            "بالعامية المصرية الطبيعية السلسة كأن بنت مصرية بتحكي قصة مشوّقة لصاحبتها (بلاش فصحى ناشفة وبلاش كلام روبوتي أو حشو عام). "
            "استخدم علامات ترقيم طبيعية (فاصلة، نقطة، علامة استفهام) عشان الصوت يطلع طبيعي."
        )

    return f"""You are an expert short-form video scriptwriter.
Write a cohesive, gripping, professional story based STRICTLY on this idea:
"{idea}"

Style: {style_note}.
Target video length: {DURATION} seconds.
Exact number of scenes: {n_scenes}.
Target total narration words: about {total_words} words (~{per_scene} words per scene).

Strict rules:
1. {lang_rules}
2. Every scene MUST directly continue the story from the previous scene: Hook -> Escalation -> Turning Point -> Climax -> Satisfying Ending.
3. ZERO repetition: NEVER repeat a sentence, idea, or wording across scenes. Every scene must add a NEW concrete event directly tied to the user's idea.
4. ZERO generic filler: Stay 100% specific to the idea above. Never invent unrelated templates (no generic "a girl named Salma watched quietly" clichés).
5. Every `text` must be a complete, natural spoken sentence (never cut off mid-sentence).
6. For each scene, write `image_prompt` in English: cinematic, specific to that exact scene's action, moody lighting, consistent main character, no text/watermarks inside the image.
7. Provide `character` in English describing the main character consistently across all scenes.

Return ONLY valid JSON (no markdown fences, no extra explanation) with this exact structure:
{{
  "title": "short catchy title",
  "description": "1-2 sentence description",
  "hashtags": "#tag1 #tag2 #tag3 #KATY",
  "character": "English visual description of main character",
  "scenes": [
    {{"text": "spoken narration for scene 1", "image_prompt": "cinematic English prompt for scene 1"}}
  ]
}}"""


def _validate_story(obj, min_scenes=3):
    if not isinstance(obj, dict):
        return None
    raw_scenes = obj.get("scenes") or []
    if not isinstance(raw_scenes, list) or len(raw_scenes) < min_scenes:
        return None
    scenes = dedupe_scenes([s for s in raw_scenes if isinstance(s, dict)])
    if len(scenes) < min_scenes:
        return None
    if is_old_filler_script(scenes):
        return None
    # Make sure every scene has a non-empty image prompt
    for i, sc in enumerate(scenes):
        if not sc["image_prompt"]:
            sc["image_prompt"] = f"cinematic moody scene {i+1}, film still, dramatic lighting, no text"
    return {
        "title": (obj.get("title") or "").strip(),
        "description": (obj.get("description") or "").strip(),
        "hashtags": (obj.get("hashtags") or "").strip(),
        "character": (obj.get("character") or "").strip(),
        "scenes": scenes,
    }


def _call_pollinations_post(prompt, model="openai"):
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You return only valid JSON matching the requested schema. No commentary."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.75,
        "jsonMode": True,
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        "https://text.pollinations.ai/openai",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "KATY/2.0"},
    )
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if isinstance(parsed, dict) and "choices" in parsed:
        return parsed["choices"][0]["message"]["content"]
    return raw


def _call_pollinations_get(prompt):
    q = urllib.parse.quote(prompt)
    url = f"https://text.pollinations.ai/{q}?json=true"
    req = urllib.request.Request(url, headers={"User-Agent": "KATY/2.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read().decode("utf-8", errors="replace")


def generate_story_from_idea(idea):
    n_scenes = target_scene_count(DURATION)
    total_words, per_scene = target_word_budget(DURATION, n_scenes)
    prompt = _build_story_prompt(idea, n_scenes, total_words, per_scene)
    print(f"Generating cohesive story from idea (lang={LANG}, target={DURATION}s, scenes={n_scenes}, ~{total_words} words)...", flush=True)

    attempts = [
        ("POST openai", lambda: _call_pollinations_post(prompt, "openai")),
        ("POST openai-large", lambda: _call_pollinations_post(prompt, "openai-large")),
        ("POST mistral", lambda: _call_pollinations_post(prompt, "mistral")),
        ("GET default", lambda: _call_pollinations_get(prompt)),
        ("POST openai retry", lambda: _call_pollinations_post(prompt, "openai")),
    ]
    for label, fn in attempts:
        try:
            raw = fn()
            obj = _extract_json_obj(raw)
            story = _validate_story(obj, min_scenes=max(3, n_scenes - 2))
            if story:
                # Cap at n_scenes if model returned extra scenes
                story["scenes"] = story["scenes"][:n_scenes]
                print(f"  Story generated via {label}: {len(story['scenes'])} cohesive scenes", flush=True)
                return story
            print(f"  {label}: invalid/short/repetitive JSON response, retrying...", flush=True)
        except Exception as e:
            print(f"  {label} failed: {e}", flush=True)
        time.sleep(4)
    return None


def prepare_story():
    global TITLE, DESCRIPTION, HASHTAGS, CHARACTER, INTRO_SUB

    existing_scenes = []
    for s in CFG.get("scenes") or []:
        if isinstance(s, dict) and (s.get("text") or "").strip():
            existing_scenes.append({
                "text": (s.get("text") or "").strip(),
                "image_prompt": (s.get("image_prompt") or "").strip(),
                "image_url": (s.get("image_url") or "").strip(),
            })

    if not existing_scenes and (CFG.get("script") or "").strip():
        for line in (CFG.get("script") or "").splitlines():
            line = line.strip()
            if line:
                existing_scenes.append({"text": line, "image_prompt": "", "image_url": ""})

    has_valid_existing = bool(existing_scenes) and not is_old_filler_script(existing_scenes)
    should_generate = bool(IDEA) and (AUTO_GEN or not has_valid_existing)

    if should_generate:
        story = generate_story_from_idea(IDEA)
        if story:
            scenes = story["scenes"]
            if story["title"]:
                TITLE = story["title"]
            if story["description"]:
                DESCRIPTION = story["description"]
            if story["hashtags"]:
                HASHTAGS = story["hashtags"]
            if story["character"] and not CHARACTER:
                CHARACTER = story["character"]
            INTRO_SUB = (
                f"Short story · {DURATION}s" if IS_EN else f"قصة قصيرة · {DURATION} ثانية"
            )
            return scenes
        if has_valid_existing:
            print("WARNING: AI story generation failed; using existing non-filler scenes from config.json.", flush=True)
        else:
            print("ERROR: Could not generate a cohesive story from the idea right now. Please try again in a minute.", file=sys.stderr)
            sys.exit(1)

    scenes = dedupe_scenes(existing_scenes)
    if not scenes:
        print("ERROR: No idea and no scenes in config.json", file=sys.stderr)
        sys.exit(1)
    if not CHARACTER:
        CHARACTER = (
            "consistent main character in every scene, natural clothing, same face and appearance"
        )
    if not DESCRIPTION:
        DESCRIPTION = IDEA or TITLE
    if not HASHTAGS:
        HASHTAGS = "#story #mystery #shorts #KATY" if IS_EN else "#قصة #غموض #شورت #KATY"
    return scenes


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
    KIE_REASON = "KIE غير مفعّل (لم تتم الموافقة على التكلفة) — تم استخدام الصور المتحركة المجانية."
elif KIE_CFG.get("enabled") and not KIE_KEY:
    KIE_REASON = "لا يوجد مفتاح KIE — تم استخدام الصور المتحركة المجانية."
KIE_TOOL = KIE_TOOLS.get(KIE_CFG.get("tool") or "seedance-2-mini", KIE_TOOLS["seedance-2-mini"])
KIE_QUALITY = KIE_CFG.get("quality") or "720p"
KIE_MAX_SCENES = int(KIE_CFG.get("max_scenes") or 0)
KIE_CAP = float(KIE_CFG.get("credit_cap") or 0)
KIE_TASKS_PATH = os.path.join(HERE, "kie_tasks.json")


def kie_headers():
    return {"Authorization": "Bearer " + KIE_KEY, "Content-Type": "application/json"}


def kie_http(method, path, body=None, timeout=60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(KIE_API + path, data=data, method=method, headers=kie_headers())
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
    if not KIE_ON or i >= KIE_MAX_SCENES:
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
                KIE_REASON = f"رصيد KIE غير كافٍ ({bal:.1f}) — تم استخدام الصور المتحركة المجانية."
                return None
            if KIE_CAP and cost > KIE_CAP:
                KIE_REASON = f"التكلفة ({cost:.1f}) أعلى من السقف ({KIE_CAP:.1f}) — تم استخدام الصور المتحركة المجانية."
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
                KIE_REASON = f"KIE لم يرجّع رقم مهمة: {r.get('msg')}"
                return None
            entry = {"taskId": tid, "status": "pending", "cost": cost, "created": time.time()}
            tasks[key] = entry
            save_kie_tasks(tasks)
            print(f"  KIE scene {i}: task {tid} created", flush=True)
        tid = entry["taskId"]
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
                    KIE_REASON = "مهمة KIE نجحت بدون رابط فيديو — تم استخدام الصور المتحركة المجانية."
                    return None
                req = urllib.request.Request(url, headers={"User-Agent": "KATY/2.0"})
                with urllib.request.urlopen(req, timeout=300) as resp:
                    open(clip, "wb").write(resp.read())
                entry["status"] = "done"
                save_kie_tasks(tasks)
                return clip
            if st in ("fail", "failed", "error"):
                KIE_REASON = f"فشلت مهمة KIE — تم استخدام الصور المتحركة المجانية."
                entry["status"] = "failed"
                save_kie_tasks(tasks)
                return None
            time.sleep(10)
        KIE_REASON = "انتهى وقت انتظار KIE — تم استخدام الصور المتحركة المجانية."
        return None
    except Exception as e:
        KIE_REASON = f"خطأ في KIE ({e}) — تم استخدام الصور المتحركة المجانية."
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
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(r.stdout.strip())


async def tts_line(text, voice, path):
    import edge_tts
    c = edge_tts.Communicate(text, voice, rate=VOICE_RATE, boundary="WordBoundary")
    with open(path, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])


def download(url, path, attempts=3):
    last = None
    for k in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "KATY/2.0"})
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


def fetch_image(prompt, path, seed, attempts=6):
    q = urllib.parse.quote(prompt)
    url = f"https://image.pollinations.ai/prompt/{q}?width={W}&height={H}&nologo=true&seed={seed}"
    last = None
    for k in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "KATY/2.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if len(data) > 20000 and data[:2] == b"\xff\xd8":
                open(path, "wb").write(data)
                return
            last = f"bad payload {len(data)}B"
        except Exception as e:
            last = str(e)
        wait = 15 if k < 3 else 30
        print(f"  image {seed}: retry {k+1}/{attempts} in {wait}s ({last})", flush=True)
        time.sleep(wait)
    raise SystemExit(f"image fetch failed for seed {seed}: {last}")


def ass_time(t):
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(segments, path):
    sub_size = 70 if H > W else 58
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Cairo,{sub_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,5,3,2,70,70,{300 if H > W else 110},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for s, e, txt in segments:
        txt = txt.replace("\n", "\\N")
        lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Sub,,0,0,0,,{{\\fad(160,160)}}{txt}")
    open(path, "w", encoding="utf-8").write(head + "\n".join(lines) + "\n")


def main():
    work = os.path.join(OUT, "work")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work, exist_ok=True)

    scenes = prepare_story()
    print(f"KATY build: lang={LANG} target={DURATION}s size={W}x{H} voice={VOICE} rate={VOICE_RATE} scenes={len(scenes)}", flush=True)

    audio_paths, img_paths, kie_clips = [], [], []
    base_seed = int(time.time()) % 100000
    for i, sc in enumerate(scenes):
        print(f"  scene {i+1}/{len(scenes)}: {sc['text']}", flush=True)
        ap = os.path.join(work, f"v{i}.mp3")
        asyncio.run(tts_line(sc["text"], VOICE, ap))
        audio_paths.append(ap)

        ip = os.path.join(work, f"img{i}.jpg")
        prompt = sc["image_prompt"] or "cinematic dark moody scene, film still, no text"
        if CHARACTER:
            prompt = f"{prompt}, {CHARACTER}"
        if sc["image_url"]:
            download(sc["image_url"], ip)
        else:
            fetch_image(prompt, ip, seed=base_seed + i * 17)
        img_paths.append(ip)

        kc = kie_scene_clip(i, prompt, dur(ap), work)
        kie_clips.append(kc)
        print(f"    audio={dur(ap):.2f}s img={os.path.getsize(ip)//1024}KB kie={'yes' if kc else 'no'}", flush=True)

    # Calculate natural durations and tighten gently if over requested duration
    raw_durs = [dur(ap) for ap in audio_paths]
    raw_total = INTRO + sum(raw_durs) + max(0, len(raw_durs) - 1) * GAP + OUTRO
    tempo = 1.0
    if raw_total > DURATION * 1.10:
        target_speech = max(6.0, DURATION - INTRO - OUTRO - max(0, len(raw_durs) - 1) * GAP)
        tempo = min(1.20, max(1.0, sum(raw_durs) / target_speech))
        print(f"Adjusting tempo to {tempo:.2f}x so duration matches target {DURATION}s (was {raw_total:.1f}s)", flush=True)

    adj_paths = []
    for i, ap in enumerate(audio_paths):
        if tempo > 1.01:
            adj = os.path.join(work, f"va{i}.mp3")
            run(["ffmpeg", "-y", "-i", ap, "-filter:a", f"atempo={tempo:.4f}",
                 "-c:a", "libmp3lame", "-q:a", "4", adj])
            adj_paths.append(adj)
        else:
            adj_paths.append(ap)

    t = INTRO
    segs, scene_times = [], []
    for i, ap in enumerate(adj_paths):
        d = dur(ap)
        scene_times.append((t, t + d))
        segs.append((t, t + d, scenes[i]["text"]))
        t += d + GAP
    total = t - GAP + OUTRO
    print(f"final planned duration: {total:.2f}s (requested {DURATION}s)", flush=True)

    parts = []
    for i, ap in enumerate(adj_paths):
        parts.append(ap)
        if i < len(adj_paths) - 1:
            sil = os.path.join(work, f"gap{i}.mp3")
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
            run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", kie_clips[i], "-t", f"{d:.3f}",
                 "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p",
                 "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", cp])
        else:
            frames = max(1, int(round(d * FPS)))
            if i % 2 == 0:
                z = f"zoompan=z='min(zoom+0.0009,1.16)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS}"
            else:
                z = f"zoompan=z='if(lte(zoom,1.0),1.16,max(1.001,zoom-0.0009))':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS}"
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
        max_w = W - 120
        base = 128 if H > W else 108
        size = base
        while size > 40 and len(str(text)) * size * 0.55 > max_w:
            size -= 4
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x08080f:s={W}x{H}:d={d}:r={FPS}",
             "-vf", f"drawtext=fontfile={FONT}:text='{t_esc}':fontcolor=white:fontsize={size}:"
                    f"x=(w-text_w)/2:y=(h/2)-100:alpha='if(lt(t,0.5),t/0.5,1)',"
                    f"drawtext=fontfile={FONT}:text='{s_esc}':fontcolor=0x9a9ab0:fontsize=50:"
                    f"x=(w-text_w)/2:y=(h/2)+80:alpha='if(lt(t,0.8),t/0.8,1)'",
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
        "target_duration_sec": DURATION,
        "size_bytes": os.path.getsize(final),
        "width": W,
        "height": H,
        "fps": FPS,
        "language": LANG,
        "mode": MODE,
        "voice": VOICE,
        "voice_rate": VOICE_RATE,
        "idea": IDEA,
        "title": TITLE,
        "description": DESCRIPTION,
        "hashtags": HASHTAGS,
        "scenes_count": len(scenes),
        "kie_used": sum(1 for c in kie_clips if c),
        "kie_note": KIE_REASON,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    json.dump(meta, open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("DONE:", final, f"{os.path.getsize(final)/1e6:.1f} MB", f"{dur(final):.2f}s", flush=True)


if __name__ == "__main__":
    main()