"""Gets everything a recipe is made from: posts, web pages, speech and frames.

Each post has a folder, data/<post id>/, with the video, its frames and
source.json:

{"id", "url", "creator", "caption", "fetched", "video", "video_fingerprint",
 "duration", "cover", "sources": [...]}

`sources` uses the shapes in recipe.py, without the "recipe" part. The video
source also has "transcript" ([{"start", "end", "text"}]) and "frames"
([{"frame", "file"}]), where a frame's number is its time in seconds.
"""

import functools
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

DATA = Path(__file__).parent / "data"
WHISPER_MODEL = "large-v3-turbo"
PAGE_TIMEOUT = 20  # seconds, for the whole page
PAGE_LIMIT = 5_000_000  # bytes
MAX_REDIRECTS = 5


class SourceError(Exception):
    """Something couldn't be fetched or read. The message is for the owner."""


class InstagramBlocked(SourceError):
    """Instagram wants a login or a pause. Stop. Never retry automatically."""


# --- Files ----------------------------------------------------------------

def write_json(path, value):
    """Write to a temporary name, then rename, so a failure keeps the old file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def load(folder):
    path = Path(folder) / "source.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def fingerprint(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _run(*command):
    try:
        return subprocess.run([str(c) for c in command], check=True, capture_output=True, text=True).stdout
    except FileNotFoundError:
        raise SourceError(f"{command[0]} is not installed") from None
    except subprocess.CalledProcessError as error:
        detail = (error.stderr.strip().splitlines() or ["no details given"])[-1]
        raise SourceError(f"{command[0]} failed: {detail}") from None


# --- Instagram ------------------------------------------------------------

def post_id(url):
    parts = urlsplit(url.strip())
    match = re.match(r"/(?:[\w.]+/)?(?:reels?|p|tv)/([\w-]+)/?$", parts.path)
    if parts.scheme not in ("http", "https") or parts.hostname not in ("instagram.com", "www.instagram.com") or not match:
        raise SourceError(f"Not an Instagram post link: {url}")
    return match[1]


_BLOCKED = re.compile(r"log ?in|cookies|rate.?limit|challenge|checkpoint|\b(?:401|403|429)\b|too many requests", re.I)


def _download(url, folder, browser=None):
    """Download one post into `folder` and return its details."""
    import yt_dlp

    options = {
        # Instagram's standard file is H.264 with sound, which every phone plays.
        "format": "b[ext=mp4]/bv*[vcodec^=avc1]+ba[ext=m4a]/b",
        "outtmpl": str(folder / "%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
        "writethumbnail": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 1,
        "extractor_retries": 0,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    if browser:  # reads the login from the browser and saves nothing
        options["cookiesfrombrowser"] = (browser,)
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            return downloader.extract_info(url)
    except yt_dlp.utils.DownloadError as error:
        message = str(error).removeprefix("ERROR: ")
        if _BLOCKED.search(message):
            raise InstagramBlocked(f"Instagram refused, so stop here for now: {message}") from None
        raise SourceError(f"Couldn't download the post: {message}") from None


def add_post(url, data=DATA, browser=None, download=_download):
    """Fetch a post, unless it is already here, and prepare it."""
    name = post_id(url)
    folder = Path(data) / name
    old = load(folder)
    if old and old.get("video") and (folder / old["video"]).exists():
        return prepare(folder, old)

    saved = folder / f"{name}.info.json"
    if saved.exists() and (folder / f"{name}.mp4").exists():  # from the first download test
        info = json.loads(saved.read_text(encoding="utf-8"))
    else:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder, prefix=".download-") as temporary:
            info = download(url, Path(temporary), browser)
            files = [p for p in Path(temporary).iterdir() if p.suffix != ".part"]
            videos = [p for p in files if p.suffix in (".mp4", ".mov", ".webm", ".mkv")]
            if len(videos) != 1:
                raise SourceError("The post has no single video. Add it by hand.")
            _playable(videos[0], folder / f"{name}.mp4")
            for picture in files:
                if picture.suffix in (".jpg", ".jpeg", ".webp", ".png"):
                    os.replace(picture, folder / f"{name}{picture.suffix}")
    post = _post(name, url, old)
    post.update(creator=info.get("channel") or info.get("uploader"), caption=info.get("description") or "",
                video=f"{name}.mp4")
    write_json(folder / "source.json", post)  # so a failure below never means asking Instagram again
    return prepare(folder, post)


def add_by_hand(url, text=None, video=None, data=DATA):
    """The fallback: pasted text, a screen recording, or both.

    Pasted text is added to the caption, so nothing already there is lost.
    """
    name = post_id(url)
    folder = Path(data) / name
    if not (text and text.strip()) and not video:
        raise SourceError("Give some text, a video, or both.")
    if video and not Path(video).is_file():
        raise SourceError(f"No such video: {video}")
    folder.mkdir(parents=True, exist_ok=True)
    post = _post(name, url, load(folder))
    if text and text.strip() and text.strip() not in post.get("pasted", []):
        post["pasted"] = post.get("pasted", []) + [text.strip()]
    if video:
        _playable(Path(video), folder / f"{name}.mp4")
        post["video"] = f"{name}.mp4"
    return prepare(folder, post)


def _post(name, url, old):
    return old or {"id": name, "url": url.strip(), "creator": None, "caption": "",
                   "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "video": None, "video_fingerprint": None, "duration": None, "cover": None, "sources": []}


# --- Video ----------------------------------------------------------------

def _probe(video):
    details = json.loads(_run("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", video))
    streams = details.get("streams", [])
    picture = next((s for s in streams if s["codec_type"] == "video"), None)
    if picture is None:
        raise SourceError(f"{Path(video).name} has no picture")
    return {"duration": float(details["format"]["duration"]), "codec": picture["codec_name"],
            "pixels": picture.get("pix_fmt"), "audio": next((s["codec_name"] for s in streams if s["codec_type"] == "audio"), None)}


def _playable(original, target):
    """Put an H.264 MP4 at `target`, converting only if needed. Keeps `original`."""
    found = _probe(original)
    temporary = target.with_name(f".{target.stem}.tmp.mp4")
    ready = found["codec"] == "h264" and found["pixels"] == "yuv420p" and found["audio"] in (None, "aac")
    how = ["-c", "copy"] if ready else ["-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p",
                                        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:a", "aac"]
    try:
        _run("ffmpeg", "-v", "error", "-y", "-i", original, "-map", "0:v:0", "-map", "0:a:0?", *how,
             "-movflags", "+faststart", temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def sample_frames(video, folder):
    """One small picture per second in folder/frames. Returns [{"frame", "file"}]."""
    target = folder / "frames"
    with tempfile.TemporaryDirectory(dir=folder, prefix=".frames-") as temporary:
        # round=up makes picture n the last one shown at or before n seconds.
        _run("ffmpeg", "-v", "error", "-i", video, "-vf",
             "fps=1:start_time=0:round=up,scale=540:960:force_original_aspect_ratio=decrease",
             "-start_number", "0", "-q:v", "3", Path(temporary) / "%04d.jpg")
        names = sorted(p.name for p in Path(temporary).glob("*.jpg"))
        if not names:
            raise SourceError("No frames could be read from the video")
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        for name in names:
            os.replace(Path(temporary) / name, target / name)
    return [{"frame": int(Path(n).stem), "file": f"frames/{n}"} for n in names]


@functools.cache
def _whisper():
    from faster_whisper import WhisperModel

    try:
        # The model is public, so never send a Hugging Face login saved on this computer.
        return WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", use_auth_token=False)
    except Exception as error:  # download, disk and model errors have no shared type
        raise SourceError(f"Couldn't load the speech model: {str(error).splitlines()[0]}") from error


def _sound(video):
    """The audio as Whisper wants it: one channel, 16,000 samples a second."""
    import numpy

    with tempfile.TemporaryDirectory() as temporary:
        raw = Path(temporary) / "sound.raw"
        _run("ffmpeg", "-v", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", raw)
        return numpy.fromfile(raw, dtype=numpy.float32)


def transcribe(video):
    """Speech with its times, worked out on this computer."""
    if not _probe(video)["audio"]:
        return []
    # The filter skips music and silence, where Whisper tends to make words up.
    segments, info = _whisper().transcribe(_sound(video), vad_filter=True, condition_on_previous_text=False)
    # What is left of the music can still produce a phrase in a random language.
    # Real speech in the test posts scored 1.0 here, and an invented phrase 0.35.
    if info.language_probability < 0.5:
        return []
    return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
            for s in segments if s.text.strip() and s.avg_logprob > -1]


def prepare(folder, post, transcriber=transcribe):
    """Rebuild a post's sources and save source.json.

    A web page and anything already read from the same video are kept.
    """
    folder = Path(folder)
    old = {s["kind"]: s for s in post["sources"]}
    sources = []
    text = "\n\n".join(t for t in [post.get("caption", "").strip(), *post.get("pasted", [])] if t)
    if text:
        sources.append({"kind": "caption", "url": post["url"], "text": text})
    if "web_page" in old:
        sources.append(old["web_page"])
    if post.get("video"):
        video = folder / post["video"]
        mark = fingerprint(video)
        if "video" in old and post["video_fingerprint"] == mark and (folder / "frames").is_dir():
            sources.append(old["video"])
        else:
            post = {**post, "video_fingerprint": mark, "duration": _probe(video)["duration"]}
            spoken = transcriber(video)
            sources.append({"kind": "video", "url": post["url"], "text": " ".join(s["text"] for s in spoken),
                            "transcript": spoken, "frames": sample_frames(video, folder), "on_screen": []})
        frames = sources[-1]["frames"]
        pictures = [p.name for p in sorted(folder.glob(f"{post['id']}.*")) if p.suffix in (".jpg", ".jpeg", ".webp", ".png")]
        post = {**post, "cover": pictures[0] if pictures else frames[len(frames) // 2]["file"]}
    post = {**post, "sources": sources}
    write_json(folder / "source.json", post)
    return post


# --- Web pages ------------------------------------------------------------

_DOMAIN = r"(?:[a-z0-9-]+\.)+(?:com|net|org|co\.uk|co|blog|recipes|kitchen|food|io|me|ca|au|uk|eu|de|fr|it)"


def find_links(caption):
    """Web addresses written in a caption, including "myblog dot com".

    These are suggestions. The owner confirms the page before it is used.
    """
    text = unicodedata.normalize("NFKC", caption)
    text = re.sub(r"\s*[(\[]?\bdot\b[)\]]?\s*(?=[a-z])", ".", text, flags=re.I)
    links = []
    for match in re.finditer(rf"https?://[^\s<>\"']+|(?<![@\w.-]){_DOMAIN}\b(?:/[^\s<>\"']*)?", text, re.I):
        link = match[0].rstrip(".,;:!?)]}")
        if not re.match(r"https?://", link, re.I):
            host, slash, path = link.partition("/")
            link = f"https://{host.lower()}{slash}{path}"
        host = urlsplit(link).hostname or ""
        if link not in links and not re.search(r"(^|\.)instagram\.com$", host):
            links.append(link)
    return links


def _check_address(url):
    """Allow only public web addresses, so a link can't reach the home network. Returns one to connect to."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        raise SourceError(f"Only ordinary web links work: {url}")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError, UnicodeError):
        raise SourceError(f"Can't find {parts.hostname}") from None
    if not all(ipaddress.ip_address(a[4][0].partition("%")[0]).is_global for a in found):
        raise SourceError(f"{parts.hostname} is not a public website")
    return min(found, key=lambda a: a[0] != socket.AF_INET)[4][0]


def fetch_page(url, transport=None, check=_check_address):
    """Return (html, final address). Limits the time, size and redirects."""
    deadline = time.monotonic() + PAGE_TIMEOUT
    headers = {"User-Agent": "Mozilla/5.0 (compatible; recipe-reader)", "Accept": "text/html"}
    try:
        with httpx.Client(transport=transport, headers=headers, timeout=10, trust_env=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                address, target = check(url), httpx.URL(url)
                # Connect to the address just checked. Looking the name up again could give another one.
                there = target.copy_with(host=address) if isinstance(address, str) else target
                with client.stream("GET", there, headers={"Host": target.netloc.decode()},
                                   extensions={"sni_hostname": target.raw_host.decode()}) as response:
                    if response.has_redirect_location:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code != 200:
                        raise SourceError(f"The site answered {response.status_code} for {url}")
                    if "html" not in response.headers.get("content-type", "html"):
                        raise SourceError(f"Not a web page: {url}")
                    body = bytearray()
                    for chunk in response.iter_bytes(65536):
                        body += chunk
                        if len(body) > PAGE_LIMIT:
                            raise SourceError(f"The page is too large: {url}")
                        if time.monotonic() > deadline:
                            raise SourceError(f"The page took too long: {url}")
                    return body.decode(response.encoding or "utf-8", errors="replace"), url
            raise SourceError(f"Too many redirects: {url}")
    except httpx.TimeoutException:
        raise SourceError(f"The page took too long: {url}") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise SourceError(f"Couldn't open {url}: {error}") from None


def read_page(html, url):
    """Turn a page into a source. Uses the site's own recipe data when present."""
    from bs4 import BeautifulSoup
    from recipe_scrapers import scrape_html

    def field(name):
        try:
            return getattr(recipe, name)()
        except Exception:  # each site's scraper fails in its own way
            return None

    try:
        recipe = scrape_html(html, org_url=url, supported_only=False)
    except Exception:
        recipe = None
    ingredients = [str(i).strip() for i in (recipe and field("ingredients")) or [] if str(i).strip()]
    steps = [str(s).strip() for s in (recipe and field("instructions_list")) or [] if str(s).strip()]
    if ingredients and steps:
        servings = field("yields")
        head = [t for t in (field("title"), f"Serves: {servings}" if servings else None) if t]
        text = "\n\n".join(["\n".join(head), "\n".join(ingredients), "\n".join(steps)])
    else:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "template", "nav", "header", "footer", "form", "svg"]):
            tag.decompose()
        # Only blocks break lines, so "<b>2 tbsp</b> butter" stays together.
        for tag in soup(["p", "li", "br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "ul", "ol"]):
            tag.insert_before("\n")
            tag.insert_after("\n")
        lines = [" ".join(line.split()) for line in soup.get_text().split("\n")]
        text = "\n".join(line for line in lines if line)
    if not text.strip():
        raise SourceError(f"No text found on {url}")
    return {"kind": "web_page", "url": url, "text": text.strip(),
            "structured": bool(ingredients and steps), "confirmed": False}


def add_page(folder, url, fetch=fetch_page):
    """Save a page as a source. It stays unused until the owner confirms it."""
    post = load(folder)
    if post is None:
        raise SourceError("Add the post first.")
    page = read_page(*fetch(url))
    _save_page(folder, post, page)
    return page


def confirm_page(folder):
    post = load(folder)
    page = next((s for s in post["sources"] if s["kind"] == "web_page"), None) if post else None
    if page is None:
        raise SourceError("There is no web page to confirm.")
    _save_page(folder, post, {**page, "confirmed": True})


def _save_page(folder, post, page):
    order = ("caption", "web_page", "video")
    sources = [s for s in post["sources"] if s["kind"] != "web_page"] + [page]
    post["sources"] = sorted(sources, key=lambda s: order.index(s["kind"]))
    write_json(Path(folder) / "source.json", post)
