"""Images: social proof (reviews, client messages, payment proof, results), screenshots, photos.

One vision call per image at full readable size. Long numbers (account, card, phone numbers) and
email addresses are masked before anything is saved, so they never reach the database, the search
index or AI tools that read the library later.
"""
import json
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import analyze, config

MAX_SIDE = 1600          # longest side sent to the model
MAX_PIXELS = 850_000     # ~1229x691 landscape, ~618x1374 phone screenshot: text stays readable,
                         # and tall screenshots are no longer squeezed to a thin strip
IMAGE_VERSION = 2        # raise when IMAGE_PROMPT changes; images not organized yet are read again

# category -> folder. Social proof goes to its own top folder, everything else to Images.
CATEGORIES = {
    "Client Review": "07_Social-Proof/Client-Reviews",
    "Client Message": "07_Social-Proof/Client-Messages",
    "Payment Proof": "07_Social-Proof/Payment-Proof",
    "Results": "07_Social-Proof/Results",
    "Screenshot": "08_Images/Screenshots",
    "Document": "08_Images/Documents",
    "Photo": "08_Images/Photos",
    "Graphic": "08_Images/Graphics",
    "Logo": "08_Images/Logos",
    "Website": "08_Images/Website-Screens",
    "Other": "08_Images/Other",
}

IMAGE_PROMPT = """You are sorting images for a video agency's library: social proof (client reviews,
client messages and compliments, payment proof, results), plus screenshots, documents, photos and graphics.
Look at the image and read its text.

Return JSON only:
{
  "category": "Client Review | Client Message | Payment Proof | Results | Website | Logo | Screenshot | Document | Photo | Graphic | Other",
  "platform": "app or site it comes from (e.g. Google Reviews, Fiverr, Upwork, WhatsApp, Slack, Gmail, Stripe, PayPal, bank, YouTube Studio), or empty",
  "description": "one sentence, at most 25 words: what it is and what it proves or shows",
  "who": "name of the client, reviewer, sender or payer if visible, else empty",
  "item": "what it is, concretely, in 1-4 words (e.g. Cash Receipt, Bank Transfer, Thank You Message, Subscriber Growth, Margin Dashboard)",
  "rating": "number of stars if a rating is shown, else null",
  "text": "the most important text in the image, at most 200 characters",
  "amounts": ["money amounts or key numbers shown, e.g. $4,500 or 1.2M views"],
  "date": "date shown in the image, or empty",
  "sentiment": "positive | neutral | negative",
  "search_tags": ["at most 6 short tags"],
  "filename": "for photos and graphics: the concrete things you SEE, e.g. Man-Sitting-Park-Bench or Pills-Glass-Of-Water",
  "confidence": 0.0
}

Rules:
- Client Review: a rating or review on a platform. Client Message: praise, thanks or compliments in a chat,
  DM or email. Payment Proof: bank statement, payout, invoice paid, transfer receipt. Results: analytics,
  growth charts, revenue or lead numbers.
- Website: a website, landing page or app screen (a product's UI); put the site, product or app name in
  "platform" and the page or part in "item" (e.g. Homepage Hero, Pricing Page, Dashboard).
  Logo: a brand, company or product logo or wordmark on its own; put the brand name in "who".
  Screenshot: any other screen capture (chats go to Client Message when they praise or thank).
- NEVER copy account numbers, card numbers, phone numbers, IBANs or passwords. Write [hidden] instead.
- filename: name concrete objects, people, actions and places. Never vague words like Scene, Image,
  Photo, Picture, Stuff, Productivity, Lifestyle, Moment or Vibe. English words joined with hyphens,
  under 50 characters, no extension, no numbering.
- Only what is visible. Lower the confidence when unsure.
"""

_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
_LONG_NUMBER = re.compile(r"(?<![\w.,])\+?\d(?:[ \-]?\d){8,}(?![\w])")   # 9+ digits: account/card/phone


def mask(text):
    """Hide account, card and phone numbers (keep the last 4 digits) and email addresses."""
    if not isinstance(text, str) or not text:
        return text
    text = _IBAN.sub(lambda m: "[hidden account]", text)

    def number(match):
        digits = re.sub(r"\D", "", match.group(0))
        return "[hidden ••" + digits[-4:] + "]"

    text = _LONG_NUMBER.sub(number, text)
    return _EMAIL.sub(lambda m: m.group(1) + "•••@" + m.group(2), text)


def mask_all(value):
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [mask_all(v) for v in value]
    if isinstance(value, dict):
        return {k: mask_all(v) for k, v in value.items()}
    return value


ALPHA_EXTENSIONS = {".png", ".webp", ".gif", ".tif", ".tiff", ".avif", ".heic", ".heif"}


def has_transparency(path):
    """True if the image really has see-through pixels (a cutout, logo or overlay)."""
    if Path(path).suffix.lower() not in ALPHA_EXTENSIONS:
        return False
    cmd = [config.ffmpeg_bin(), "-v", "info", "-nostats", "-i", str(path), "-frames:v", "1", "-vf",
           "format=rgba,alphaextract,signalstats,metadata=print:key=lavfi.signalstats.YMIN", "-f", "null", "-"]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        match = re.search(r"YMIN=(\d+)", result.stderr.decode("utf-8", "replace"))
        return bool(match) and int(match.group(1)) < 250
    except Exception:
        return False


def prepare(path, out_path):
    """Any image -> JPEG, long side at most MAX_SIDE, transparency flattened on white."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    factor = f"min(1,min(sqrt({MAX_PIXELS}/(iw*ih)),{MAX_SIDE}/max(iw,ih)))"
    graph = (f"[0:v]scale='trunc(iw*{factor}/2)*2':'trunc(ih*{factor}/2)*2',"
             "format=rgba,split[a][b];[a]drawbox=c=white:t=fill[w];[w][b]overlay=format=auto,format=yuvj420p")
    cmd = [config.ffmpeg_bin(), "-v", "error", "-y", "-i", str(path), "-filter_complex", graph,
           "-frames:v", "1", "-q:v", "2", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode == 0 and out_path.is_file():
        return out_path
    # FFmpeg builds without HEIC support: try Pillow (+ pillow-heif) if installed
    try:
        from PIL import Image
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        with Image.open(path) as image:
            image.seek(0)
            image = image.convert("RGBA")
            factor = min(1.0, (MAX_PIXELS / (image.width * image.height)) ** 0.5,
                         MAX_SIDE / max(image.width, image.height))
            image = image.resize((max(1, int(image.width * factor)), max(1, int(image.height * factor))))
            flat = Image.new("RGB", image.size, "white")
            flat.paste(image, mask=image.split()[-1])
            flat.save(out_path, "JPEG", quality=90)
        return out_path
    except Exception:
        pass
    raise RuntimeError("could not read this image: " + result.stderr.decode("utf-8", "replace").strip()[-160:])


def describe(jpg, model):
    answer = analyze.ollama_json(model, IMAGE_PROMPT, images=[analyze._encode(jpg)], max_tokens=380)
    if not isinstance(answer, dict) or not str(answer.get("description") or "").strip():
        raise ValueError("image answer missing a description")
    return mask_all(answer)


def _number(value):
    match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(match.group(0)) if match else None


def _as_list(value):
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()] if value and str(value).strip() else []


def save(conn, asset, jpg, answer, model):
    category = str(answer.get("category") or "Other").strip()
    if category not in CATEGORIES:
        category = next((c for c in CATEGORIES if c.lower() == category.lower()), "Other")
    try:
        confidence = max(0.0, min(1.0, float(answer.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.0
    platform = str(answer.get("platform") or "").strip()[:40]
    who = str(answer.get("who") or "").strip()[:60]
    text = str(answer.get("text") or "").strip()[:500]
    amounts = _as_list(answer.get("amounts"))[:6]
    tags = _as_list(answer.get("search_tags"))[:10]
    description = str(answer["description"]).strip()
    searchable = description
    if text:
        searchable += " Text: " + text
    if amounts:
        searchable += " Numbers: " + ", ".join(amounts)

    conn.execute("DELETE FROM shots WHERE asset_id = ?", (asset["id"],))
    shot = conn.execute(
        """INSERT INTO shots (asset_id, start_seconds, end_seconds, classification, description, subjects, actions,
           camera_shot, analysis_status, ai_analysis_status, ai_model)
           VALUES (?, 0, 0, 'image', ?, ?, '[]', 'image', 'completed', 'completed', ?)""",
        (asset["id"], description, json.dumps([who] if who else [], ensure_ascii=False), model)).lastrowid
    conn.execute(
        """INSERT INTO frame_analyses (shot_id, timestamp_seconds, description, thumbnail_path, ai_description,
           ai_people, ai_actions, ai_environment, ai_camera_shot_type, ai_tags, ai_analysis_json, ai_model,
           ai_analysis_status) VALUES (?, 0, ?, ?, ?, ?, '[]', ?, 'image', ?, ?, ?, 'completed')""",
        (shot, description, str(jpg), searchable, json.dumps([who] if who else [], ensure_ascii=False),
         platform, json.dumps(tags + [category], ensure_ascii=False),
         json.dumps(answer, ensure_ascii=False), model))

    metadata = json.loads(asset["ai_metadata"] or "{}")
    metadata.update({
        "asset_id": asset["id"], "model": model,
        "overall_analysis": {
            "description": description, "main_subjects": [who] if who else [], "main_activities": [],
            "environments": [platform] if platform else [], "content_categories": [category],
            "search_tags": tags, "overall_content_type": "Image"},
        "image": {"category": category, "platform": platform, "who": who, "text": text, "amounts": amounts,
                  "date": str(answer.get("date") or "").strip()[:40],
                  "sentiment": str(answer.get("sentiment") or "").strip()[:20],
                  "item": str(answer.get("item") or "").strip()[:50],
                  "rating": answer.get("rating") if isinstance(answer.get("rating"), (int, float)) else
                  (_number(answer.get("rating"))),
                  "cutout": bool(answer.get("_cutout")), "version": IMAGE_VERSION},
        "folderx_classification": {
            "content_type": "Image", "topic": category, "folder": CATEGORIES[category].split("/", 1)[1],
            "category_dir": CATEGORIES[category], "environment": platform or "Unknown",
            "confidence": round(confidence, 2), "reason": f"image: {category}", "source": "image_summary",
            "model": model},
        "folderx_name": str(answer.get("filename") or "").strip()[:80],
    })
    conn.execute(
        """UPDATE assets SET ai_description = ?, ai_metadata = ?, scan_status = 'analyzed', pipeline_stage = 'analyzed',
           pipeline_error = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
        (description, json.dumps(metadata, ensure_ascii=False), asset["id"]))
    conn.commit()
    return category


def analyze_images(conn, assets, settings, cancelled=lambda: False, progress=None, log=print):
    """Describe and sort images, several at once (vision_parallel). Returns {category: count}."""
    model = settings["vision_model"]
    workers = max(1, int(settings.get("vision_parallel") or 1))
    counts, done = {}, [0]
    lock = threading.Lock()

    def work(asset):
        if cancelled():
            return asset, None, None
        jpg = config.FRAMES_DIR / str(asset["id"]) / "image.jpg"
        prepare(asset["original_path"], jpg)
        try:
            answer = describe(jpg, model)
        except Exception:
            answer = describe(jpg, model)      # one retry: small models sometimes return bad JSON
        answer["_cutout"] = has_transparency(asset["original_path"])
        return asset, jpg, answer

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, a) for a in assets]
        for future in as_completed(futures):
            try:
                asset, jpg, answer = future.result()
                if answer is not None:
                    category = save(conn, asset, jpg, answer, model)
                    counts[category] = counts.get(category, 0) + 1
            except Exception as error:
                asset = assets[futures.index(future)]
                log(f"  image failed: {asset['filename']}: {str(error)[:150]}")
                conn.execute("UPDATE assets SET pipeline_error = ? WHERE id = ?", (str(error)[:300], asset["id"]))
                conn.commit()
            with lock:
                done[0] += 1
                if progress:
                    progress(done[0], len(assets), asset["filename"])
    return counts



# --------------------------------------------------------------------- names and grouping

# Words that say nothing about what is in a picture or clip (used for images and videos).
VAGUE_WORDS = {"scene", "scenes", "image", "images", "photo", "photos", "picture", "pictures", "pic", "stuff",
               "thing", "things", "footage", "video", "videos", "clip", "clips", "shot", "shots", "content",
               "visual", "visuals", "misc", "various", "generic", "random", "general", "lifestyle", "moment",
               "moments", "vibe", "vibes", "aesthetic", "untitled", "screenshot", "screenshots"}
_CURRENCY = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "৳": "BDT", "₹": "INR", "¥": "JPY", "A$": "AUD",
             "C$": "CAD", "TK": "BDT", "TAKA": "BDT", "RS": "INR"}
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_NAME_STOP = {"mr", "mrs", "ms", "dr", "inc", "co", "llc", "ltd", "the", "company", "corp", "limited", "plc",
              "and", "of"}


def _tokens(text):
    """Words and numbers (keeps 1.2M and 4500), title-cased; vague words dropped."""
    out = []
    for token in re.findall(r"\d+(?:\.\d+)?[KkMmBb]?(?![A-Za-z])|[A-Za-z]+", str(text or "")):
        if token.lower() in VAGUE_WORDS:
            continue
        if token[0].isdigit():
            out.append(token.upper() if token[-1].isalpha() else token)
        else:
            keep = (token.isupper() and len(token) <= 5) or any(c.isupper() for c in token[1:])   # ABC, WhatsApp
            out.append(token if keep else token[:1].upper() + token[1:].lower())
    return out


def _section(text, max_words=5):
    return "-".join(_tokens(text)[:max_words])


def amount_text(value):
    """'$4,500.00' -> '4500-USD', '1.2M views' -> '1.2M-Views', '৳ 12,000' -> '12000-BDT'."""
    text = str(value or "").strip()
    if not text:
        return ""
    currency = ""
    for symbol, code in sorted(_CURRENCY.items(), key=lambda x: -len(x[0])):
        found = re.search(r"\b" + symbol + r"\b", text.upper()) if symbol.isalpha() else symbol in text
        if found:
            currency = code
            break
    code = re.search(r"\b(USD|EUR|GBP|BDT|INR|AUD|CAD|JPY)\b", text.upper())
    currency = code.group(1) if code else currency
    number = re.search(r"\d[\d,]*(?:\.\d+)?\s*[KkMmBb]?(?![A-Za-z])", text)
    if not number:
        return _section(text, 3)
    digits = number.group(0).replace(",", "").replace(" ", "")
    digits = re.sub(r"\.0+(?=[KkMmBb]?$)", "", digits)
    rest = [t for t in _tokens(text[number.end():]) if t.upper() not in _CURRENCY.values() and t.upper() not in _CURRENCY]
    parts = [digits.upper() if digits[-1].isalpha() else digits] + ([currency] if currency else []) + rest[:2]
    return "-".join(parts)


def month_text(value):
    """Any date the model read -> YYYY-MM (or YYYY when the month is unclear)."""
    text = str(value or "").lower()
    year = re.search(r"\b(20\d\d|19\d\d)\b", text)
    if not year:
        return ""
    for name, number in _MONTHS.items():
        if re.search(r"\b" + name, text):
            return f"{year.group(1)}-{number:02d}"
    iso = re.search(r"\b(20\d\d|19\d\d)[-/.](\d{1,2})\b", text)
    if iso and 1 <= int(iso.group(2)) <= 12:
        return f"{iso.group(1)}-{int(iso.group(2)):02d}"
    dmy = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d\d|19\d\d)\b", text)
    if dmy:
        a, b = int(dmy.group(1)), int(dmy.group(2))
        if a > 12 and 1 <= b <= 12:
            return f"{dmy.group(3)}-{b:02d}"      # day/month/year
        if b > 12 and 1 <= a <= 12:
            return f"{dmy.group(3)}-{a:02d}"      # month/day/year
    return year.group(1)


def build_name(metadata, width=None, height=None):
    """Filename (no number, no extension) from what was read in the image:
    Payment Proof  Client_What-Amount_YYYY-MM     ABC-Co_Cash-Receipt-500-USD_2026-10
    Client Review  Client_5-Star_Platform         John-Smith_5-Star_Fiverr
    Client Message Client_What_Platform           Acme-Dental_Thank-You-Message_WhatsApp
    Results        Platform_What-Number_YYYY-MM   YouTube_Subscriber-Growth-1.2M_2026-11
    others         concrete things seen           Man-Sitting-Park-Bench
    plus _Vertical for portrait images and _Cutout for see-through PNG/WebP."""
    info = metadata.get("image") or {}
    category = info.get("category") or "Other"
    who, platform, item = _section(info.get("who"), 4), _section(info.get("platform"), 3), _section(info.get("item"), 4)
    amounts = info.get("amounts") or []
    amount = amount_text(amounts[0]) if amounts else ""
    month = month_text(info.get("date"))
    rating = info.get("rating")
    if category == "Payment Proof":
        sections = [who or platform, "-".join(p for p in (item or "Payment", amount) if p), month,
                    platform if who and platform else ""]
    elif category == "Client Review":
        stars = f"{rating:g}-Star" if isinstance(rating, (int, float)) and 0 < rating <= 5 else (item or "Review")
        sections = [who or "Client", stars, platform]
    elif category == "Client Message":
        sections = [who or platform or "Client", item or "Message", platform if who else ""]
    elif category == "Results":
        sections = [platform or "Results", "-".join(p for p in (item, amount) if p), month]
    elif category == "Logo":
        sections = [who or platform or item or "Brand", "Logo"]
    elif category == "Website":
        site = platform or who
        page = item or _section(metadata.get("folderx_name"), 6)
        if site and page.lower().startswith(site.lower()):
            page = page[len(site):].strip("-")
        sections = [site or "Website", page or "Screen"]
    else:
        seen = _section(metadata.get("folderx_name"), 8) or item or _section(
            (metadata.get("overall_analysis") or {}).get("description"), 6)
        if category in ("Screenshot", "Document") and platform:
            if seen.lower().startswith(platform.lower()):
                seen = seen[len(platform):].strip("-")
            sections = [platform, seen or item]
        else:
            sections = [seen]
    if info.get("cutout"):
        sections.append("Cutout")
    if width and height and height > width * 1.1:
        sections.append("Vertical")
    name = "_".join(s for s in sections if s)
    return name[:80].rstrip("-_") or "Image"


def _client_key(who):
    words = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", str(who or "")) if w.lower() not in _NAME_STOP}
    return frozenset(w for w in words if len(w) > 1)


def group_folders(assets):
    """Same client/sender (or, without a name, same platform) seen more than once in a social proof
    category -> its own subfolder there. Returns {asset_id: subfolder name}."""
    result = {}
    by_category = {}
    for asset in assets:
        info = (json.loads(asset["ai_metadata"] or "{}").get("image") or {})
        if CATEGORIES.get(info.get("category"), "").startswith("07_"):
            by_category.setdefault(info["category"], []).append((asset, info))
    for category, items in by_category.items():
        # clients: names match when one is contained in the other ("ABC Co" ~ "Mr Z, ABC Co")
        clusters = []        # [keys:set(frozenset), members:list, names:list]
        for asset, info in items:
            key = _client_key(info.get("who"))
            if not key:
                continue
            for cluster in clusters:
                if any(key <= k or k <= key for k in cluster["keys"]):
                    cluster["keys"].add(key)
                    cluster["members"].append(asset["id"])
                    cluster["names"].append(info.get("who"))
                    break
            else:
                clusters.append({"keys": {key}, "members": [asset["id"]], "names": [info.get("who")]})
        for cluster in clusters:
            if len(cluster["members"]) >= 2:
                name = min(cluster["names"], key=lambda n: (len(_client_key(n)), len(n)))   # shortest form
                folder = _section(name, 4)
                for asset_id in cluster["members"]:
                    result[asset_id] = folder
        # no client name: same platform 3+ times
        platforms = {}
        for asset, info in items:
            if asset["id"] not in result and not _client_key(info.get("who")) and info.get("platform"):
                platforms.setdefault(_section(info["platform"], 3), []).append(asset["id"])
        for folder, members in platforms.items():
            if folder and len(members) >= 3:
                for asset_id in members:
                    result[asset_id] = folder
    # website / app screens: same site 2+ times -> its own subfolder (Website-Screens/Vyve)
    sites = {}
    for asset in assets:
        info = (json.loads(asset["ai_metadata"] or "{}").get("image") or {})
        if info.get("category") == "Website" and (info.get("platform") or info.get("who")):
            sites.setdefault(_section(info.get("platform") or info.get("who"), 3), []).append(asset["id"])
    for folder, members in sites.items():
        if folder and len(members) >= 2:
            for asset_id in members:
                result[asset_id] = folder
    return result
