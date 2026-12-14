"""Builds a vertical Short from a script: Pexels/Pixabay B-roll + synced captions + editorial motion graphics."""
import array
import asyncio
import base64
import inspect
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from cloudflare_images import generate_flux_image

LANG = (os.environ.get("VIDEO_LANG") or "en").lower()      # "en", "hi" (Hindi) or "hinglish"
DEFAULT_VOICES = {
    "en": "en-IN-NeerjaNeural",
    "hi": "hi-IN-SwaraNeural",
    "hinglish": "hi-IN-MadhurNeural",   # native Hindi male; or hi-IN-SwaraNeural (female)
}
VOICE = os.environ.get("TTS_VOICE") or DEFAULT_VOICES.get(LANG, "hi-IN-MadhurNeural")
TTS_PROVIDER = (os.environ.get("TTS_PROVIDER") or "gemini_first").strip().lower()  # "gemini_first", "edge_first", "auto", comma list, or single provider
GEMINI_TTS_VOICE = os.environ.get("GEMINI_TTS_VOICE") or ("Kore" if LANG == "hi" else "Puck")
TTS_RATE = os.environ.get("TTS_RATE") or "+3%"
TTS_PITCH = os.environ.get("TTS_PITCH") or "+0Hz"
ELEVENLABS_MODEL = os.environ.get("ELEVENLABS_MODEL") or "eleven_multilingual_v2"
ELEVENLABS_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"  # fallback premade voice if no Indian/generated voice exists
ELEVENLABS_ALLOW_FOREIGN = (os.environ.get("ELEVENLABS_ALLOW_FOREIGN") or "").strip().lower() in ("1", "true", "yes")
ELEVENLABS_PREFERRED_PREMADE = (
    "TX3LPaxmHKxFdv7VOQHJ",  # Liam
    "nPczCjzI2devNBz1zQrb",  # Brian
    "iP95p4xoKVk53GoZ742B",  # Chris
    "JBFqnCBsd6RMkjVDRZzb",  # George
)
VIDEO_STYLE = (os.environ.get("VIDEO_STYLE") or "editorial").lower()  # "editorial", "modern", "chalkboard", "sketch", or "full"
FRAMED_STYLES = ("modern", "editorial", "sketch", "chalkboard")
MEDIA_MODE = (os.environ.get("MEDIA_MODE") or "hybrid").lower()       # "hybrid" (photos + videos), "photos", or "videos"
CHANNEL_NAME = (os.environ.get("CHANNEL_NAME") or "Gyan Bites").strip()
FONT = os.environ.get("VIDEO_FONT") or ("Noto Sans Devanagari" if LANG == "hi" else "Noto Sans")

W, H = 1080, 1920
CARD_X, CARD_Y, CARD_W, CARD_H, CARD_R = 64, 340, 952, 1030, 34
CAPTION_Y, CAPTION_H = 1405, 230
PAD = 0.14                 # natural breath pause after each scene (seconds)
SUBCLIP_MIN_DUR = 2.8      # scenes longer than this split into 2 distinct B-roll cuts
XFADE_DUR = 0.22           # cross-transition between sub-clips
SCENE_XFADE_DUR = 0.16     # smooth editorial transition between scenes
WORK = "work"
UA = {"User-Agent": "Mozilla/5.0"}

# Editorial & Sketch/Board palettes
PAPER_BG = (245, 241, 230, 255)
DOT_COLOR = (220, 212, 194, 255)
INK = (28, 25, 23, 255)
MUTED_INK = (96, 90, 82, 255)
ACCENT = (200, 62, 43, 255)
ACCENT_SOFT = (252, 236, 232, 255)
GREEN = (22, 128, 61, 255)
PILL_BG = (252, 250, 245, 255)
PILL_BORDER = (214, 206, 191, 255)

CHALK_BG = (26, 38, 33, 255)
CHALK_WHITE = (244, 244, 238, 255)
CHALK_YELLOW = (250, 204, 21, 255)
CHALK_CORAL = (251, 113, 133, 255)
CHALK_MINT = (110, 231, 183, 255)
SKETCH_BG = (250, 246, 235, 255)
HIGHLIGHTER = (253, 224, 71, 175)

MODERN_TOP = (11, 17, 32)
MODERN_BOT = (24, 34, 56)
MODERN_TEXT = (248, 250, 252, 255)
MODERN_GOLD = (251, 191, 36, 255)
MODERN_EMERALD = (52, 211, 153, 255)
MODERN_CARD = (15, 23, 42, 238)
MODERN_BORDER = (148, 163, 184, 110)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-2000:])
        raise RuntimeError(f"command failed: {cmd[0]}")
    return r


def probe(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path])
    return float(out)


def http_open(req, timeout=60, tries=5):
    """urlopen with waiting + retry on rate limits (429) and temporary server errors."""
    for n in range(tries):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raw_err = e.read() if hasattr(e, "read") else b""
            e.read = lambda b=raw_err: b
            err_txt = raw_err.decode("utf-8", "replace")
            if e.code == 429 and ("perday" in err_txt.lower() or "daily" in err_txt.lower()):
                raise
            if e.code in (429, 500, 502, 503) and n < tries - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                m_sec = re.search(r"retry in (\d+(?:\.\d+)?)s", err_txt, re.I)
                if ra and str(ra).strip().isdigit():
                    wait = int(ra.strip()) + 1
                elif m_sec:
                    wait = int(math.ceil(float(m_sec.group(1)))) + 2
                elif e.code == 429 and "generativelanguage" in req.full_url:
                    wait = 32 * (n + 1)
                else:
                    wait = 15 * (n + 1)
                wait = min(max(wait, 5), 65)
                print(f"HTTP {e.code} from {req.full_url.split('?')[0]}; waiting {wait}s and retrying...")
                time.sleep(wait)
                continue
            raise


# ---------------- fonts & text helpers ----------------

_FONT_CACHE = {}


def find_font_path(bold=True, devanagari=False):
    candidates = []
    if devanagari:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.ttf",
            "C:/Windows/Fonts/NirmalaB.ttf" if bold else "C:/Windows/Fonts/Nirmala.ttf",
        ]
    if bold:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/seguisb.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
    else:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def get_font(size, bold=True, devanagari=False):
    key = (size, bold, devanagari)
    if key not in _FONT_CACHE:
        path = find_font_path(bold=bold, devanagari=devanagari)
        if path:
            _FONT_CACHE[key] = ImageFont.truetype(path, size)
        else:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]


def wrap_text(draw, text, font, max_width, max_lines=2):
    words = text.split()
    lines, cur = [], []
    for w in words:
        test = " ".join(cur + [w])
        if draw.textlength(test, font=font) <= max_width or not cur:
            cur.append(w)
        else:
            lines.append(" ".join(cur))
            cur = [w]
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(" ".join(cur))
    if len(lines) == max_lines and len(" ".join(lines).split()) < len(words):
        lines[-1] = lines[-1].rstrip(".,!?") + "..."
    return lines


def extract_stat(text):
    """Extract a punchy number/metric badge from narration if present."""
    m = re.search(
        r"\b(\d+(?:[.,]\d+)?\s*(?:%|percent|meter|meters|km|kg|floors?|guna|x|minute|minutes|min|ghante|hours?|days?|saal|years?|crore|lakh|million|billion|islands?|pulon|seconds?|sec))\b",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).upper()
    return None


def _short_clause(text, max_words=5):
    clause = re.split(r"[.,?!;]", text.strip())[0]
    words = clause.split()
    return " ".join(words[:max_words]) + ("..." if len(words) > max_words else "")


def scene_heading(script, idx, total, scene):
    if scene.get("heading"):
        return scene["heading"]
    if idx == 0:
        return script.get("hook") or script.get("title", "")
    if idx == total - 1:
        return f"{CHANNEL_NAME} Recap" if CHANNEL_NAME else "Quick Recap"
    stat = scene.get("stat") or extract_stat(scene["text"])
    if stat:
        return stat
    return _short_clause(scene["text"])


def infer_topic_tag(script):
    """Derive a punchy uppercase topic pill label using whole-word matches (no substring false positives)."""
    explicit = (script.get("topic_tag") or "").strip()
    if explicit:
        return explicit.upper()[:18]
    blob = " ".join([
        script.get("title") or "",
        " ".join(str(t) for t in (script.get("tags") or [])),
    ]).lower()
    mapping = (
        (("taj mahal", "monument", "wonder", "pyramid", "petra"), "WORLD WONDER"),
        (("temple", "mandir", "angkor", "konark", "akshardham", "brihadeeswarar", "kailasa", "golden temple"), "HERITAGE FACT"),
        (("history", "ancient", "egypt", "jaipur", "sahara", "statue of unity", "india"), "HISTORY & WORLD"),
        (("space", "planet", "venus", "saturn", "moon", "sun", "star", "universe", "nasa", "neutron"), "SPACE FACT"),
        (("ocean", "sea", "mariana", "shark", "octopus", "venice", "island", "maldives"), "OCEAN & EARTH"),
        (("car", "cars", "bugatti", "ferrari", "lamborghini", "maruti", "nano", "shinkansen", "train", "bullet"), "AUTO & SPEED"),
        (("cricket", "dhoni", "sachin", "cinema", "shah rukh", "rahman", "oscar", "music"), "ICON STORY"),
        (("brain", "body", "science", "physics", "lightning", "honey", "berry", "botany", "eiffel"), "SCIENCE FACT"),
        (("internet", "tech", "technology", "fiber", "ai", "cyber", "monaco", "burj"), "WORLD & TECH"),
    )
    for keys, label in mapping:
        if any(re.search(rf"\b{re.escape(k)}\b", blob) for k in keys):
            return label
    return "GYAN FACT"


def _cta_for_platform(text, platform="youtube"):
    """Adapt closing CTA wording between YouTube ('Subscribe') and Instagram ('Follow')."""
    out = (text or "").strip()
    if platform == "instagram":
        out = re.sub(r"\bsubscribe\b", lambda m: "Follow" if m.group(0)[0].isupper() else "follow", out, flags=re.I)
        out = out.replace("सब्सक्राइब", "फॉलो")
    else:
        out = re.sub(r"\bfollow\b", lambda m: "Subscribe" if m.group(0)[0].isupper() else "subscribe", out, flags=re.I)
        out = out.replace("फॉलो", "सब्सक्राइब")
    return out


def _fit_takeaway_words(text, max_chars=38):
    t = (text or "").strip()
    if len(t) <= max_chars:
        return t
    words, out = t.split(), []
    for w in words:
        cand = " ".join(out + [w])
        if len(cand) > max_chars and out:
            break
        out.append(w)
    return " ".join(out)[:max_chars]


def _takeaways_for_platform(items, platform="youtube"):
    cta_line = f"Subscribe {CHANNEL_NAME}" if platform == "youtube" else f"Follow {CHANNEL_NAME}"
    res = []
    for idx_it, raw_it in enumerate(items[:3]):
        full = _cta_for_platform(str(raw_it), platform)
        if idx_it == len(items[:3]) - 1 and any(k in str(raw_it).lower() for k in ("follow", "subscribe", "फॉलो", "सब्सक्राइब")):
            res.append(_fit_takeaway_words(cta_line, 38))
        else:
            res.append(_fit_takeaway_words(full, 38))
    if res and not any(k in res[-1].lower() for k in ("follow", "subscribe")):
        if len(res) < 3:
            res.append(_fit_takeaway_words(cta_line, 38))
    return res or [_fit_takeaway_words(cta_line, 38)]


# ---------------- voice & word boundaries ----------------

async def _edge_tts_stream(text, out_mp3):
    import edge_tts

    kwargs = {"rate": TTS_RATE, "pitch": TTS_PITCH}
    if "boundary" in inspect.signature(edge_tts.Communicate.__init__).parameters:
        kwargs["boundary"] = "WordBoundary"
    comm = edge_tts.Communicate(text, VOICE, **kwargs)
    audio = bytearray()
    words = []
    async for chunk in comm.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio.extend(chunk["data"])
        elif ctype == "WordBoundary":
            w_text = (chunk.get("text") or "").strip()
            if w_text:
                words.append({
                    "text": w_text,
                    "start": chunk["offset"] / 1e7,
                    "dur": max(chunk.get("duration", 0) / 1e7, 0.08),
                })
    with open(out_mp3, "wb") as f:
        f.write(audio)
    return words


def _trim_silence_wav(in_wav, out_wav, pad_sec=PAD, threshold=200):
    """Trim leading/trailing silence in PCM16 mono WAV; return (trim_start_s, speech_dur_s, total_dur_s)."""
    with wave.open(in_wav, "rb") as wf:
        rate = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())

    if sw != 2 or nch != 1 or not raw:
        shutil.copyfile(in_wav, out_wav)
        d = probe(out_wav)
        return 0.0, max(d - pad_sec, 0.2), d

    samples = array.array("h")
    samples.frombytes(raw)
    n = len(samples)

    first = next((i for i, s in enumerate(samples) if abs(s) > threshold), 0)
    last = next((i for i in range(n - 1, -1, -1) if abs(samples[i]) > threshold), n - 1)

    pre = int(0.05 * rate)
    post = int(0.08 * rate)
    i0 = max(0, first - pre)
    i1 = min(n, last + post)
    if i1 <= i0:
        i0, i1 = 0, n

    trimmed = samples[i0:i1]
    pad_frames = int(pad_sec * rate)
    silence = array.array("h", [0] * pad_frames)

    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(trimmed.tobytes() + silence.tobytes())

    trim_start = i0 / rate
    speech_dur = len(trimmed) / rate
    total_dur = (len(trimmed) + pad_frames) / rate
    return trim_start, max(speech_dur, 0.25), total_dur


def _fallback_word_timings(text, speech_dur):
    tokens = text.split()
    if not tokens:
        return []
    weights = [max(len(t), 2) for t in tokens]
    total_w = sum(weights)
    out, t = [], 0.0
    for tok, w in zip(tokens, weights):
        d = speech_dur * w / total_w
        out.append({"text": tok, "start": t, "dur": d})
        t += d
    return out


def _normalize_tts_line(text):
    """Clean punctuation/symbols so TTS engines pause naturally without swallowing words."""
    t = (text or "").strip()
    if not t:
        return t
    has_deva = any("\u0900" <= ch <= "\u097f" for ch in t)
    t = re.sub(r"[?!]{2,}", "?", t)
    t = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", t)
    t = re.sub(r"\s*(?:[:;—–]+|--|\s+-\s+)\s*", ", ", t)
    t = re.sub(r"(\d)\s*%", lambda m: f"{m.group(1)} {'परसेंट' if has_deva else 'percent'}", t)
    t = t.replace("&", " और " if has_deva else " and ")
    return re.sub(r"\s+", " ", t).strip()


def _discover_gemini_models(key, tts=False):
    """Query v1beta/models on GEMINI_API_KEY so 404 model aliases never stall conversion or TTS."""
    try:
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": key},
        )
        with http_open(req, timeout=30, tries=2) as r:
            data = json.load(r)
        models = []
        for m in data.get("models", []):
            if "generateContent" not in m.get("supportedGenerationMethods", []):
                continue
            name = (m.get("name") or "").removeprefix("models/")
            low = name.lower()
            if tts:
                if "tts" in low:
                    models.append(name)
            else:
                if "flash" in low and not any(x in low for x in ("image", "tts", "audio", "live", "embedding")):
                    models.append(name)
        return models
    except Exception as e:
        print(f"Could not list Gemini models: {e}")
        return []


def _to_devanagari_scenes(texts):
    """Convert Hinglish/mixed-digit lines into pure phonetic Devanagari for natural Indian TTS."""
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not texts:
        return texts
    needs_deva = LANG == "hinglish" or (
        LANG == "hi" and any(re.search(r"[A-Za-z0-9]", t or "") for t in texts)
    )
    if not needs_deva or not key:
        return [_normalize_tts_line(t) for t in texts]
    prompt = (
        "Rewrite each YouTube Shorts narration line below into pure Devanagari Hindi script exactly as an Indian storyteller speaks it.\n"
        "Strict rules:\n"
        "1. Write 100% in Devanagari script — NO English/Roman letters (A-Z) and NO digits (0-9).\n"
        "2. Spell ALL numbers, decimals, years, percentages, and ordinals in natural spoken Hindi/Indian words "
        "(e.g., '828' -> 'आठ सौ अट्ठाईस', '163' -> 'एक सौ तिरसठ', '2.5 guna' -> 'ढाई गुना', '1876' -> 'अठारह सौ छिहत्तर', '50%' -> 'पचास परसेंट').\n"
        "3. Transliterate EVERY English word, place, brand, and letter phonetically into Devanagari as spoken in India "
        "(e.g., 'Burj Khalifa' -> 'बुर्ज खलीफा', 'Eiffel Tower' -> 'आइफल टावर', 'Y-shape' -> 'वाई शेप', "
        "'sunset' -> 'सनसेट', 'floors' -> 'फ्लोर्स', 'planned city' -> 'प्लैंड सिटी', 'follow' -> 'फॉलो').\n"
        "4. Use natural commas (,) and purna viram (।) for clean breathing pauses.\n"
        "5. Reply ONLY as a JSON array of strings of the exact same length.\n"
        + json.dumps(texts, ensure_ascii=False)
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.15},
    }
    candidates = [
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-flash-latest",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    ]
    tried, discovered, i = set(), False, 0
    while i < len(candidates):
        model = candidates[i]
        i += 1
        if model in tried:
            continue
        tried.add(model)
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
            )
            with http_open(req, timeout=45, tries=2) as r:
                data = json.load(r)
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            raw = "\n".join(p["text"] for p in parts if p.get("text") and not p.get("thought")).strip()
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
            out = json.loads(raw)
            if isinstance(out, list) and len(out) == len(texts) and all(isinstance(x, str) and x.strip() for x in out):
                print("TTS script normalized to phonetic Devanagari via", model)
                return [_normalize_tts_line(x) for x in out]
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            print(f"Devanagari TTS conversion skipped ({model}): HTTP {e.code} {body}")
            if e.code == 404 and not discovered:
                discovered = True
                for m in _discover_gemini_models(key, tts=False):
                    if m not in tried and m not in candidates:
                        candidates.append(m)
        except Exception as e:
            print(f"Devanagari TTS conversion skipped ({model}): {e}")
    return [_normalize_tts_line(t) for t in texts]


def _map_timings_to_display(display_text, spoken_words, speech_dur):
    """Align spoken WordBoundary timings onto Roman Hinglish caption tokens."""
    tokens = display_text.split()
    if not tokens:
        return []
    if not spoken_words:
        return _fallback_word_timings(display_text, speech_dur)
    if len(tokens) == len(spoken_words):
        return [
            {"text": tok, "start": sw["start"], "dur": sw["dur"]}
            for tok, sw in zip(tokens, spoken_words)
        ]
    t0 = spoken_words[0]["start"]
    t1 = max(spoken_words[-1]["start"] + spoken_words[-1]["dur"], speech_dur)
    span = max(t1 - t0, 0.25)
    weights = [max(len(tok), 2) for tok in tokens]
    total_w = sum(weights)
    mapped, cur = [], t0
    for tok, w in zip(tokens, weights):
        d = span * w / total_w
        mapped.append({"text": tok, "start": cur, "dur": d})
        cur += d
    return mapped


_EL_VOICE_CACHE = None


def _alignment_to_words(alignment):
    """Convert ElevenLabs character-level alignment into word timing dicts."""
    if not isinstance(alignment, dict):
        return []
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    words, cur, w_start, w_end = [], [], None, 0.0
    for ch, st, en in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append({"text": "".join(cur), "start": w_start, "dur": max(w_end - w_start, 0.06)})
                cur, w_start = [], None
        else:
            if w_start is None:
                w_start = float(st)
            w_end = float(en)
            cur.append(ch)
    if cur:
        words.append({"text": "".join(cur), "start": w_start, "dur": max(w_end - w_start, 0.06)})
    return words


def _design_indian_elevenlabs_voice(key):
    """Try once to generate and save a native Indian Hindi narrator voice on the user's ElevenLabs account."""
    voice_desc = (
        "A warm, energetic young Indian male storyteller in his late twenties with an authentic "
        "North Indian Hindi accent, crisp diction, and engaging conversational pacing for YouTube Shorts."
    )
    sample_text = (
        "नमस्ते दोस्तों! क्या आप जानते हैं कि दुनिया की सबसे ऊंची इमारत बुर्ज खलीफा में आप एक ही दिन में "
        "दो बार सनसेट देख सकते हैं? चलिए आज ऐसे ही मजेदार फैक्ट्स जानते हैं!"
    )
    try:
        design_req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/text-to-voice/design",
            data=json.dumps({
                "voice_description": voice_desc,
                "model_id": "eleven_multilingual_ttv_v2",
                "text": sample_text,
            }).encode("utf-8"),
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
        )
        with http_open(design_req, timeout=45, tries=1) as r:
            previews = (json.load(r) or {}).get("previews") or []
        gen_id = (previews[0] or {}).get("generated_voice_id") if previews else None
        if not gen_id:
            return None

        save_req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/text-to-voice",
            data=json.dumps({
                "voice_name": "Desi Hindi Narrator",
                "voice_description": voice_desc,
                "generated_voice_id": gen_id,
                "labels": {"accent": "indian", "language": "hi", "gender": "male"},
            }).encode("utf-8"),
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
        )
        with http_open(save_req, timeout=30, tries=1) as r:
            vid = (json.load(r) or {}).get("voice_id")
        if vid:
            print(f"Created ElevenLabs custom Indian voice: Desi Hindi Narrator ({vid})")
            return vid
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:250]
        print(f"ElevenLabs Voice Design skipped: HTTP {e.code} {body}")
    except Exception as e:
        print(f"ElevenLabs Voice Design skipped: {e}")
    return None


def _is_indian_voice(v):
    meta = " ".join([
        v.get("name") or "",
        v.get("description") or "",
        json.dumps(v.get("labels") or {}),
    ]).lower()
    return any(tok in meta for tok in ("hindi", "indian", "hinglish", "desi", "india"))


def _discover_elevenlabs_voice(key, exclude=None):
    global _EL_VOICE_CACHE
    excluded = set(exclude or ())
    if _EL_VOICE_CACHE and _EL_VOICE_CACHE not in excluded:
        return _EL_VOICE_CACHE

    voices = []
    try:
        req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/voices",
            headers={"xi-api-key": key, "Accept": "application/json"},
        )
        with http_open(req, timeout=30, tries=2) as r:
            voices = json.load(r).get("voices", [])
    except Exception as e:
        print(f"ElevenLabs voice list lookup skipped: {e}")

    # Free API plans can only use premade/cloned/generated voices (library/professional voices return 402)
    free_ok = [
        v for v in voices
        if (v.get("category") or "").lower() in ("premade", "cloned", "generated")
        and v.get("voice_id") not in excluded
    ]
    pool = free_ok or [v for v in voices if v.get("voice_id") not in excluded]
    for v in pool:
        if _is_indian_voice(v):
            _EL_VOICE_CACHE = v["voice_id"]
            print(f"Selected ElevenLabs Indian voice: {v.get('name', _EL_VOICE_CACHE)} ({_EL_VOICE_CACHE})")
            return _EL_VOICE_CACHE

    if LANG in ("hi", "hinglish"):
        designed = _design_indian_elevenlabs_voice(key)
        if designed and designed not in excluded:
            _EL_VOICE_CACHE = designed
            return _EL_VOICE_CACHE
        if not ELEVENLABS_ALLOW_FOREIGN:
            print(
                "No Indian ElevenLabs voice available on this API key; skipping US/UK premade voices "
                "to avoid foreign accent. (Tip: create an Indian voice on elevenlabs.io and put its ID in ELEVENLABS_VOICE_ID, "
                "or enable Voice Generation permission on your ElevenLabs API key.)"
            )
            return None

    by_id = {v.get("voice_id"): v for v in pool if v.get("voice_id")}
    for pref_id in ELEVENLABS_PREFERRED_PREMADE:
        if pref_id in by_id:
            _EL_VOICE_CACHE = pref_id
            print(f"Selected ElevenLabs premade voice: {by_id[pref_id].get('name', pref_id)} ({pref_id})")
            return _EL_VOICE_CACHE
    if pool:
        _EL_VOICE_CACHE = pool[0]["voice_id"]
        print(f"Selected ElevenLabs fallback voice: {pool[0].get('name', _EL_VOICE_CACHE)} ({_EL_VOICE_CACHE})")
    return _EL_VOICE_CACHE


def _elevenlabs_tts(text, out_mp3):
    """Generate MP3 + word timings via ElevenLabs /with-timestamps. Returns word list or None."""
    key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        return None
    env_voice = (os.environ.get("ELEVENLABS_VOICE_ID") or "").strip()
    if _EL_VOICE_CACHE:
        voice_id = _EL_VOICE_CACHE
    elif env_voice and env_voice != ELEVENLABS_DEFAULT_VOICE:
        voice_id = env_voice
    elif LANG in ("hi", "hinglish"):
        voice_id = _discover_elevenlabs_voice(key)
        if not voice_id:
            raise RuntimeError("No Indian ElevenLabs voice available (avoiding foreign premade accent)")
    else:
        voice_id = env_voice or ELEVENLABS_DEFAULT_VOICE

    speak_text = _normalize_tts_line(text)
    minimal_settings = False
    tried_voices = set()

    for _attempt in range(3):
        url = (
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
            "?output_format=mp3_44100_128"
        )
        body_obj = {
            "text": speak_text,
            "model_id": ELEVENLABS_MODEL,
            "voice_settings": (
                {"stability": 0.45, "similarity_boost": 0.80}
                if minimal_settings else
                {"stability": 0.45, "similarity_boost": 0.80, "style": 0.25, "use_speaker_boost": True}
            ),
        }
        if not minimal_settings and LANG in ("hi", "hinglish") and any(t in ELEVENLABS_MODEL for t in ("flash", "turbo", "v2_5")):
            body_obj["language_code"] = "hi"
        req = urllib.request.Request(
            url,
            data=json.dumps(body_obj).encode("utf-8"),
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with http_open(req, timeout=60, tries=3) as r:
                data = json.load(r)
            audio_b64 = data.get("audio_base64") or ""
            if not audio_b64:
                raise RuntimeError("ElevenLabs returned empty audio_base64")
            with open(out_mp3, "wb") as f:
                f.write(base64.b64decode(audio_b64))
            return _alignment_to_words(data.get("alignment") or data.get("normalized_alignment"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            print(f"ElevenLabs HTTP {e.code} (voice={voice_id}, model={ELEVENLABS_MODEL}): {body}")
            if e.code in (402, 404):
                tried_voices.add(voice_id)
                alt = _discover_elevenlabs_voice(key, exclude=tried_voices)
                if not alt and (LANG not in ("hi", "hinglish") or ELEVENLABS_ALLOW_FOREIGN):
                    alt = ELEVENLABS_DEFAULT_VOICE
                if alt and alt not in tried_voices:
                    print(f"Switching to ElevenLabs premade/account voice: {alt}")
                    voice_id = alt
                    continue
                raise RuntimeError("No usable Indian ElevenLabs voice available after fallback")
            if e.code in (400, 422) and not minimal_settings:
                minimal_settings = True
                continue
            raise
    return None


_GEMINI_VOICE_CACHE = None
_GEMINI_VOICE_LOOKED_UP = False


def _discover_or_design_gemini_hindi_voice(key):
    """Find or create a consistent native Indian Hindi (hi-IN) voice for Gemini 3.8 TTS."""
    global _GEMINI_VOICE_CACHE, _GEMINI_VOICE_LOOKED_UP
    explicit = (os.environ.get("GEMINI_TTS_VOICE") or "").strip()
    if explicit:
        return explicit
    if LANG not in ("hi", "hinglish"):
        return GEMINI_TTS_VOICE
    if _GEMINI_VOICE_LOOKED_UP:
        return _GEMINI_VOICE_CACHE or GEMINI_TTS_VOICE
    _GEMINI_VOICE_LOOKED_UP = True
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}

    for vtype in ("prompted", "prebuilt"):
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/voices"
                f"?language_code=hi-IN&type={vtype}&page_size=20"
            )
            with http_open(urllib.request.Request(url, headers={"x-goog-api-key": key}), timeout=30, tries=2) as r:
                voices = json.load(r).get("voices") or []
            if voices:
                preferred = next(
                    (
                        v for v in voices
                        if "gyan bites" in (v.get("display_name") or "").lower()
                        or (v.get("gender") or "").lower() == "male"
                    ),
                    voices[0],
                )
                vid = preferred.get("id")
                if vid:
                    _GEMINI_VOICE_CACHE = vid
                    print(f"Using Gemini {vtype} Hindi voice: {preferred.get('display_name', vid)} ({vid})")
                    return vid
        except Exception:
            pass

    try:
        create_body = {
            "store": True,
            "voice": {
                "model": "gemini-3.8-flash-tts",
                "type": "prompted",
                "display_name": "Gyan Bites Hindi Narrator",
                "gender": "male",
                "language_code": "hi-IN",
                "prompted": {
                    "input": (
                        "A warm, energetic Indian Hindi male storyteller in his late 20s "
                        "with a natural Delhi-Mumbai Indian accent, crisp pronunciation, "
                        "and engaging YouTube Shorts narration pacing."
                    )
                },
            },
        }
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/voices",
            data=json.dumps(create_body).encode("utf-8"),
            headers=headers,
        )
        with http_open(req, timeout=45, tries=2) as r:
            created = json.load(r)
        vid = created.get("id") or (created.get("voice") or {}).get("id")
        if vid:
            _GEMINI_VOICE_CACHE = vid
            print(f"Designed Gemini native Hindi voice: Gyan Bites Hindi Narrator ({vid})")
            return vid
    except Exception as e:
        print(f"Gemini Voice Design skipped ({e}); using prebuilt voice {GEMINI_TTS_VOICE}")
    return GEMINI_TTS_VOICE


def _write_gemini_audio(audio_bytes, mime, out_wav):
    """Write RIFF WAV directly (Gemini 3.8+) or wrap raw PCM L16 bytes in a WAV container."""
    if audio_bytes[:4] == b"RIFF":
        with open(out_wav, "wb") as wf:
            wf.write(audio_bytes)
        return
    m_rate = re.search(r"rate=(\d+)", mime or "")
    rate_hz = int(m_rate.group(1)) if m_rate else 24000
    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate_hz)
        wf.writeframes(audio_bytes)


def _gemini_tts(text, out_wav):
    """Synthesize natural Indian/Hindi voiceover via Gemini 3.8 TTS (or 2.5 fallback)."""
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY not set")
    speak_text = _normalize_tts_line(text)
    style_desc = (
        "warm, energetic Indian Hindi storyteller tone, crisp pronunciation, natural pacing"
        if LANG in ("hi", "hinglish") else
        "crisp, energetic documentary storyteller tone"
    )

    # 1. Modern Gemini 3.8 TTS via Interactions API (supports native hi-IN Voice Design + speech_metadata)
    voice_38 = _discover_or_design_gemini_hindi_voice(key)
    for model_38 in ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"):
        inter_payload = {
            "model": model_38,
            "input": [{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": speak_text,
                    "annotations": [{"type": "speech_metadata", "style": style_desc}],
                }],
            }],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice_38}]},
        }
        req38 = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            data=json.dumps(inter_payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            with http_open(req38, timeout=60, tries=2) as r:
                idata = json.load(r)
            audio_part = None
            for step in idata.get("steps") or []:
                if step.get("type") == "model_output":
                    for c in step.get("content") or []:
                        if c.get("type") == "audio" and c.get("data"):
                            audio_part = c
            if not audio_part:
                raise RuntimeError(f"Gemini TTS ({model_38}) returned no audio data")
            _write_gemini_audio(
                base64.b64decode(audio_part["data"]),
                audio_part.get("mime_type") or "",
                out_wav,
            )
            return []
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            print(f"Gemini 3.8 TTS skipped ({model_38}): HTTP {e.code} {body}")
            if e.code in (400, 403, 404, 429):
                continue
            break
        except Exception as e:
            print(f"Gemini 3.8 TTS skipped ({model_38}): {e}")

    # 2. Classic generateContent fallback (gemini-2.5-flash-preview-tts / discovered TTS models)
    style_hint = f"Read this YouTube Shorts narration in a {style_desc}:\n"
    payload = {
        "contents": [{"parts": [{"text": style_hint + speak_text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": GEMINI_TTS_VOICE}
                }
            },
        },
    }
    candidates = ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]
    tried, discovered, i = set(), False, 0
    while i < len(candidates):
        model = candidates[i]
        i += 1
        if model in tried:
            continue
        tried.add(model)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            with http_open(req, timeout=60, tries=3) as r:
                data = json.load(r)
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            inline = next((p.get("inlineData") or p.get("inline_data") for p in parts if p.get("inlineData") or p.get("inline_data")), None)
            if not inline or not inline.get("data"):
                raise RuntimeError(f"Gemini TTS ({model}) returned no audio data")
            _write_gemini_audio(
                base64.b64decode(inline["data"]),
                inline.get("mimeType") or inline.get("mime_type") or "",
                out_wav,
            )
            return []
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            print(f"Gemini TTS failed ({model}): HTTP {e.code} {body}")
            if e.code == 404 and not discovered:
                discovered = True
                for m in _discover_gemini_models(key, tts=True):
                    if m not in tried and m not in candidates:
                        candidates.append(m)
                continue
            raise
    raise RuntimeError("No working Gemini TTS model found")


def _synth_with_provider(provider, speak_text, raw_clip):
    """Synthesize a single clip with a fixed provider ('elevenlabs', 'gemini', 'edge', or 'gtts')."""
    if provider == "elevenlabs":
        el_words = _elevenlabs_tts(speak_text, raw_clip)
        if el_words is None or not os.path.exists(raw_clip) or os.path.getsize(raw_clip) <= 1000:
            raise RuntimeError("ElevenLabs produced empty audio")
        return el_words
    if provider == "gemini":
        words = _gemini_tts(speak_text, raw_clip)
        if not os.path.exists(raw_clip) or os.path.getsize(raw_clip) <= 1000:
            raise RuntimeError("Gemini TTS produced empty audio")
        return words
    if provider == "edge":
        last_err = None
        for attempt in range(4):
            try:
                words = asyncio.run(_edge_tts_stream(speak_text, raw_clip))
                if os.path.exists(raw_clip) and os.path.getsize(raw_clip) > 1000:
                    return words
            except Exception as e:
                last_err = e
                time.sleep(2.0 * (attempt + 1))
        raise RuntimeError(f"edge-tts failed after 4 attempts: {last_err}")
    from gtts import gTTS
    is_hi = LANG == "hi" or any("\u0900" <= ch <= "\u097f" for ch in speak_text)
    gTTS(speak_text, lang="hi" if is_hi else "en", tld="co.in").save(raw_clip)
    return []


_LAST_LOCKED_PROVIDER = None


def _refine_words_with_energy(wav_path, display_text, speech_dur):
    """Align fallback word timings onto actual voiced spans in wav_path (skipping silent breaths)."""
    tokens = display_text.split()
    if not tokens or not os.path.exists(wav_path):
        return _fallback_word_timings(display_text, speech_dur)
    try:
        with wave.open(wav_path, "rb") as wf:
            rate = wf.getframerate()
            raw = wf.readframes(int(speech_dur * rate))
        samples = array.array("h")
        samples.frombytes(raw)
        if not samples:
            return _fallback_word_timings(display_text, speech_dur)
        win = max(int(0.025 * rate), 1)
        active = []
        for idx in range(0, len(samples), win):
            chunk = samples[idx:idx + win]
            peak = max(abs(x) for x in chunk) if chunk else 0
            active.append(peak > 260)
        # Bridge tiny dips (< 5 windows = 125ms) inside words/syllables
        filled = list(active)
        gap = 0
        for j, flag in enumerate(active):
            if not flag:
                gap += 1
            else:
                if 0 < gap <= 5:
                    for k in range(j - gap, j):
                        filled[k] = True
                gap = 0
        voiced_idx = [j for j, f in enumerate(filled) if f]
        if len(voiced_idx) < max(len(tokens), 2):
            return _fallback_word_timings(display_text, speech_dur)
        weights = [max(len(t), 2) for t in tokens]
        total_w = sum(weights)
        nv = len(voiced_idx)
        out, w_acc = [], 0
        for ti, (tok, w) in enumerate(zip(tokens, weights)):
            i0 = min(int(round(w_acc * nv / total_w)), nv - 1)
            w_acc += w
            i1 = min(int(round(w_acc * nv / total_w)), nv - 1)
            st = voiced_idx[i0] * (win / rate)
            en = (voiced_idx[max(i1, i0)] + 1) * (win / rate)
            out.append({"text": tok, "start": min(st, speech_dur - 0.05), "dur": max(en - st, 0.08)})
        return out
    except Exception:
        return _fallback_word_timings(display_text, speech_dur)


def _synth_single_scene(provider, display_text, speak_text, out_wav, work_dir, tag):
    ext = "wav" if provider == "gemini" else "mp3"
    raw_clip = f"{work_dir}/raw_{tag}.{ext}"
    tmp_wav = f"{work_dir}/tmp_{tag}.wav"
    try:
        words = _synth_with_provider(provider, speak_text, raw_clip)
        run(["ffmpeg", "-y", "-i", raw_clip, "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", tmp_wav])
        trim_start, speech_dur, total_dur = _trim_silence_wav(tmp_wav, out_wav, pad_sec=PAD)
        if words:
            aligned = []
            for w in words:
                st = max(0.0, w["start"] - trim_start)
                if st < speech_dur:
                    aligned.append({
                        "text": w["text"],
                        "start": st,
                        "dur": min(w["dur"], max(speech_dur - st, 0.05)),
                    })
            words = aligned
        if words:
            mapped = _map_timings_to_display(display_text, words, speech_dur)
        else:
            mapped = _refine_words_with_energy(out_wav, display_text, speech_dur)
        if provider == "elevenlabs":
            time.sleep(0.35)
        elif provider == "gemini":
            time.sleep(3.5)
        elif provider == "edge":
            time.sleep(1.0)
        return total_dur, speech_dur, mapped
    finally:
        for p in (raw_clip, tmp_wav):
            if os.path.exists(p):
                os.remove(p)


def _resolve_tts_providers():
    """Return ordered list of TTS providers to try for a single-voice lock."""
    valid = ("elevenlabs", "gemini", "edge", "gtts")
    has_el = bool((os.environ.get("ELEVENLABS_API_KEY") or "").strip())
    has_gem = bool((os.environ.get("GEMINI_API_KEY") or "").strip())
    if "," in TTS_PROVIDER:
        out = []
        for p in TTS_PROVIDER.split(","):
            p = p.strip()
            if p not in valid or p in out:
                continue
            if p == "elevenlabs" and not has_el:
                continue
            if p == "gemini" and not has_gem:
                continue
            out.append(p)
        return out or ["edge", "gtts"]
    if TTS_PROVIDER in valid:
        return [TTS_PROVIDER]
    if TTS_PROVIDER == "gemini_first":
        providers = []
        if has_gem:
            providers.append("gemini")
        providers.append("edge")
        if has_el:
            providers.append("elevenlabs")
        providers.append("gtts")
        return providers
    if TTS_PROVIDER == "edge_first":
        providers = ["edge"]
        if has_gem:
            providers.append("gemini")
        if has_el:
            providers.append("elevenlabs")
        providers.append("gtts")
        return providers
    providers = []
    if has_el:
        providers.append("elevenlabs")
    if has_gem:
        providers.append("gemini")
    providers.extend(["edge", "gtts"])
    return providers


def synthesize_all_scenes(scenes, tts_texts, work_dir):
    """Guarantee every scene in the video uses the SAME voice provider (no mid-video voice switches)."""
    global _LAST_LOCKED_PROVIDER
    providers = _resolve_tts_providers()

    for provider in providers:
        results = []
        ok = True
        for i, (sc, speak) in enumerate(zip(scenes, tts_texts)):
            out_wav = f"{work_dir}/s{i}.wav"
            try:
                results.append(_synth_single_scene(provider, sc["text"], speak, out_wav, work_dir, f"s{i}"))
            except Exception as e:
                print(f"TTS provider '{provider}' failed on scene {i}: {e}")
                ok = False
                break
        if ok:
            _LAST_LOCKED_PROVIDER = provider
            print(f"TTS provider locked for all {len(scenes)} scenes: {provider}")
            return results
    raise RuntimeError("All TTS providers failed.")


# ---------------- footage (Pexels + Pixabay fallback) ----------------

def pexels_search(query, key, portrait=True):
    params = {"query": query, "per_page": 15}
    if portrait:
        params["orientation"] = "portrait"
    url = "https://api.pexels.com/videos/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": key, **UA})
    with http_open(req) as r:
        return json.load(r).get("videos", [])


def best_pexels_file(video):
    files = [f for f in video.get("video_files", [])
             if f.get("file_type") == "video/mp4" and f.get("width")]
    if not files:
        return None
    files.sort(key=lambda f: abs(f["width"] - 1080))
    return files[0]["link"]


def download(url, path):
    req = urllib.request.Request(url, headers=UA)
    with http_open(req, timeout=120) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)


_AMBIGUOUS_SINGLE = {
    "white", "black", "red", "blue", "green", "yellow", "golden", "pink", "dark", "deep",
    "tall", "small", "big", "old", "new", "ancient", "modern", "vintage", "classic",
    "first", "heavy", "fast", "hot", "cold", "real", "giant", "tiny", "huge", "high",
    "indian", "india", "world", "city", "car", "road", "night", "sunset", "sunrise",
    "solar", "metal", "mount", "rock", "iron", "glass", "steel", "stone", "light",
    "power", "industrial", "creative", "happy", "peaceful", "dramatic", "colorful",
}
_MODIFIER_WORDS = _AMBIGUOUS_SINGLE | {
    "lights", "glowing", "bright", "orange", "aerial", "closeup", "wide", "view",
    "macro", "slow", "large", "historic", "traditional", "sky", "clouds", "rain",
    "fire", "smoke", "crowd", "street", "building", "architecture", "structure",
    "luxury", "beautiful", "amazing", "fresh", "natural", "comparison", "system",
    "strategy", "marketing", "business", "inspirational", "journey", "story",
    "section", "cross", "glory", "working", "person", "people", "table", "room",
}
_WINTER_NOISE = ("snow", "snowy", "snowfall", "winter", "blizzard", "glacier", "icicle", "ski", "snowing")
_WINTER_ALLOWED = ("snow", "winter", "ice", "cold", "glacier", "arctic", "antarctica", "everest", "frost", "himalaya")
_ART_NOISE = ("illustration", "vector", "cartoon", "clipart", "mockup", "template", "background pattern")
_STATUE_NOISE = ("greek", "roman", "venus de", "cupid", "psyche", "nude", "kiss", "lover", "sculpture", "bust", "aphrodite")
_SPACE_NOISE = ("solar panel", "photovoltaic", "rooftop", "fashion", "bikini", "makeup", "jewelry", "model")
_AUTO_NOISE = ("office meeting", "handshake", "presentation", "conference", "laptop", "whiteboard")
_HONEY_NOISE = ("coffee", "latte", "espresso", "cappuccino", "tea cup", "beer", "wine", "skincare", "serum", "lotion")


def _extract_subject_anchor(context_text):
    cl = (context_text or "").lower()
    known = (
        ("taj mahal", "taj mahal"),
        ("burj khalifa", "burj khalifa"),
        ("eiffel tower", "eiffel tower"),
        ("angkor wat", "angkor wat"),
        ("statue of unity", "statue of unity"),
        ("golden temple", "golden temple"),
        ("harmandir", "golden temple"),
        ("konark", "konark sun temple"),
        ("brihadeeswar", "brihadeeswara temple"),
        ("thanjavur", "brihadeeswara temple"),
        ("kailasa", "kailasa temple ellora"),
        ("ellora", "kailasa temple ellora"),
        ("akshardham", "akshardham temple delhi"),
        ("hawa mahal", "hawa mahal jaipur"),
        ("jaipur", "jaipur"),
        ("venice", "venice"),
        ("monaco", "monaco"),
        ("monte carlo", "monaco"),
        ("maldives", "maldives"),
        ("maruti 800", "maruti 800"),
        ("tata nano", "tata nano"),
        ("bugatti", "bugatti"),
        ("ferrari", "ferrari"),
        ("lamborghini", "lamborghini"),
        ("bertha benz", "benz patent motorwagen"),
        ("karl benz", "benz patent motorwagen"),
        ("shinkansen", "shinkansen bullet train"),
        ("bullet train", "shinkansen bullet train"),
        ("mariana trench", "deep ocean underwater"),
        ("challenger deep", "deep ocean underwater"),
        ("sahara", "sahara desert"),
        ("neutron star", "pulsar space nebula"),
        ("venus", "planet venus space"),
        ("octopus", "octopus underwater"),
        ("shahad", "honeycomb honey"),
        ("honey", "honeycomb honey"),
        ("internet", "fiber optic cables"),
        ("shark", "shark ocean"),
        ("dimaag", "human brain neural"),
        ("brain", "human brain neural"),
        ("bijli", "lightning thunderstorm"),
        ("lightning", "lightning thunderstorm"),
        ("strawberry", "strawberry fruit"),
        ("sachin", "sachin tendulkar cricket"),
        ("dhoni", "ms dhoni cricket"),
        ("shah rukh", "cinema stage spotlight"),
        ("rahman", "music recording studio"),
    )
    for k, norm in known:
        if k in cl:
            return norm
    return ""


def _is_strict_landmark_anchor(anchor):
    return anchor in {
        "taj mahal", "burj khalifa", "eiffel tower", "angkor wat", "statue of unity",
        "golden temple", "konark sun temple", "brihadeeswara temple", "kailasa temple ellora",
        "akshardham temple delhi", "hawa mahal jaipur", "jaipur", "venice", "monaco",
        "maldives", "sahara desert", "bugatti", "ferrari", "lamborghini",
    }


def _score_media_meta(query, meta_text, context_text=""):
    """Score stock media candidate relevance; return < 0 to reject obvious mismatches."""
    ml = (meta_text or "").lower()
    ql = f"{query} {context_text}".lower()
    if any(w in ml for w in _WINTER_NOISE) and not any(w in ql for w in _WINTER_ALLOWED):
        return -999
    if any(w in ml for w in _ART_NOISE):
        return -500
    if any(w in ml for w in _STATUE_NOISE) and not any(w in ql for w in ("statue", "sculpture", "murti", "greek", "roman")):
        return -500
    if any(k in ql for k in ("venus", "planet", "space", "saturn", "neutron", "supernova", "pulsar", "solar system")):
        if any(w in ml for w in _SPACE_NOISE):
            return -500
    if any(k in ql for k in ("strawberry", "banana", "berry", "botany", "fruit")):
        if any(w in ml for w in ("iphone", "macbook", "ipad", "laptop", "smartphone")):
            return -500
    if any(k in ql for k in ("bugatti", "ferrari", "lamborghini", "maruti", "tata nano", "benz", "supercar")):
        if any(w in ml for w in _AUTO_NOISE):
            return -400
    if any(k in ql for k in ("honey", "honeycomb", "shahad", "beehive")):
        if any(w in ml for w in _HONEY_NOISE):
            return -400
    if any(k in ql for k in ("brain", "neuron", "dimaag")):
        if any(w in ml for w in ("office", "handshake", "corporate", "meeting")):
            return -300

    q_words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) >= 3 and w not in ("the", "and", "for", "with", "from", "into", "over", "near")]
    core_words = [w for w in q_words if w not in _MODIFIER_WORDS]
    mod_words = [w for w in q_words if w in _MODIFIER_WORDS]
    score = sum(6 for w in core_words if w in ml) + sum(1 for w in mod_words if w in ml)

    anchor = _extract_subject_anchor(context_text)
    if anchor:
        a_tokens = [w for w in anchor.split() if len(w) >= 3]
        if anchor in ml:
            score += 14
        elif a_tokens and sum(1 for t in a_tokens if t in ml) >= min(2, len(a_tokens)):
            score += 10
        elif "bridge" in ml and "bridge" not in anchor and "venice" not in ql and "train" not in ql and "golden temple" not in ql:
            return -300
        elif _is_strict_landmark_anchor(anchor):
            # Allow sub-scene keywords (e.g. kingfisher, tractor, langar) only if core query word actually matched
            if not any(w in ml for w in core_words):
                return -200
    return score


def _compact_stock_query(query):
    """Strip vague/abstract modifiers to keep 2-3 high-signal nouns for stock search."""
    abstract = {"comparison", "system", "strategy", "marketing", "business", "inspirational", "journey", "story", "section", "cross", "glory", "working", "size"}
    words = [w for w in re.findall(r"[a-zA-Z0-9]+", query or "") if len(w) >= 2 and w.lower() not in abstract]
    core = [w for w in words if w.lower() not in _MODIFIER_WORDS]
    if len(core) >= 2:
        return " ".join(core[:3])
    return " ".join(words[:2])


def _pexels_candidates(query, key, used, count, context=""):
    picked = []
    anchor = _extract_subject_anchor(context)
    compact = _compact_stock_query(query)
    attempts = [(query, True), (query, False)]
    if compact and compact.lower() != query.lower():
        attempts.extend([(compact, True), (compact, False)])
    if anchor and anchor not in query.lower():
        attempts.append((anchor, False))
    min_sc = 10 if _is_strict_landmark_anchor(anchor) else 6
    seen_q = set()
    for q, portrait in attempts:
        if not q or (q, portrait) in seen_q:
            continue
        seen_q.add((q, portrait))
        try:
            vids = pexels_search(q, key, portrait)
        except Exception as e:
            print(f"Pexels search failed for '{q}': {e}")
            continue
        valid = []
        for v in vids:
            link = best_pexels_file(v)
            if not link:
                continue
            sc = _score_media_meta(q, v.get("url") or "", context)
            if sc < min_sc:
                continue
            valid.append((sc, v, link))
        valid.sort(key=lambda x: x[0], reverse=True)
        fresh = [x for x in valid if ("px", x[1]["id"]) not in used]
        pool = fresh or valid
        for sc, v, link in pool:
            if len(picked) >= count:
                return picked
            uid = ("px", v["id"])
            if uid in used and fresh:
                continue
            used.add(uid)
            picked.append((link, (v.get("user") or {}).get("name", ""), sc))
        if len(picked) >= count:
            return picked
    return picked


def pixabay_search(query, key):
    params = {"key": key, "q": query[:100], "per_page": 20, "safesearch": "true"}
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=UA)
    with http_open(req) as r:
        return json.load(r).get("hits", [])


def pixabay_file(hit):
    vids = hit.get("videos") or {}
    for size in ("large", "medium", "small"):
        f = vids.get(size) or {}
        if f.get("url") and f.get("width"):
            return f["url"], f["width"], f["height"]
    return None


def _pixabay_candidates(query, key, used, count, context=""):
    words = query.split()
    compact = _compact_stock_query(query)
    two_w = " ".join(words[:2])
    attempts = [query]
    if compact and compact not in attempts:
        attempts.append(compact)
    if two_w and two_w.lower() not in _AMBIGUOUS_SINGLE and two_w not in attempts:
        attempts.append(two_w)
    anchor = _extract_subject_anchor(context)
    if anchor and anchor not in query.lower():
        attempts.append(anchor)
    if words and words[0].lower() not in _AMBIGUOUS_SINGLE and words[0].lower() not in _MODIFIER_WORDS and len(words[0]) >= 5:
        attempts.append(words[0])
    min_sc = 10 if _is_strict_landmark_anchor(anchor) else 6
    seen, picked = set(), []
    for q in attempts:
        if not q or q in seen:
            continue
        seen.add(q)
        try:
            hits = pixabay_search(q, key)
        except Exception as e:
            print(f"Pixabay search failed for '{q}': {e}")
            continue
        valid = []
        for h in hits:
            pf = pixabay_file(h)
            if not pf:
                continue
            sc = _score_media_meta(q, h.get("tags") or "", context)
            if sc < min_sc:
                continue
            is_port = 1 if pf[2] > pf[1] else 0
            valid.append((sc, is_port, h, pf[0]))
        valid.sort(key=lambda x: (x[0], x[1]), reverse=True)
        fresh = [x for x in valid if ("pb", x[2]["id"]) not in used] or valid
        for sc, _, h, link in fresh:
            if len(picked) >= count:
                return picked
            uid = ("pb", h["id"])
            if uid in used and any(("pb", x[2]["id"]) not in used for x in fresh):
                continue
            used.add(uid)
            picked.append((link, h.get("user", ""), sc))
        if len(picked) >= count:
            return picked
    return picked


def provider_name():
    parts = []
    if os.environ.get("PIXABAY_API_KEY"):
        parts.append("Pixabay")
    if os.environ.get("PEXELS_API_KEY"):
        parts.append("Pexels")
    if MEDIA_MODE in ("photos", "hybrid"):
        parts.append("Wikimedia Commons")
    return ", ".join(parts) or "Stock Media"


def _pexels_photo_candidates(query, key, used, count, context="", min_sc=6):
    picked = []
    params = {"query": query, "per_page": 15}
    url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"Authorization": key, **UA})
        with http_open(req) as r:
            photos = json.load(r).get("photos", [])
    except Exception as e:
        print(f"Pexels photo search failed for '{query}': {e}")
        return []
    valid = []
    for p in photos:
        src = p.get("src") or {}
        img_url = src.get("large2x") or src.get("large") or src.get("original")
        if not img_url:
            continue
        sc = _score_media_meta(query, f"{p.get('alt') or ''} {p.get('url') or ''}", context)
        if sc < min_sc:
            continue
        valid.append((sc, p, img_url))
    valid.sort(key=lambda x: x[0], reverse=True)
    fresh = [x for x in valid if ("pxp", x[1]["id"]) not in used]
    pool = fresh or valid
    for sc, p, img_url in pool:
        if len(picked) >= count:
            break
        uid = ("pxp", p["id"])
        if uid in used and fresh:
            continue
        used.add(uid)
        picked.append((img_url, p.get("photographer", ""), "photo", sc))
    return picked


def _pixabay_photo_candidates(query, key, used, count, context="", min_sc=6):
    params = {
        "key": key,
        "q": query[:100],
        "image_type": "photo",
        "order": "popular",
        "per_page": 20,
        "safesearch": "true",
    }
    url = "https://pixabay.com/api/?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers=UA)
        with http_open(req) as r:
            hits = json.load(r).get("hits", [])
    except Exception as e:
        print(f"Pixabay photo search failed for '{query}': {e}")
        return []
    valid = []
    for h in hits:
        img_url = h.get("largeImageURL") or h.get("webformatURL")
        if not img_url or max(h.get("imageWidth") or 0, h.get("imageHeight") or 0) < 700:
            continue
        sc = _score_media_meta(query, h.get("tags") or "", context)
        if sc < min_sc:
            continue
        valid.append((sc, h, img_url))
    valid.sort(key=lambda x: x[0], reverse=True)
    fresh = [x for x in valid if ("pbp", x[1]["id"]) not in used] or valid
    picked = []
    for sc, h, img_url in fresh[:count]:
        used.add(("pbp", h["id"]))
        picked.append((img_url, h.get("user", ""), "photo", sc))
    return picked


def _wikimedia_photo_candidates(query, used, count, context="", min_sc=6):
    """Free real-world landmark/temple/car/celebrity JPEG photos via Wikimedia Commons."""
    params = {
        "action": "query",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": query,
        "gsrlimit": 15,
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 1280,
        "format": "json",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DailyShortsBot/1.0 (educational)"})
        with http_open(req) as r:
            pages = (json.load(r).get("query") or {}).get("pages", {})
    except Exception as e:
        print(f"Wikimedia photo search failed for '{query}': {e}")
        return []

    skip_words = ("map", "logo", "icon", "flag", "diagram", "chart", "coat_of_arms", "emblem", "signature", "autograph", "poster", "screenshot")
    valid = []
    for pid, page in pages.items():
        if ("wm", pid) in used:
            continue
        title_l = (page.get("title") or "").lower()
        if any(sw in title_l for sw in skip_words):
            continue
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = (info.get("mime") or "").lower()
        w, h = info.get("width", 0), info.get("height", 0)
        if mime != "image/jpeg" or max(w, h) < 700 or min(w, h) < 450:
            continue
        if w > h * 2.4 or h > w * 2.8:
            continue
        img_url = info.get("thumburl") or info.get("url")
        if not img_url:
            continue
        meta = info.get("extmetadata") or {}
        desc = re.sub(r"<[^>]+>", "", (meta.get("ImageDescription") or {}).get("value", ""))
        sc = _score_media_meta(query, f"{title_l} {desc[:250]}", context)
        if sc < min_sc:
            continue
        artist = re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value", "")).strip()[:40]
        valid.append((sc, pid, img_url, artist or "Wikimedia Commons"))
    valid.sort(key=lambda x: x[0], reverse=True)
    picked = []
    for sc, pid, img_url, artist in valid[:count]:
        used.add(("wm", pid))
        picked.append((img_url, artist, "photo", sc))
    return picked


def _normalize_photo(raw_path, clean_jpg):
    """Fix EXIF rotation and convert any downloaded image into a valid RGB JPEG."""
    with Image.open(raw_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.save(clean_jpg, "JPEG", quality=92)


def _domain_fallback_query(query):
    ql = (query or "").lower()
    anchor = _extract_subject_anchor(ql)
    if anchor:
        return anchor
    if any(k in ql for k in ("space", "planet", "venus", "saturn", "moon", "sun", "star", "supernova", "neutron", "pulsar")):
        return "deep space galaxy stars"
    if any(k in ql for k in ("ocean", "sea", "shark", "octopus", "mariana", "coral", "submarine")):
        return "deep blue ocean underwater"
    if any(k in ql for k in ("honey", "honeycomb", "bee", "nectar", "shahad")):
        return "honeycomb honey jar"
    if any(k in ql for k in ("cricket", "sachin", "dhoni", "stadium", "batsman")):
        return "cricket stadium match"
    if any(k in ql for k in ("music", "piano", "studio", "rahman", "orchestra", "concert")):
        return "music recording studio"
    if any(k in ql for k in ("cinema", "bollywood", "film", "shah rukh", "mumbai")):
        return "cinema stage spotlight"
    if any(k in ql for k in ("car", "supercar", "hypercar", "ferrari", "bugatti", "lamborghini", "maruti", "nano", "benz")):
        return "sports car road"
    if any(k in ql for k in ("temple", "mandir", "heritage", "monument", "palace", "fort")):
        return "ancient indian temple"
    if any(k in ql for k in ("brain", "neural", "medical", "lightning", "storm")):
        return "human brain neural" if "brain" in ql or "neural" in ql else "lightning storm sky"
    if any(k in ql for k in ("strawberry", "banana", "fruit", "botany")):
        return "fresh strawberries fruit"
    return "science laboratory research"


def get_media_for_scene(query, used, out_prefix, count=2, prefer_video_first=False, context=""):
    """Fetch relevant media; optionally prefer generated FLUX images, retaining stock fallback."""
    image_provider = (os.environ.get("IMAGE_PROVIDER") or "stock").strip().lower()
    if image_provider in ("cloudflare", "cloudflare_first", "flux"):
        generated = []
        try:
            for j in range(count):
                image_path = f"{out_prefix}_{j}.jpg"
                scene_prompt = (
                    f"Cinematic photorealistic 3D documentary scene, vertical 9:16 composition, "
                    f"high-end film lighting, realistic textures, dramatic atmosphere. "
                    f"Subject: {query}. Context: {context}. "
                    f"Shot variation {j + 1} of {count}. No text, no logos, no watermark."
                )
                generate_flux_image(scene_prompt, image_path)
                generated.append((image_path, "photo"))
            if generated:
                print(f"Generated {len(generated)} FLUX image(s) for scene: {query}")
                return generated, ["AI-generated with Cloudflare Workers AI FLUX"]
        except Exception as exc:
            print(f"Cloudflare FLUX unavailable; falling back to existing stock media: {exc}")
            for path, _kind in generated:
                if os.path.exists(path):
                    os.remove(path)
    px_key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    pb_key = (os.environ.get("PIXABAY_API_KEY") or "").strip()

    candidates = []
    words = query.split()
    anchor = _extract_subject_anchor(context)
    compact = _compact_stock_query(query)
    queries = [query]
    if compact and compact.lower() != query.lower():
        queries.append(compact)
    if anchor and anchor not in query.lower():
        queries.append(f"{anchor} {compact or query}".strip())
        queries.append(anchor)
    two_w = " ".join(words[:2])
    if two_w and two_w.lower() not in _AMBIGUOUS_SINGLE and two_w not in queries:
        queries.append(two_w)
    fb = _domain_fallback_query(f"{query} {context}")
    if fb and fb not in queries:
        queries.append(fb)

    if MEDIA_MODE in ("photos", "hybrid"):
        min_good = 10 if _is_strict_landmark_anchor(anchor) else 6
        for q in queries:
            good_cnt = sum(1 for c in candidates if c[3] >= min_good)
            if good_cnt >= count:
                break
            if pb_key:
                candidates.extend(_pixabay_photo_candidates(q, pb_key, used, count, context=context, min_sc=min_good))
            if px_key:
                candidates.extend(_pexels_photo_candidates(q, px_key, used, count, context=context, min_sc=min_good))
            if sum(1 for c in candidates if c[3] >= min_good) < count:
                candidates.extend(_wikimedia_photo_candidates(q, used, count, context=context, min_sc=min_good))
        if not candidates and fb:
            # Relaxed second pass strictly on domain/anchor fallback before giving up
            for fn_call in (
                lambda: _pixabay_photo_candidates(fb, pb_key, used, count, context=context, min_sc=2) if pb_key else [],
                lambda: _pexels_photo_candidates(fb, px_key, used, count, context=context, min_sc=2) if px_key else [],
                lambda: _wikimedia_photo_candidates(fb, used, count, context=context, min_sc=2),
            ):
                candidates.extend(fn_call())
        candidates.sort(key=lambda x: x[3], reverse=True)
        candidates = [(u, w, k) for (u, w, k, _sc) in candidates[:count]]

    if (MEDIA_MODE == "videos" or (MEDIA_MODE == "hybrid" and (len(candidates) < count or count >= 2))) and (px_key or pb_key):
        need = count if MEDIA_MODE == "videos" else max(1, count - len(candidates))
        v_cands = []
        if px_key:
            v_cands.extend((u, w, "video", sc) for u, w, sc in _pexels_candidates(query, px_key, used, need, context=context))
        if len(v_cands) < need and pb_key:
            v_cands.extend((u, w, "video", sc) for u, w, sc in _pixabay_candidates(query, pb_key, used, need - len(v_cands), context=context))
        v_cands.sort(key=lambda x: x[3], reverse=True)
        v_clean = [(u, w, k) for (u, w, k, _sc) in v_cands]
        if MEDIA_MODE == "hybrid" and v_clean and candidates:
            candidates = ([v_clean[0]] + candidates) if prefer_video_first else (candidates[:1] + v_clean[:1] + candidates[1:])
        else:
            candidates.extend(v_clean)

    if not candidates:
        raise RuntimeError(f"No stock photos or videos found for '{query}'")

    media_items, credits = [], []
    for j, (url, who, kind) in enumerate(candidates[:count]):
        if kind == "photo":
            raw_p = f"{out_prefix}_{j}_raw"
            jpg_p = f"{out_prefix}_{j}.jpg"
            try:
                download(url, raw_p)
                _normalize_photo(raw_p, jpg_p)
                media_items.append((jpg_p, "photo"))
                if who and who not in credits:
                    credits.append(who)
            except Exception as e:
                print(f"Photo download/decode failed ({url}): {e}")
            finally:
                if os.path.exists(raw_p):
                    os.remove(raw_p)
        else:
            vid_p = f"{out_prefix}_{j}.mp4"
            download(url, vid_p)
            media_items.append((vid_p, "video"))
            if who and who not in credits:
                credits.append(who)

    if not media_items:
        raise RuntimeError(f"All downloaded media failed for '{query}'")
    return media_items, credits


# ---------------- captions & overlays ----------------

def _raw_word_chunks(words, max_words=3, max_chars=20):
    raw_chunks, cur = [], []
    for w in words:
        cur_text = " ".join(x["text"] for x in cur + [w])
        if cur and (len(cur) >= max_words or len(cur_text) > max_chars):
            raw_chunks.append(cur)
            cur = [w]
        else:
            cur.append(w)
            if w["text"].endswith((",", ".", "?", "!", ";")):
                raw_chunks.append(cur)
                cur = []
    if cur:
        raw_chunks.append(cur)
    return raw_chunks


def group_word_chunks(words, speech_dur, max_words=3, max_chars=20):
    """Group word timestamps into tight 2-3 word chunks with continuous timing."""
    if not words:
        return []
    raw_chunks = _raw_word_chunks(words, max_words=max_words, max_chars=max_chars)
    chunks = []
    for idx, ch in enumerate(raw_chunks):
        t0 = ch[0]["start"]
        if idx + 1 < len(raw_chunks):
            t1 = raw_chunks[idx + 1][0]["start"]
        else:
            t1 = max(ch[-1]["start"] + ch[-1]["dur"], speech_dur)
        t1 = max(t1, t0 + 0.14)
        chunks.append((t0, t1, " ".join(x["text"] for x in ch)))
    return chunks


def build_karaoke_events(words, speech_dur, max_words=3, max_chars=20):
    """Expand 2-3 word chunks into per-word active-highlight events (t0, t1, tokens, active_idx, chunk_idx)."""
    if not words:
        return []
    raw_chunks = _raw_word_chunks(words, max_words=max_words, max_chars=max_chars)
    events = []
    for cidx, ch in enumerate(raw_chunks):
        tokens = [w["text"] for w in ch]
        c_end = raw_chunks[cidx + 1][0]["start"] if cidx + 1 < len(raw_chunks) else max(ch[-1]["start"] + ch[-1]["dur"], speech_dur)
        for wi, w in enumerate(ch):
            wt0 = w["start"]
            wt1 = ch[wi + 1]["start"] if wi + 1 < len(ch) else c_end
            wt1 = max(wt1, wt0 + 0.06)
            events.append((wt0, wt1, tokens, wi, cidx))
    return events


def ass_time(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def make_ass(all_chunks, path):
    """Clean ASS subtitles (used for Devanagari Hindi where HarfBuzz shaping is essential)."""
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,"
        "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Default,{FONT},66,&H0017191C,&H000000FF,&H00F4F8FC,&H40000000,"
        "-1,0,0,0,100,100,0,0,3,18,2,2,70,70,350,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines = []
    for t0, t1, text in all_chunks:
        safe = text.replace("{", "(").replace("}", ")")
        lines.append(f"Dialogue: 0,{ass_time(t0)},{ass_time(t1)},Default,,0,0,0,,{safe}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines) + "\n")


def _draw_shadow_card(canvas, box, radius, fill, border=None, border_w=2, shadow_offset=(0, 8), shadow_blur=14, shadow_alpha=42):
    """Draw a rounded card with a soft paper drop shadow onto an RGBA canvas."""
    x0, y0, x1, y1 = box
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle(
        [x0 + shadow_offset[0], y0 + shadow_offset[1], x1 + shadow_offset[0], y1 + shadow_offset[1]],
        radius=radius,
        fill=(25, 22, 18, shadow_alpha),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(shadow_blur))
    canvas.alpha_composite(sh)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=border, width=border_w if border else 0)


def _wobble_line(draw, p0, p1, color, width=5, seed=1, passes=2, jitter=2.2):
    """Draw a deterministic hand-sketched marker or chalk line."""
    rng = random.Random(seed)
    x0, y0 = p0
    x1, y1 = p1
    steps = max(int(math.hypot(x1 - x0, y1 - y0) / 36), 6)
    for p in range(passes):
        pts = []
        for s in range(steps + 1):
            t = s / steps
            bx = x0 + (x1 - x0) * t
            by = y0 + (y1 - y0) * t
            if 0 < s < steps:
                bx += rng.uniform(-jitter, jitter)
                by += rng.uniform(-jitter, jitter)
            pts.append((bx, by))
        col = color if p == 0 else (color[0], color[1], color[2], max(color[3] // 2, 70))
        draw.line(pts, fill=col, width=max(1, width - p), joint="curve")


def _wobble_rect(draw, box, color, width=5, seed=1, overshoot=7):
    x0, y0, x1, y1 = box
    _wobble_line(draw, (x0 - overshoot, y0), (x1 + overshoot, y0), color, width, seed + 1)
    _wobble_line(draw, (x1, y0 - overshoot), (x1, y1 + overshoot), color, width, seed + 2)
    _wobble_line(draw, (x1 + overshoot, y1), (x0 - overshoot, y1), color, width, seed + 3)
    _wobble_line(draw, (x0, y1 + overshoot), (x0, y0 - overshoot), color, width, seed + 4)


def _hand_arrow(draw, start, end, color, width=5, seed=1):
    """Draw a hand-drawn curved arrow pointing from start -> end."""
    rng = random.Random(seed)
    x0, y0 = start
    x1, y1 = end
    cx = (x0 + x1) / 2 - 22
    cy = (y0 + y1) / 2 - 26
    pts = []
    for s in range(15):
        t = s / 14
        px = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t ** 2 * x1 + rng.uniform(-1.2, 1.2)
        py = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t ** 2 * y1 + rng.uniform(-1.2, 1.2)
        pts.append((px, py))
    draw.line(pts, fill=color, width=width, joint="curve")
    ang = math.atan2(y1 - cy, x1 - cx)
    for da in (-2.55, 2.55):
        draw.line([(x1, y1), (x1 + 22 * math.cos(ang + da), y1 + 22 * math.sin(ang + da))], fill=color, width=width)


def _tape_strip(canvas, center, angle_deg, fill=(232, 217, 182, 210)):
    tw, th = 128, 36
    tape = Image.new("RGBA", (tw + 20, th + 20), (0, 0, 0, 0))
    td = ImageDraw.Draw(tape)
    td.rectangle([10, 10, 10 + tw, 10 + th], fill=fill, outline=(195, 178, 142, 180), width=2)
    tape = tape.rotate(angle_deg, resample=Image.Resampling.BICUBIC, expand=True)
    canvas.alpha_composite(tape, (int(center[0] - tape.width // 2), int(center[1] - tape.height // 2)))


def render_caption_card(text_or_tokens, path, chunk_idx=0, active_idx=-1):
    """Render a paper-cutout, sketch-ink, or chalkboard caption card PNG with optional karaoke word highlight."""
    img = Image.new("RGBA", (W, CAPTION_H), (0, 0, 0, 0))
    font = get_font(56, bold=True)
    probe_draw = ImageDraw.Draw(img)

    tokens = text_or_tokens.split() if isinstance(text_or_tokens, str) else list(text_or_tokens)
    space_w = probe_draw.textlength(" ", font=font)
    widths = [probe_draw.textlength(tok, font=font) for tok in tokens]
    total_w = sum(widths) + space_w * max(len(tokens) - 1, 0)

    if total_w > W - 140:
        font = get_font(46, bold=True)
        space_w = probe_draw.textlength(" ", font=font)
        widths = [probe_draw.textlength(tok, font=font) for tok in tokens]
        total_w = sum(widths) + space_w * max(len(tokens) - 1, 0)

    pad_x, pad_y = 44, 24
    bbox = probe_draw.textbbox((0, 0), "Ag", font=font)
    text_h = bbox[3] - bbox[1]
    box_w = min(W - 80, int(total_w + pad_x * 2))
    box_h = int(text_h + pad_y * 2)
    bx0 = (W - box_w) // 2
    by0 = (CAPTION_H - box_h) // 2

    card = Image.new("RGBA", (W, CAPTION_H), (0, 0, 0, 0))
    if VIDEO_STYLE in ("modern", "full"):
        _draw_shadow_card(
            card, [bx0, by0, bx0 + box_w, by0 + box_h], radius=22,
            fill=MODERN_CARD, border=MODERN_BORDER, border_w=2,
            shadow_offset=(0, 8), shadow_blur=14, shadow_alpha=120,
        )
    elif VIDEO_STYLE == "chalkboard":
        _draw_shadow_card(
            card, [bx0, by0, bx0 + box_w, by0 + box_h], radius=14,
            fill=(32, 46, 40, 245), border=(226, 232, 240, 210), border_w=2,
            shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=90,
        )
        _wobble_rect(ImageDraw.Draw(card), [bx0 + 4, by0 + 4, bx0 + box_w - 4, by0 + box_h - 4], (244, 244, 238, 175), width=3, seed=chunk_idx + 10, overshoot=4)
    elif VIDEO_STYLE == "sketch":
        _draw_shadow_card(
            card, [bx0, by0, bx0 + box_w, by0 + box_h], radius=10,
            fill=(255, 253, 245, 248), border=None, border_w=0,
            shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=48,
        )
        _wobble_rect(ImageDraw.Draw(card), [bx0 + 3, by0 + 3, bx0 + box_w - 3, by0 + box_h - 3], INK, width=4, seed=chunk_idx + 10, overshoot=5)
    else:
        _draw_shadow_card(
            card, [bx0, by0, bx0 + box_w, by0 + box_h], radius=20,
            fill=PILL_BG, border=PILL_BORDER, border_w=2,
            shadow_offset=(0, 7), shadow_blur=12, shadow_alpha=52,
        )

    cd = ImageDraw.Draw(card)
    x = (W - total_w) / 2
    y = by0 + pad_y - bbox[1] - 2
    for wi, (tok, tw) in enumerate(zip(tokens, widths)):
        is_num = bool(re.search(r"\d|%", tok))
        is_act = (wi == active_idx)
        if is_act:
            pill_col = MODERN_GOLD if VIDEO_STYLE in ("modern", "full") else (CHALK_YELLOW if VIDEO_STYLE == "chalkboard" else HIGHLIGHTER)
            cd.rounded_rectangle([x - 10, by0 + 10, x + tw + 10, by0 + box_h - 10], radius=12, fill=pill_col)
        if VIDEO_STYLE in ("modern", "full"):
            color = INK if is_act else (MODERN_GOLD if is_num else MODERN_TEXT)
        elif VIDEO_STYLE == "chalkboard":
            color = INK if is_act else (CHALK_YELLOW if is_num else CHALK_WHITE)
        elif VIDEO_STYLE == "sketch":
            if is_num and not is_act:
                cd.rounded_rectangle([x - 6, y + 6, x + tw + 6, y + text_h + 6], radius=6, fill=HIGHLIGHTER)
            color = ACCENT if is_num else INK
        else:
            color = ACCENT if (is_num and not is_act) else INK
        cd.text((x, y), tok, font=font, fill=color)
        x += tw + space_w

    angle = 0.0 if VIDEO_STYLE in ("modern", "full") else (-0.55 if chunk_idx % 2 == 0 else 0.45)
    if angle:
        card = card.rotate(angle, resample=Image.Resampling.BICUBIC, center=(W // 2, CAPTION_H // 2))
    img.alpha_composite(card)
    img.save(path)


def _board_canvas(style):
    """Create the background board canvas (1080x1920) for modern, editorial, sketch, or chalkboard."""
    if style == "modern":
        img = Image.new("RGBA", (W, H), (*MODERN_TOP, 255))
        draw = ImageDraw.Draw(img)
        for yy in range(0, H, 4):
            t = yy / H
            r = int(MODERN_TOP[0] + (MODERN_BOT[0] - MODERN_TOP[0]) * t)
            g = int(MODERN_TOP[1] + (MODERN_BOT[1] - MODERN_TOP[1]) * t)
            b = int(MODERN_TOP[2] + (MODERN_BOT[2] - MODERN_TOP[2]) * t)
            draw.rectangle([0, yy, W, yy + 4], fill=(r, g, b, 255))
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse([120, 120, W - 120, 980], fill=(56, 189, 248, 34))
        gd.ellipse([180, 980, W - 180, 1780], fill=(245, 158, 11, 22))
        glow = glow.filter(ImageFilter.GaussianBlur(110))
        img.alpha_composite(glow)
        return img
    if style == "chalkboard":
        img = Image.new("RGBA", (W, H), CHALK_BG)
        draw = ImageDraw.Draw(img)
        rng = random.Random(99)
        for _ in range(900):
            xx = rng.randint(0, W)
            yy = rng.randint(0, H)
            r = rng.randint(1, 3)
            a = rng.randint(10, 28)
            draw.ellipse([xx - r, yy - r, xx + r, yy + r], fill=(235, 240, 236, a))
        _wobble_rect(draw, [22, 26, W - 22, H - 26], (244, 244, 238, 65), width=3, seed=7, overshoot=8)
        return img
    if style == "sketch":
        img = Image.new("RGBA", (W, H), SKETCH_BG)
        draw = ImageDraw.Draw(img)
        for yy in range(44, H, 48):
            draw.line([(0, yy), (W, yy)], fill=(214, 224, 238, 120), width=2)
        draw.line([(72, 0), (72, H)], fill=(238, 175, 175, 130), width=2)
        return img
    img = Image.new("RGBA", (W, H), PAPER_BG)
    draw = ImageDraw.Draw(img)
    for yy in range(28, H, 40):
        for xx in range(28, W, 40):
            draw.ellipse([xx - 2, yy - 2, xx + 2, yy + 2], fill=DOT_COLOR)
    return img


def render_scene_hud(script, idx, total_scenes, scene, path, platform="youtube"):
    """Render scene frame overlay PNG (1080x1920): board matte + topic pill + header + stat + closing card + brand."""
    dev = LANG == "hi"
    heading = scene_heading(script, idx, total_scenes, scene)
    if idx == total_scenes - 1:
        heading = _cta_for_platform(heading, platform)
    stat_badge = scene.get("stat") or extract_stat(scene["text"])
    topic_tag = infer_topic_tag(script)
    is_modern = VIDEO_STYLE in ("modern", "full")
    is_chalk = VIDEO_STYLE == "chalkboard"
    is_sketch = VIDEO_STYLE == "sketch"

    if VIDEO_STYLE in FRAMED_STYLES:
        canvas = _board_canvas(VIDEO_STYLE)
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        sd.rounded_rectangle(
            [CARD_X, CARD_Y + 12, CARD_X + CARD_W, CARD_Y + CARD_H + 12],
            radius=12 if (is_chalk or is_sketch) else CARD_R,
            fill=(0, 0, 0, 140) if (is_chalk or is_modern) else (25, 20, 15, 65),
        )
        sh = sh.filter(ImageFilter.GaussianBlur(22 if is_modern else 18))
        canvas.alpha_composite(sh)

        mask = Image.new("L", (W, H), 255)
        md = ImageDraw.Draw(mask)
        md.rounded_rectangle(
            [CARD_X, CARD_Y, CARD_X + CARD_W, CARD_Y + CARD_H],
            radius=10 if (is_chalk or is_sketch) else CARD_R,
            fill=0,
        )
        canvas.putalpha(mask)

        # Subtle bottom gradient scrim inside the photo/video card for depth + crisp stat readability
        scrim = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
        sgd = ImageDraw.Draw(scrim)
        for dy in range(CARD_H - 210, CARD_H):
            t_s = (dy - (CARD_H - 210)) / 210.0
            sgd.line([(0, dy), (CARD_W, dy)], fill=(12, 12, 16, int(135 * (t_s ** 1.5))))
        scrim_mask = Image.new("L", (CARD_W, CARD_H), 0)
        ImageDraw.Draw(scrim_mask).rounded_rectangle(
            [0, 0, CARD_W, CARD_H],
            radius=10 if (is_chalk or is_sketch) else CARD_R,
            fill=255,
        )
        scrim.putalpha(ImageChops.multiply(scrim.getchannel("A"), scrim_mask))
        canvas.alpha_composite(scrim, (CARD_X, CARD_Y))

        draw = ImageDraw.Draw(canvas)
        if is_modern:
            draw.rounded_rectangle(
                [CARD_X - 2, CARD_Y - 2, CARD_X + CARD_W + 2, CARD_Y + CARD_H + 2],
                radius=CARD_R, outline=MODERN_BORDER, width=3,
            )
        elif is_chalk:
            _wobble_rect(draw, [CARD_X, CARD_Y, CARD_X + CARD_W, CARD_Y + CARD_H], CHALK_WHITE, width=5, seed=idx + 20, overshoot=10)
            _tape_strip(canvas, (CARD_X + 46, CARD_Y + 8), -26, fill=(250, 204, 21, 185))
            _tape_strip(canvas, (CARD_X + CARD_W - 46, CARD_Y + 8), 24, fill=(250, 204, 21, 185))
        elif is_sketch:
            _wobble_rect(draw, [CARD_X, CARD_Y, CARD_X + CARD_W, CARD_Y + CARD_H], INK, width=5, seed=idx + 20, overshoot=10)
            _tape_strip(canvas, (CARD_X + 52, CARD_Y + 6), -24)
            _tape_strip(canvas, (CARD_X + CARD_W - 52, CARD_Y + 6), 22)
        else:
            draw.rounded_rectangle(
                [CARD_X - 1, CARD_Y - 1, CARD_X + CARD_W + 1, CARD_Y + CARD_H + 1],
                radius=CARD_R, outline=(210, 202, 186, 255), width=3,
            )

        # Centered Top Topic Pill (clean symmetry, no corner dots)
        if not dev:
            t_font = get_font(26, bold=True)
            tw = int(draw.textlength(topic_tag, font=t_font)) + 36
            tx0 = (W - tw) // 2
            pill_fill = MODERN_CARD if is_modern else ((32, 46, 40, 235) if is_chalk else ACCENT_SOFT)
            pill_edge = MODERN_GOLD if is_modern else (CHALK_YELLOW if is_chalk else ACCENT)
            draw.rounded_rectangle([tx0, 58, tx0 + tw, 102], radius=22, fill=pill_fill, outline=pill_edge, width=2)
            draw.text((tx0 + 18, 65), topic_tag, font=t_font, fill=pill_edge)

        if not dev and heading:
            h_font = get_font(56 if idx == 0 else 58, bold=True)
            lines = wrap_text(draw, heading, h_font, W - 120, max_lines=2)
            hy = 136 if len(lines) == 2 else 174
            for li, line in enumerate(lines):
                lw = draw.textlength(line, font=h_font)
                lx = (W - lw) / 2
                if (is_sketch or idx == 0) and li == len(lines) - 1 and not is_modern and not is_chalk:
                    draw.rounded_rectangle([lx - 10, hy + 20, lx + lw + 10, hy + 64], radius=8, fill=HIGHLIGHTER)
                draw.text((lx, hy), line, font=h_font, fill=MODERN_TEXT if is_modern else (CHALK_WHITE if is_chalk else INK))
                if is_modern and li == len(lines) - 1:
                    bar_w = min(lw * 0.55, 220)
                    draw.rounded_rectangle([(W - bar_w) / 2, hy + 72, (W + bar_w) / 2, hy + 78], radius=3, fill=MODERN_GOLD)
                elif is_chalk and li == len(lines) - 1:
                    _wobble_line(draw, (lx, hy + 68), (lx + lw, hy + 68), CHALK_YELLOW, width=5, seed=idx + 50)
                hy += 68
    else:
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        # Cinematic full-bleed layout: dark scrims keep headings and captions readable.
        for y_row in range(0, 430):
            alpha = int(205 * (1 - y_row / 430) ** 1.55)
            draw.line([(0, y_row), (W, y_row)], fill=(5, 8, 14, alpha))
        for y_row in range(1260, H):
            t = (y_row - 1260) / (H - 1260)
            alpha = int(220 * (t ** 1.45))
            draw.line([(0, y_row), (W, y_row)], fill=(5, 8, 14, alpha))
        if not dev and heading:
            h_font = get_font(54, bold=True)
            lines = wrap_text(draw, heading, h_font, W - 120, max_lines=2)
            hy = 120
            for line in lines:
                lw = draw.textlength(line, font=h_font)
                draw.text(((W - lw) / 2 + 2, hy + 3), line, font=h_font, fill=(0, 0, 0, 170))
                draw.text(((W - lw) / 2, hy), line, font=h_font, fill=(255, 255, 255, 255))
                hy += 64

    # Stat sticker pill (+ hand-drawn arrow in sketch/chalkboard)
    if not dev and stat_badge and idx > 0 and idx < total_scenes - 1:
        s_font = get_font(38, bold=True)
        sw = int(ImageDraw.Draw(canvas).textlength(stat_badge, font=s_font)) + 52
        sx0, sy0 = CARD_X + 34, CARD_Y + CARD_H - 114
        if is_modern:
            _draw_shadow_card(
                canvas, [sx0, sy0, sx0 + sw, sy0 + 74], radius=18,
                fill=MODERN_CARD, border=MODERN_GOLD, border_w=3,
                shadow_offset=(0, 8), shadow_blur=12, shadow_alpha=120,
            )
            ImageDraw.Draw(canvas).text((sx0 + 26, sy0 + 16), stat_badge, font=s_font, fill=MODERN_GOLD)
        elif is_chalk:
            _draw_shadow_card(canvas, [sx0, sy0, sx0 + sw, sy0 + 74], radius=12, fill=(24, 34, 30, 240), border=None, shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=95)
            d = ImageDraw.Draw(canvas)
            _wobble_rect(d, [sx0, sy0, sx0 + sw, sy0 + 74], CHALK_YELLOW, width=4, seed=idx + 70, overshoot=5)
            d.text((sx0 + 26, sy0 + 16), stat_badge, font=s_font, fill=CHALK_YELLOW)
            _hand_arrow(d, (sx0 + sw + 14, sy0 + 24), (sx0 + sw + 108, sy0 - 44), CHALK_YELLOW, width=5, seed=idx + 90)
        elif is_sketch:
            _draw_shadow_card(canvas, [sx0, sy0, sx0 + sw, sy0 + 74], radius=10, fill=(255, 253, 244, 248), border=None, shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=65)
            d = ImageDraw.Draw(canvas)
            _wobble_rect(d, [sx0, sy0, sx0 + sw, sy0 + 74], ACCENT, width=4, seed=idx + 70, overshoot=5)
            d.text((sx0 + 26, sy0 + 16), stat_badge, font=s_font, fill=ACCENT)
            _hand_arrow(d, (sx0 + sw + 14, sy0 + 24), (sx0 + sw + 108, sy0 - 44), ACCENT, width=5, seed=idx + 90)
        else:
            _draw_shadow_card(
                canvas, [sx0, sy0, sx0 + sw, sy0 + 74], radius=18,
                fill=(255, 253, 248, 245), border=ACCENT, border_w=3,
                shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=70,
            )
            ImageDraw.Draw(canvas).text((sx0 + 26, sy0 + 16), stat_badge, font=s_font, fill=ACCENT)

    # Closing Notebook/Board Checklist Card on the final scene
    if not dev and idx == total_scenes - 1:
        if script.get("takeaways"):
            raw_items = script["takeaways"]
        else:
            derived = []
            for sc_item in script.get("scenes", [])[:-1]:
                val = sc_item.get("stat") or extract_stat(sc_item["text"])
                if val and val not in derived:
                    derived.append(val)
            if len(derived) < 2:
                for sc_item in script.get("scenes", [])[1:-1]:
                    cl = _short_clause(sc_item["text"], max_words=3)
                    if cl and cl not in derived:
                        derived.append(cl)
                    if len(derived) >= 2:
                        break
            raw_items = derived[:2] + ["Follow For More"]
        items = _takeaways_for_platform(raw_items, platform)
        c_font = get_font(36, bold=True)
        d_probe = ImageDraw.Draw(canvas)
        max_tw = max((int(d_probe.textlength(it, font=c_font)) for it in items), default=300)
        if max_tw > 680:
            c_font = get_font(32, bold=True)
            max_tw = max((int(d_probe.textlength(it, font=c_font)) for it in items), default=300)
        box_w = min(860, max(720, max_tw + 170))
        box_h = 82 + len(items) * 74
        cx0 = (W - box_w) // 2
        cy0 = CARD_Y + (CARD_H - box_h) // 2
        card_fill = MODERN_CARD if is_modern else ((26, 38, 33, 238) if is_chalk else (252, 250, 245, 242))
        _draw_shadow_card(
            canvas, [cx0, cy0, cx0 + box_w, cy0 + box_h],
            radius=16 if (is_chalk or is_sketch) else 28,
            fill=card_fill,
            border=MODERN_BORDER if is_modern else (None if (is_chalk or is_sketch) else PILL_BORDER),
            border_w=2 if is_modern else (0 if (is_chalk or is_sketch) else 3),
            shadow_offset=(0, 12), shadow_blur=20, shadow_alpha=130 if (is_chalk or is_modern) else 95,
        )
        d = ImageDraw.Draw(canvas)
        if is_chalk:
            _wobble_rect(d, [cx0, cy0, cx0 + box_w, cy0 + box_h], CHALK_WHITE, width=4, seed=101, overshoot=6)
        elif is_sketch:
            _wobble_rect(d, [cx0, cy0, cx0 + box_w, cy0 + box_h], INK, width=4, seed=101, overshoot=6)

        iy = cy0 + 46
        for item in items:
            if is_modern:
                d.rounded_rectangle([cx0 + 52, iy + 2, cx0 + 96, iy + 46], radius=10, outline=MODERN_EMERALD, width=4, fill=(16, 185, 129, 36))
                d.line([(cx0 + 62, iy + 25), (cx0 + 72, iy + 36), (cx0 + 90, iy + 10)], fill=MODERN_EMERALD, width=6)
                d.text((cx0 + 122, iy + 1), item, font=c_font, fill=MODERN_TEXT)
            elif is_chalk:
                d.rounded_rectangle([cx0 + 52, iy + 2, cx0 + 96, iy + 46], radius=6, outline=CHALK_WHITE, width=4)
                d.line([(cx0 + 62, iy + 25), (cx0 + 72, iy + 36), (cx0 + 90, iy + 10)], fill=CHALK_MINT, width=6)
                d.text((cx0 + 122, iy + 1), item, font=c_font, fill=CHALK_WHITE)
            else:
                d.rounded_rectangle([cx0 + 52, iy + 2, cx0 + 96, iy + 46], radius=8, outline=INK, width=4, fill=(236, 253, 245, 255))
                d.line([(cx0 + 62, iy + 25), (cx0 + 72, iy + 36), (cx0 + 90, iy + 10)], fill=GREEN, width=6)
                d.text((cx0 + 122, iy + 1), item, font=c_font, fill=INK)
            iy += 76

    # Bottom Gyan Bites branding + platform CTA pill
    if not dev and (VIDEO_STYLE in FRAMED_STYLES or VIDEO_STYLE == "full") and CHANNEL_NAME:
        b_font = get_font(30, bold=True)
        bd = ImageDraw.Draw(canvas)
        if idx == total_scenes - 1:
            cta_label = f"SUBSCRIBE  •  {CHANNEL_NAME}" if platform == "youtube" else f"FOLLOW  •  {CHANNEL_NAME}"
            cta_col = (220, 38, 38, 245) if platform == "youtube" else (219, 39, 119, 245)
            cw = int(bd.textlength(cta_label, font=b_font)) + 64
            bx0, by0 = (W - cw) // 2, 1696
            _draw_shadow_card(
                canvas, [bx0, by0, bx0 + cw, by0 + 62], radius=31,
                fill=cta_col, border=None, shadow_offset=(0, 6), shadow_blur=10, shadow_alpha=75,
            )
            ImageDraw.Draw(canvas).text((bx0 + 32, by0 + 12), cta_label, font=b_font, fill=(255, 255, 255, 255))
        else:
            brand_text = f"{CHANNEL_NAME}  •  Daily Facts"
            bw = int(bd.textlength(brand_text, font=b_font)) + 44
            bx0, by0 = (W - bw) // 2, 1702
            pill_bg = (15, 23, 42, 180) if is_modern else ((32, 46, 40, 180) if is_chalk else (252, 250, 245, 215))
            pill_br = MODERN_BORDER if is_modern else ((226, 232, 240, 120) if is_chalk else PILL_BORDER)
            txt_col = MODERN_TEXT if is_modern else (CHALK_WHITE if is_chalk else MUTED_INK)
            bd.rounded_rectangle([bx0, by0, bx0 + bw, by0 + 52], radius=26, fill=pill_bg, outline=pill_br, width=2)
            bd.text((bx0 + 22, by0 + 8), brand_text, font=b_font, fill=txt_col)

    canvas.save(path)


# ---------------- audio SFX & mastering ----------------

def make_whoosh_wav(path, dur=0.18, rate=44100):
    """Synthesize a soft scene transition SFX (chalk/marker scribble or air whoosh)."""
    n = int(dur * rate)
    samples = array.array("h")
    rng = random.Random(42)
    lp = 0.0
    is_board = VIDEO_STYLE in ("sketch", "chalkboard")
    for i in range(n):
        t = i / n
        env = math.sin(math.pi * t) ** (1.1 if is_board else 1.6)
        if is_board:
            env *= 0.65 + 0.35 * math.sin(2 * math.pi * 18 * t)
        noise = rng.uniform(-1.0, 1.0)
        alpha = (0.16 + 0.35 * t) if is_board else (0.08 + 0.25 * math.sin(math.pi * t))
        lp = lp + alpha * (noise - lp)
        val = int(max(-1.0, min(1.0, lp * env * (0.22 if is_board else 0.28))) * 32767)
        samples.append(val)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())


def make_hook_chime_wav(path, dur=0.28, rate=44100):
    """Synthesize a crisp, soft opening hook pop/chime for the very first frame."""
    n = int(dur * rate)
    samples = array.array("h")
    for i in range(n):
        t = i / rate
        env1 = math.exp(-16.0 * t)
        env2 = math.exp(-14.0 * max(t - 0.08, 0.0)) if t >= 0.08 else 0.0
        sig = 0.55 * env1 * math.sin(2 * math.pi * 587.33 * t) + 0.55 * env2 * math.sin(2 * math.pi * 880.0 * t)
        samples.append(int(max(-1.0, min(1.0, sig * 0.42)) * 32767))
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())


def make_bgm_wav(path, dur=9.6, rate=44100):
    """Synthesize a seamless 4-chord warm lo-fi documentary bed (loops cleanly via ffmpeg)."""
    bar_sec = 2.4
    chords = (
        (130.81, 261.63, 329.63, 392.00, 493.88),
        (110.00, 220.00, 261.63, 329.63, 392.00),
        (87.31,  174.61, 220.00, 261.63, 329.63),
        (98.00,  196.00, 246.94, 293.66, 329.63),
    )
    loop_dur = bar_sec * len(chords)
    total_samples = int(round(loop_dur * rate))
    beat_sec = 0.60
    buf = array.array("h")
    tau = 2.0 * math.pi
    for i in range(total_samples):
        t = i / rate
        cidx = int(t // bar_sec) % len(chords)
        bar_t = (t % bar_sec) / bar_sec
        chord_env = math.sin(math.pi * min(max(bar_t, 0.01), 0.99)) ** 0.35
        freqs = chords[cidx]
        pad = 0.28 * math.sin(tau * freqs[0] * t)
        for fi, f in enumerate(freqs[1:]):
            pad += (0.16 / (fi + 1)) * math.sin(tau * f * t + fi * 0.5)
        beat_t = t % beat_sec
        pulse = 0.22 * math.exp(-9.0 * beat_t) * math.sin(tau * (freqs[0] * 0.5) * t)
        val = (pad * chord_env + pulse) * 0.45
        buf.append(int(max(-1.0, min(1.0, val)) * 32767))
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(buf.tobytes())


# ---------------- scene video assembly ----------------

def _clip_filter(w, h, dur, zoom_in=True, is_photo=False, motion=None):
    mode = motion or ("zoom_in" if zoom_in else "zoom_out")
    n_frames = max(int(round(dur * 30)), 1)
    frames = max(n_frames + 4, 15) if is_photo else 1
    pre = f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2}:x='(iw-ow)/2':y='(ih-oh)*0.38'"
    if not is_photo:
        pre += ",fps=30"

    if mode == "pan_right":
        z_expr, x_expr, y_expr = "1.12", f"(iw-iw/zoom)*min(on/{n_frames},1)", "ih/2-(ih/zoom/2)"
    elif mode == "pan_left":
        z_expr, x_expr, y_expr = "1.12", f"(iw-iw/zoom)*max(1-on/{n_frames},0)", "ih/2-(ih/zoom/2)"
    elif mode == "zoom_out":
        z_expr, x_expr, y_expr = "max(1.14-0.0018*on,1.0)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    else:
        z_expr, x_expr, y_expr = "min(1.0+0.0018*on,1.14)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"

    return (
        f"{pre},"
        f"zoompan=z='{z_expr}':d={frames}:x='{x_expr}':y='{y_expr}':s={w}x{h}:fps=30,"
        f"eq=contrast=1.08:saturation=1.15:brightness=0.01,unsharp=5:5:0.45:5:5:0.0,vignette=PI/6,setsar=1,format=yuv420p"
    )


def build_scene_video(media_items, dur, hud_png, cap_overlays, out_mp4, idx):
    """Assemble 1-3 motion photos/clips with varied pan/zoom + HUD matte + caption cards."""
    is_framed = VIDEO_STYLE in FRAMED_STYLES
    vw, vh = (CARD_W, CARD_H) if is_framed else (W, H)
    vx, vy = (CARD_X, CARD_Y) if is_framed else (0, 0)
    motions = ("zoom_in", "pan_right", "zoom_out", "pan_left")
    sub_transitions = ("smoothleft", "fade", "smoothup", "wipeleft")

    n_cuts = 3 if (len(media_items) >= 3 and dur >= 6.8) else (2 if (len(media_items) >= 2 and dur >= SUBCLIP_MIN_DUR) else 1)
    seg_d = (dur + (n_cuts - 1) * XFADE_DUR) / n_cuts
    cmd = ["ffmpeg", "-y"]
    f_parts = []
    for ci in range(n_cuts):
        p, k = media_items[ci]
        if k == "photo":
            cmd += ["-i", p]
        else:
            cmd += ["-stream_loop", "-1", "-t", f"{seg_d:.3f}", "-i", p]
        mot = motions[(idx * 3 + ci) % len(motions)]
        out_lbl = "[vid]" if n_cuts == 1 else f"[c{ci}]"
        f_parts.append(f"[{ci}:v]{_clip_filter(vw, vh, seg_d, is_photo=(k == 'photo'), motion=mot)},trim=duration={seg_d:.3f},setpts=PTS-STARTPTS{out_lbl}")
    if n_cuts > 1:
        cur_v, t_acc = "[c0]", seg_d
        for ci in range(1, n_cuts):
            off = t_acc - XFADE_DUR
            tr = sub_transitions[(idx + ci) % len(sub_transitions)]
            out_v = "[vid]" if ci == n_cuts - 1 else f"[vxf{ci}]"
            f_parts.append(f"{cur_v}[c{ci}]xfade=transition={tr}:duration={XFADE_DUR:.2f}:offset={off:.3f}{out_v}")
            cur_v = out_v
            t_acc = off + seg_d
    next_idx = n_cuts

    if is_framed:
        bg_hex = "0x0B1120" if VIDEO_STYLE == "modern" else ("0x1A2621" if VIDEO_STYLE == "chalkboard" else ("0xFAF6EB" if VIDEO_STYLE == "sketch" else "0xF5F1E6"))
        f_parts.append(f"color=c={bg_hex}:s={W}x{H}:r=30:d={dur:.3f}[canvas]")
        f_parts.append(f"[canvas][vid]overlay={vx}:{vy}:shortest=1[placed]")
    else:
        f_parts.append("[vid]copy[placed]")

    # HUD matte overlay
    cmd += ["-i", hud_png]
    hud_in = next_idx
    next_idx += 1
    f_parts.append(f"[placed][{hud_in}:v]overlay=0:0[with_hud]")

    cur_label = "with_hud"
    for k, (t0, t1, cap_png) in enumerate(cap_overlays):
        cmd += ["-i", cap_png]
        cap_in = next_idx
        next_idx += 1
        out_label = f"cap{k}"
        f_parts.append(
            f"[{cur_label}][{cap_in}:v]overlay=0:{CAPTION_Y}:enable='between(t,{t0:.3f},{t1:.3f})'[{out_label}]"
        )
        cur_label = out_label

    cmd += [
        "-filter_complex", ";".join(f_parts),
        "-map", f"[{cur_label}]",
        "-t", f"{dur:.3f}",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p", out_mp4,
    ]
    run(cmd)


def _assemble_scene_clips(seg_paths, scene_durs, out_mp4):
    """Join scenes with crisp editorial xfade wipes at exact cumulative audio boundaries."""
    if len(seg_paths) == 1:
        shutil.copyfile(seg_paths[0], out_mp4)
        return
    if SCENE_XFADE_DUR > 0:
        try:
            cmd = ["ffmpeg", "-y"]
            for p in seg_paths:
                cmd += ["-i", p]
            transitions = ("smoothleft", "fade", "wipeleft", "slideleft")
            filters = []
            cur = "[0:v]"
            t_acc = 0.0
            for j in range(len(seg_paths) - 1):
                t_acc += scene_durs[j]
                nxt = f"[{j + 1}:v]"
                out_lbl = "[vout]" if j == len(seg_paths) - 2 else f"[xf{j}]"
                tr = transitions[j % len(transitions)]
                filters.append(f"{cur}{nxt}xfade=transition={tr}:duration={SCENE_XFADE_DUR:.2f}:offset={t_acc:.3f}{out_lbl}")
                cur = out_lbl
            cmd += [
                "-filter_complex", ";".join(filters),
                "-map", "[vout]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                "-pix_fmt", "yuv420p", out_mp4,
            ]
            run(cmd)
            return
        except Exception as e:
            print(f"Scene xfade fallback to concat: {e}")

    list_txt = out_mp4 + ".txt"
    with open(list_txt, "w", encoding="utf-8") as f:
        f.write("".join(f"file '{os.path.abspath(p)}'\n" for p in seg_paths))
    try:
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_txt, "-c", "copy", out_mp4])
    finally:
        if os.path.exists(list_txt):
            os.remove(list_txt)


def _build_master_audio(wav_paths, scene_durs, total_dur, out_wav, work_dir, whoosh_wav, chime_wav, bgm_wav, tag="yt"):
    list_txt = f"{work_dir}/audios_{tag}.txt"
    voice_all = f"{work_dir}/voice_{tag}.wav"
    with open(list_txt, "w", encoding="utf-8") as f:
        f.write("".join(f"file '{os.path.abspath(p)}'\n" for p in wav_paths))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_txt, "-c", "copy", voice_all])

    a_cmd = ["ffmpeg", "-y", "-i", voice_all]
    a_filters = []
    mix_labels = ["[0:a]"]
    in_idx = 1

    if chime_wav and os.path.exists(chime_wav):
        a_cmd += ["-i", chime_wav]
        a_filters.append(f"[{in_idx}:a]volume=0.18[chime]")
        mix_labels.append("[chime]")
        in_idx += 1

    scene_starts = []
    cur = 0.0
    for d in scene_durs:
        scene_starts.append(cur)
        cur += d

    if len(scene_starts) > 1 and whoosh_wav and os.path.exists(whoosh_wav):
        a_cmd += ["-i", whoosh_wav]
        w_idx = in_idx
        in_idx += 1
        splits = [f"[w{j}]" for j in range(1, len(scene_starts))]
        a_filters.append(f"[{w_idx}:a]asplit={len(splits)}{''.join(splits)}")
        for j, t_cut in enumerate(scene_starts[1:], start=1):
            ms = max(int((t_cut - 0.08) * 1000), 0)
            a_filters.append(f"[w{j}]adelay={ms}:all=1,volume=0.22[ws{j}]")
            mix_labels.append(f"[ws{j}]")

    if bgm_wav and os.path.exists(bgm_wav):
        a_cmd += ["-stream_loop", "-1", "-i", bgm_wav]
        m_idx = in_idx
        in_idx += 1
        fade_out_st = max(total_dur - 0.5, 0.2)
        a_filters.append(f"[{m_idx}:a]atrim=0:{total_dur:.3f},afade=t=in:d=0.4,afade=t=out:st={fade_out_st:.3f}:d=0.5,volume=0.10[bgm]")
        mix_labels.append("[bgm]")

    if len(mix_labels) > 1:
        a_filters.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )
    else:
        a_filters.append("[0:a]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")

    a_cmd += ["-filter_complex", ";".join(a_filters), "-map", "[aout]", "-ar", "44100", "-ac", "1", out_wav]
    run(a_cmd)


def _mux_final_mp4(video_all_mp4, final_audio, bar_png, total_dur, ass_chunks, out_path, tag="yt"):
    v_filters = [f"[0:v][2:v]overlay=x='-W+W*t/{max(total_dur, 0.5):.3f}':y=0[vbar]"]
    if ass_chunks:
        ass_path = f"{WORK}/captions_{tag}.ass"
        make_ass(ass_chunks, ass_path)
        v_filters.append(f"[vbar]ass={ass_path}[vout]")
        v_map = "[vout]"
    else:
        v_map = "[vbar]"

    run([
        "ffmpeg", "-y",
        "-i", video_all_mp4,
        "-i", final_audio,
        "-i", bar_png,
        "-filter_complex", ";".join(v_filters),
        "-map", v_map, "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
        "-maxrate", "3500k", "-bufsize", "7000k", "-g", "60",
        "-profile:v", "high", "-level", "4.0", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000",
        "-movflags", "+faststart", "-shortest", out_path,
    ])


def _render_caption_overlays(words, speech_dur, use_ass, t_cursor, prefix):
    """Build either ASS subtitle entries or per-word karaoke caption PNG overlays."""
    if use_ass:
        ass_entries = [(t_cursor + t0, t_cursor + t1, txt) for t0, t1, txt in group_word_chunks(words, speech_dur)]
        return [], ass_entries
    cap_overlays = []
    events = build_karaoke_events(words, speech_dur)
    for k, (t0, t1, tokens, act_idx, cidx) in enumerate(events):
        cap_png = f"{WORK}/cap_{prefix}_{k}.png"
        render_caption_card(tokens, cap_png, chunk_idx=cidx, active_idx=act_idx)
        cap_overlays.append((t0, t1, cap_png))
    return cap_overlays, []


# ---------------- build ----------------

def build_video(script, out_path, ig_out_path=None):
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)

    used, credits = set(), []
    total_scenes = len(script["scenes"])
    use_ass = (LANG == "hi")

    yt_display_texts = [
        _cta_for_platform(sc["text"], "youtube") if i == total_scenes - 1 else sc["text"]
        for i, sc in enumerate(script["scenes"])
    ]
    tts_texts = _to_devanagari_scenes(yt_display_texts)
    audio_timings = synthesize_all_scenes(
        [{"text": yt_display_texts[i]} for i in range(total_scenes)],
        tts_texts,
        WORK,
    )

    shared_segs, shared_wavs, shared_durs, all_ass_yt = [], [], [], []
    yt_last_seg, yt_last_wav, yt_last_dur = None, None, 0.0
    ig_last_seg, ig_last_wav, ig_last_dur, ig_last_ass = None, None, 0.0, []
    t_cursor = 0.0

    for i, sc in enumerate(script["scenes"]):
        dur, speech_dur, words = audio_timings[i]
        is_last = (i == total_scenes - 1)
        vis_dur = dur if is_last else (dur + SCENE_XFADE_DUR)

        clip_count = 3 if vis_dur >= 6.8 else (2 if vis_dur >= SUBCLIP_MIN_DUR else 1)
        media_context = f"{script.get('title', '')} {' '.join(str(t) for t in (script.get('tags') or []))}"
        media_items, sc_credits = get_media_for_scene(
            sc["q"], used, f"{WORK}/raw{i}",
            count=clip_count, prefer_video_first=(i % 2 == 0), context=media_context,
        )
        for who in sc_credits:
            if who not in credits:
                credits.append(who)

        hud_yt = f"{WORK}/hud{i}_yt.png"
        seg_yt = f"{WORK}/v{i}_yt.mp4"
        sc_yt = dict(sc, text=yt_display_texts[i])
        cap_yt, ass_yt = _render_caption_overlays(words, speech_dur, use_ass, t_cursor, f"{i}_yt")
        all_ass_yt.extend(ass_yt)
        render_scene_hud(script, i, total_scenes, sc_yt, hud_yt, platform="youtube")
        build_scene_video(media_items, vis_dur, hud_yt, cap_yt, seg_yt, i)

        if is_last and ig_out_path and _LAST_LOCKED_PROVIDER:
            ig_disp = _cta_for_platform(sc["text"], "instagram")
            ig_speak = _cta_for_platform(tts_texts[i], "instagram")
            ig_last_wav = f"{WORK}/s{i}_ig.wav"
            try:
                time.sleep(1.5)
                try:
                    dur_ig, speech_ig, words_ig = _synth_single_scene(
                        _LAST_LOCKED_PROVIDER, ig_disp, ig_speak, ig_last_wav, WORK, f"s{i}_ig"
                    )
                except Exception as first_err:
                    print(f"IG CTA retry after {first_err}")
                    time.sleep(4.0)
                    dur_ig, speech_ig, words_ig = _synth_single_scene(
                        _LAST_LOCKED_PROVIDER, ig_disp, ig_speak, ig_last_wav, WORK, f"s{i}_ig"
                    )
                hud_ig = f"{WORK}/hud{i}_ig.png"
                ig_last_seg = f"{WORK}/v{i}_ig.mp4"
                sc_ig = dict(sc, text=ig_disp)
                cap_ig, ig_last_ass = _render_caption_overlays(words_ig, speech_ig, use_ass, t_cursor, f"{i}_ig")
                render_scene_hud(script, i, total_scenes, sc_ig, hud_ig, platform="instagram")
                build_scene_video(media_items, dur_ig, hud_ig, cap_ig, ig_last_seg, i)
                ig_last_dur = dur_ig
            except Exception as ig_err:
                print(f"IG CTA variant skipped (using YouTube clip fallback): {ig_err}")
                ig_last_seg = None

        for rp, _ in media_items:
            if os.path.exists(rp):
                os.remove(rp)

        if not is_last:
            shared_segs.append(seg_yt)
            shared_wavs.append(f"{WORK}/s{i}.wav")
            shared_durs.append(dur)
        else:
            yt_last_seg, yt_last_wav, yt_last_dur = seg_yt, f"{WORK}/s{i}.wav", dur

        t_cursor += dur
        time.sleep(1)

    whoosh_wav = f"{WORK}/whoosh.wav"
    chime_wav = f"{WORK}/chime.wav"
    make_whoosh_wav(whoosh_wav)
    make_hook_chime_wav(chime_wav)

    ext_bgm = next((p for p in ("assets/bg_music.mp3", "assets/bg_music.wav") if os.path.exists(p)), None)
    if ext_bgm:
        bgm_wav = ext_bgm
    else:
        bgm_wav = f"{WORK}/bgm.wav"
        make_bgm_wav(bgm_wav, max(t_cursor, ig_last_dur + sum(shared_durs)) + 0.5)

    bar_png = f"{WORK}/bar.png"
    bar_color = MODERN_GOLD if VIDEO_STYLE in ("modern", "full") else (CHALK_YELLOW if VIDEO_STYLE == "chalkboard" else ACCENT)
    Image.new("RGBA", (W, 10), bar_color).save(bar_png)

    # 1. Assemble & mux YouTube version ("Subscribe")
    yt_durs = shared_durs + [yt_last_dur]
    yt_tot = sum(yt_durs)
    _assemble_scene_clips(shared_segs + [yt_last_seg], yt_durs, f"{WORK}/video_yt.mp4")
    _build_master_audio(shared_wavs + [yt_last_wav], yt_durs, yt_tot, f"{WORK}/audio_yt.wav", WORK, whoosh_wav, chime_wav, bgm_wav, tag="yt")
    _mux_final_mp4(f"{WORK}/video_yt.mp4", f"{WORK}/audio_yt.wav", bar_png, yt_tot, all_ass_yt, out_path, tag="yt")
    print(f"Built YouTube {out_path}: {probe(out_path):.1f}s, style={VIDEO_STYLE}, footage by {credits}")

    # 2. Assemble & mux Instagram version ("Follow") reusing scenes 0..N-2
    if ig_out_path and ig_last_seg:
        ig_durs = shared_durs + [ig_last_dur]
        ig_tot = sum(ig_durs)
        ass_prefix = [x for x in all_ass_yt if x[0] < sum(shared_durs)] + ig_last_ass if use_ass else []
        _assemble_scene_clips(shared_segs + [ig_last_seg], ig_durs, f"{WORK}/video_ig.mp4")
        _build_master_audio(shared_wavs + [ig_last_wav], ig_durs, ig_tot, f"{WORK}/audio_ig.wav", WORK, whoosh_wav, chime_wav, bgm_wav, tag="ig")
        _mux_final_mp4(f"{WORK}/video_ig.mp4", f"{WORK}/audio_ig.wav", bar_png, ig_tot, ass_prefix, ig_out_path, tag="ig")
        print(f"Built Instagram {ig_out_path}: {probe(ig_out_path):.1f}s, style={VIDEO_STYLE}")

    return credits
