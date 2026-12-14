import os
import re
import sys
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import formatdate

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from make_video import build_video, provider_name

LANG = (os.environ.get("VIDEO_LANG") or "en").lower()   # "en", "hi" or "hinglish"
# Script files are played in order. Override with SCRIPTS_FILE="a.json,b.json" in daily.yml.
SCRIPTS_FILE = (os.environ.get("SCRIPTS_FILE")
                or {"hi": "scripts_hi.json", "hinglish": "scripts_hinglish.json"}.get(LANG, "scripts.json"))
USE_GEMINI = (os.environ.get("USE_GEMINI") or "").strip().lower() in ("1", "true", "yes")
NICHE = os.environ.get("NICHE") or "amazing facts, general knowledge, and surprising real-world information"
PRIVACY = "public"  # "public", "unlisted" or "private"
GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]


def load_state(path="state.json"):
    s = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
        if raw:
            try:
                s = json.loads(raw)
            except json.JSONDecodeError as err:
                cleaned = re.sub(r",\s*([\]}])", r"\1", raw)
                try:
                    s = json.loads(cleaned)
                    print(f"Recovered {path} after fixing trailing comma.")
                except json.JSONDecodeError:
                    print(f"Invalid JSON in {path}:\n{raw}")
                    raise err
    s.setdefault("script_index", 0)
    s.setdefault("count", 0)
    s.setdefault("recent", [])
    return s


def save_state(state):
    with open("state.json", "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def get_youtube():
    creds = Credentials(
        None,
        refresh_token=os.environ["REFRESH_TOKEN"].strip(),
        client_id=os.environ["CLIENT_ID"].strip(),
        client_secret=os.environ["CLIENT_SECRET"].strip(),
        token_uri="https://oauth2.googleapis.com/token",
    )
    return build("youtube", "v3", credentials=creds)


def _discover_gemini_models(key):
    """Fallback: ask the Gemini API which flash models support generateContent."""
    try:
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": key},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
        models = []
        for m in data.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                name = m.get("name", "").removeprefix("models/")
                low = name.lower()
                if "flash" in low and not any(x in low for x in ("image", "tts", "audio", "live", "embedding")):
                    models.append(name)
        return models
    except Exception as e:
        print(f"Could not list Gemini models: {e}")
        return []


def _parse_gemini_json(data):
    """Extract and validate script JSON from Gemini response, handling thoughts/fences/lists."""
    candidates = data.get("candidates") or []
    if not candidates:
        raise ValueError(f"No candidates returned: {data.get('promptFeedback', data)}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    texts = [p["text"] for p in parts if p.get("text") and not p.get("thought")]
    if not texts:
        texts = [p["text"] for p in parts if p.get("text")]
    if not texts:
        raise ValueError(f"Empty text parts in candidate: {candidates[0]}")

    raw = "\n".join(texts).strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw).strip()

    out = json.loads(raw)
    if isinstance(out, list) and out:
        out = out[0]
    if not isinstance(out, dict):
        raise ValueError(f"Expected JSON object, got {type(out).__name__}")

    scenes = out.get("scenes") or []
    if not out.get("title") or len(scenes) < 3:
        raise ValueError(f"Missing title or scenes (<3): keys={list(out.keys())}")
    for idx, s in enumerate(scenes):
        if not isinstance(s, dict) or not (s.get("text") or "").strip() or not (s.get("q") or "").strip():
            raise ValueError(f"Scene {idx} missing 'text' or 'q': {s}")
    return out


def gemini_script(recent):
    """Ask Gemini for a new script (used when USE_GEMINI=true or file scripts run out)."""
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        print("GEMINI_API_KEY is missing or empty.")
        return None
    language = {
        "hi": "Hindi (Devanagari script)",
        "hinglish": "Hinglish (Hindi written in English/Roman letters, as people speak in India)",
    }.get(LANG, "English")
    prompt = (
        f"Write a deeply researched, high-retention script for a 50-56 second YouTube Short / Reel about {NICHE}. "
        f"Write the title, hook, description, takeaways and narration in {language}, "
        "but keep the footage search query \"q\", short \"topic_tag\", and numeric \"stat\" badge in English. "
        "Share accurate, rare, surprising real-world facts explaining HOW and WHY things work — never invent fake statistics. "
        "Hook & pacing rules:\n"
        "- NEVER start scene 1 with clichés like 'Kya aap jaante ho', 'Did you know', or 'Imagine karo'. "
        "Start immediately with a shocking paradox, bold contrast, or mystery that hooks viewers in 2 seconds.\n"
        "- Avoid shallow 1-line trivia: give 4-5 layered insights with mechanism/context and curiosity bridges ('Par asli twist yahan hai...', 'Iske peeche ka asli science...').\n"
        "- Give each scene a crisp 2-4 word 'heading' so on-screen titles never get cut off.\n"
        "Reply as JSON: {"
        "\"title\": \"max 60 chars\", "
        "\"hook\": \"punchy 2-4 word on-screen hook\", "
        "\"topic_tag\": \"2 word uppercase tag like SPACE FACT or WORLD WONDER\", "
        "\"description\": \"1-2 sentences\", "
        "\"tags\": [\"facts\", \"information\", \"knowledge\", \"shorts\"], "
        "\"hashtags\": \"#shorts #facts #information\", "
        "\"takeaways\": [\"short 2-4 word bullet\", \"short 2-4 word bullet\", \"Follow for more facts\"], "
        "\"scenes\": [{\"text\": \"21-25 rich, well-researched words of narration (total 135-150 words across 6 scenes)\", "
        "\"heading\": \"2-4 word clean scene title\", "
        "\"q\": \"2-3 word concrete visual stock search query (exact physical object/landmark like 'honeycomb honey jar' or 'taj mahal agra', NEVER abstract words like 'strategy', 'comparison', or single adjectives like 'white')\", "
        "\"stat\": \"optional 2-3 word key number/fact badge or empty string\"}]} "
        "with exactly 6 scenes: scene 1 is a scroll-stopping curiosity hook (~18-22 words), "
        "scenes 2-5 deliver deep, surprising, well-researched insights (~23-26 words each), and scene 6 delivers the final twist + question + 'follow karo'. "
        f"Do not repeat these titles: {recent}."
    )
    schema = {
        "type": "OBJECT",
        "properties": {
            "title": {"type": "STRING"},
            "hook": {"type": "STRING"},
            "topic_tag": {"type": "STRING"},
            "description": {"type": "STRING"},
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
            "hashtags": {"type": "STRING"},
            "takeaways": {"type": "ARRAY", "items": {"type": "STRING"}},
            "scenes": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "text": {"type": "STRING"},
                        "heading": {"type": "STRING"},
                        "q": {"type": "STRING"},
                        "stat": {"type": "STRING"},
                    },
                    "required": ["text", "q"],
                },
            },
        },
        "required": ["title", "description", "scenes"],
    }
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "temperature": 0.8,
        },
    }

    tried = set()
    candidates = list(GEMINI_MODELS)
    i = 0
    discovered = False
    while i < len(candidates):
        model = candidates[i]
        i += 1
        if model in tried:
            continue
        tried.add(model)

        for attempt in range(2):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "x-goog-api-key": key},
                )
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.load(r)
                out = _parse_gemini_json(data)
                print("Script generated by", model)
                return out
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:400]
                print(f"Gemini model {model} HTTP {e.code}: {body}")
                if e.code in (429, 500, 502, 503) and attempt == 0:
                    time.sleep(5)
                    continue
                if e.code == 404 and not discovered:
                    discovered = True
                    for m in _discover_gemini_models(key):
                        if m not in tried and m not in candidates:
                            candidates.append(m)
                break
            except Exception as e:
                print(f"Gemini model {model} failed ({type(e).__name__}): {e}")
                break
    return None


def _ig_api(url, form=None, raw_bytes=None, headers=None):
    data = raw_bytes if raw_bytes is not None else (
        urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
    )
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"Instagram API HTTP {e.code} ({url.split('?')[0]}): {body}") from e


def upload_instagram(video_path, caption):
    """Upload MP4 as an Instagram Reel via Meta Graph API resumable upload."""
    ig_user_id = (os.environ.get("IG_USER_ID") or "").strip()
    ig_token = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
    if not ig_user_id or not ig_token:
        print("Instagram secrets (IG_USER_ID / IG_ACCESS_TOKEN) not set; skipping Instagram upload.")
        return None

    base = f"https://graph.facebook.com/v27.0/{ig_user_id}"
    init_res = _ig_api(
        f"{base}/media",
        form={
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption[:2200],
            "share_to_feed": "true",
            "access_token": ig_token,
        },
    )
    container_id = init_res["id"]
    upload_uri = init_res["uri"]

    with open(video_path, "rb") as f:
        video_bytes = f.read()
    _ig_api(
        upload_uri,
        raw_bytes=video_bytes,
        headers={
            "Authorization": f"OAuth {ig_token}",
            "offset": "0",
            "file_size": str(len(video_bytes)),
            "Content-Type": "application/octet-stream",
        },
    )

    for _ in range(36):
        st = _ig_api(
            f"https://graph.facebook.com/v27.0/{container_id}"
            f"?fields=status_code,status&access_token={urllib.parse.quote(ig_token)}"
        )
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram Reel processing failed: {st}")
        time.sleep(5)
    else:
        raise RuntimeError("Instagram Reel processing timed out waiting for FINISHED.")

    pub = _ig_api(
        f"{base}/media_publish",
        form={"creation_id": container_id, "access_token": ig_token},
    )
    print("Uploaded Instagram Reel id:", pub["id"])
    return pub["id"]


def notify_make(video_url, caption_path="work/ig_caption.txt"):
    """Send public MP4 URL + caption to a Make.com Custom Webhook."""
    webhook = (os.environ.get("MAKE_WEBHOOK_URL") or "").strip()
    if not webhook:
        print("MAKE_WEBHOOK_URL not set; skipping Make.com webhook.")
        return None
    caption = ""
    if os.path.exists(caption_path):
        with open(caption_path, encoding="utf-8") as f:
            caption = f.read().strip()
    payload = json.dumps({"video_url": video_url, "caption": caption[:2200]}).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "DailyShortsBot/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read().decode("utf-8", "replace")
    print("Triggered Make.com webhook:", r.status, body[:120])
    return body


def update_rss_feed(video_url, guid, file_size=0, caption_path="work/ig_caption.txt", feed_path="feed.xml", max_items=10):
    """Prepend a new video <item> to RSS 2.0 feed.xml for Zapier's RSS trigger."""
    caption = ""
    if os.path.exists(caption_path):
        with open(caption_path, encoding="utf-8") as f:
            caption = f.read().strip()
    title = (caption.splitlines()[0] if caption else "Daily Reel")[:120]

    existing_items = []
    if os.path.exists(feed_path):
        try:
            old_root = ET.parse(feed_path).getroot()
            old_ch = old_root.find("channel")
            if old_ch is not None:
                existing_items = [
                    it for it in old_ch.findall("item")
                    if (it.findtext("guid") or "") != guid
                ]
        except Exception as e:
            print(f"Ignoring unreadable {feed_path}: {e}")

    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = "Daily Reels Feed"
    ET.SubElement(ch, "link").text = video_url.rsplit("/releases/", 1)[0] if "/releases/" in video_url else video_url
    ET.SubElement(ch, "description").text = "Automated vertical videos for Instagram Reels"
    ET.SubElement(ch, "lastBuildDate").text = formatdate(usegmt=True)

    item = ET.SubElement(ch, "item")
    ET.SubElement(item, "title").text = title
    ET.SubElement(item, "description").text = caption[:2200]
    ET.SubElement(item, "link").text = video_url
    g_el = ET.SubElement(item, "guid", isPermaLink="false")
    g_el.text = str(guid)
    ET.SubElement(item, "pubDate").text = formatdate(usegmt=True)
    ET.SubElement(item, "enclosure", url=video_url, length=str(int(file_size or 0)), type="video/mp4")

    for old_item in existing_items[: max_items - 1]:
        ch.append(old_item)

    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    tree.write(feed_path, encoding="utf-8", xml_declaration=True)
    print(f"Updated {feed_path} with {guid}: {video_url}")
    return feed_path


VALID_YT_CATEGORIES = {
    "1", "2", "10", "15", "17", "19", "20", "22", "23", "24", "25", "26", "27", "28", "29"
}


def resolve_youtube_category_id(raw):
    """Map numeric or human-readable script category labels to a valid YouTube categoryId."""
    val = str(raw or "").strip()
    if val in VALID_YT_CATEGORIES:
        return val
    low = val.lower()
    if any(k in low for k in ("auto", "car", "vehicle", "supercar", "hypercar")):
        return "2"   # Autos & Vehicles
    if any(k in low for k in ("music", "song", "composer")):
        return "10"  # Music
    if any(k in low for k in ("sport", "cricket", "football", "athlete")):
        return "17"  # Sports
    if any(k in low for k in ("travel", "city", "cities", "place", "geography")):
        return "19"  # Travel & Events
    if any(k in low for k in ("bollywood", "entertain", "film", "cinema", "celebrity")):
        return "24"  # Entertainment
    if any(k in low for k in ("space", "science", "physics", "tech", "astrophysics", "biology", "botany", "weather", "engineering", "biomimicry")):
        return "28"  # Science & Technology
    return "27"      # Education (safe default)


def main():
    if "--test-gemini" in sys.argv:
        state = load_state()
        out = gemini_script(state["recent"][-15:])
        print(json.dumps(out, indent=2, ensure_ascii=False))
        sys.exit(0 if out else 1)
    if "--notify-make" in sys.argv:
        idx = sys.argv.index("--notify-make")
        notify_make(sys.argv[idx + 1])
        sys.exit(0)
    if "--update-feed" in sys.argv:
        idx = sys.argv.index("--update-feed")
        video_url = sys.argv[idx + 1]
        guid = sys.argv[idx + 2]
        fsize = int(sys.argv[idx + 3]) if len(sys.argv) > idx + 3 else 0
        update_rss_feed(video_url, guid, fsize)
        sys.exit(0)

    state = load_state()
    scripts = []
    if not USE_GEMINI and SCRIPTS_FILE.strip().lower() not in ("", "none"):
        for name in SCRIPTS_FILE.split(","):
            name = name.strip()
            if name:
                with open(name, encoding="utf-8") as f:
                    scripts += json.load(f)

    if not USE_GEMINI and state["script_index"] < len(scripts):
        script = scripts[state["script_index"]]
        from_file = True
    else:
        script = gemini_script(state["recent"][-15:])
        from_file = False
        if script is None:
            print("OUT OF SCRIPTS: add more entries to scripts.json "
                  "(or fix GEMINI_API_KEY for automatic scripts).")
            sys.exit(1)

    credits = build_video(script, "clip.mp4", ig_out_path="clip_ig.mp4")

    title = f"{script['title']} #Shorts"[:100]
    credit_line = (f"Stock footage: {provider_name()}"
                   + (f" - {', '.join(credits)}" if credits else ""))
    hashtags = script.get("hashtags") or ("#shorts #facts #information" + (" #hindi" if LANG in ("hi", "hinglish") else ""))
    description = f"{script.get('description', script['title'])}\n\n{credit_line}\n\n{hashtags}"

    if "--preview" in sys.argv:
        print("PREVIEW ONLY: video rendered as clip.mp4; YouTube/Instagram upload and state update skipped.")
        sys.exit(0)

    yt = get_youtube()
    body = {
        "snippet": {
            "title": title,
            "description": description[:4900],
            "tags": script.get("tags", ["facts", "information", "amazing facts", "knowledge", "shorts"]),
            "categoryId": resolve_youtube_category_id(script.get("category", "27")),  # 27 Education, 28 Sci/Tech, 19 Travel, 2 Autos, 24 Ent
        },
        "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload("clip.mp4", chunksize=-1, resumable=True)
    res = yt.videos().insert(part="snippet,status", body=body, media_body=media).execute()
    print("Uploaded video id:", res["id"], "| title:", title)

    ig_caption = f"{script['title']}\n\n{script.get('description', '')}\n\n{credit_line}\n\n{hashtags.replace('#shorts', '#reels')}"
    os.makedirs("work", exist_ok=True)
    with open("work/ig_caption.txt", "w", encoding="utf-8") as f:
        f.write(ig_caption)
    ig_video = "clip_ig.mp4" if os.path.exists("clip_ig.mp4") else "clip.mp4"
    try:
        upload_instagram(ig_video, ig_caption)
    except Exception as e:
        print("Instagram upload failed (YouTube upload succeeded):", e)

    if from_file:
        state["script_index"] += 1
    state["count"] += 1
    state["recent"] = (state["recent"] + [script["title"]])[-30:]
    save_state(state)


if __name__ == "__main__":
    main()
