"""Generate cinematic scene images with Cloudflare Workers AI FLUX. Optional provider; stock-media fallback stays in make_video.py."""
import base64
import json
import os
import urllib.error
import urllib.request


def generate_flux_image(prompt, output_path):
    account_id = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    api_token = (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()
    if not account_id or not api_token:
        raise RuntimeError("Missing CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN")

    model = (os.environ.get("CLOUDFLARE_IMAGE_MODEL") or "@cf/black-forest-labs/flux-1-schnell").strip()
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    payload = {"prompt": prompt, "steps": 4}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1200]
        raise RuntimeError(f"Cloudflare image API HTTP {exc.code}: {detail}") from exc

    if not data.get("success", True):
        raise RuntimeError(f"Cloudflare image API error: {data.get('errors') or data}")

    result = data.get("result") or {}
    image_data = result.get("image")
    if not image_data and isinstance(result.get("images"), list) and result["images"]:
        image_data = result["images"][0]
    if not image_data:
        raise RuntimeError(f"Cloudflare response did not contain an image: {list(result.keys())}")

    if isinstance(image_data, str) and image_data.startswith("data:"):
        image_data = image_data.split(",", 1)[1]
    raw = base64.b64decode(image_data)
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "wb") as image_file:
        image_file.write(raw)

    # Verify the response is a usable image before handing it to FFmpeg.
    from PIL import Image
    with Image.open(output_path) as image:
        image.verify()
    return output_path
