import json
import subprocess
from types import SimpleNamespace

import httpx
import pytest

import sources as s

URL = "https://www.instagram.com/reel/AbC_1-x/"


@pytest.fixture(autouse=True)
def no_speech_model(monkeypatch):
    monkeypatch.setattr(s, "_whisper", lambda: pytest.fail("the speech model must not load in tests"))


def make_video(path, *codec, seconds=3):
    """Red for the first second, then green, then blue."""
    colors = "".join(f"color={c}:s=108x192:d=1:r=10[{c}];" for c in ("red", "green", "blue")[:seconds])
    joined = "".join(f"[{c}]" for c in ("red", "green", "blue")[:seconds]) + f"concat=n={seconds}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_complex", colors + joined,
                    *(codec or ("-c:v", "libx264", "-pix_fmt", "yuv420p")), str(path)], check=True)
    return path


def color(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=1:1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], check=True, capture_output=True).stdout
    return ("red", "green", "blue")[max(range(3), key=lambda i: raw[i])]


# --- Posts ----------------------------------------------------------------

@pytest.mark.parametrize("url", [URL, "https://instagram.com/p/AbC_1-x", URL + "?igsh=abc",
                                 "https://www.instagram.com/some.cook/reel/AbC_1-x/"])
def test_post_links(url):
    assert s.post_id(url) == "AbC_1-x"


@pytest.mark.parametrize("url", ["https://example.com/reel/abc/", "https://www.instagram.com/some.cook/", "file:///reel/abc",
                                 "https://www.instagram.com/reel/../../etc/", "https://instagram.com.evil.com/reel/abc/"])
def test_other_links_are_not_posts(url):
    with pytest.raises(s.SourceError):
        s.post_id(url)


def downloader(calls, *codec, suffix=".mp4"):
    def download(url, folder, browser):
        calls.append(url)
        make_video(folder / f"AbC_1-x{suffix}", *codec)
        (folder / "AbC_1-x.jpg").write_bytes(b"cover")
        return {"channel": "cook", "description": "2 tbsp oil"}
    return download


def test_post_is_downloaded_once(tmp_path):
    calls = []
    post = s.add_post(URL, tmp_path, download=downloader(calls))
    again = s.add_post(URL, tmp_path, download=downloader(calls))
    assert len(calls) == 1 and again == post == s.load(tmp_path / "AbC_1-x")
    assert (post["creator"], post["caption"], post["cover"]) == ("cook", "2 tbsp oil", "AbC_1-x.jpg")
    assert [x["kind"] for x in post["sources"]] == ["caption", "video"]
    assert post["duration"] == pytest.approx(3, abs=0.2)
    assert not [p for p in (tmp_path / "AbC_1-x").iterdir() if p.name.startswith(".") or p.suffix == ".tmp"]


def test_other_video_formats_are_converted(tmp_path):
    s.add_post(URL, tmp_path, download=downloader([], "-c:v", "libvpx-vp9", suffix=".webm"))
    found = s._probe(tmp_path / "AbC_1-x" / "AbC_1-x.mp4")
    assert (found["codec"], found["pixels"]) == ("h264", "yuv420p")


@pytest.mark.parametrize("message, kind", [
    ("ERROR: Requested content is not available, rate-limit reached or login required", s.InstagramBlocked),
    ("ERROR: HTTP Error 429: Too Many Requests", s.InstagramBlocked),
    ("ERROR: Unable to extract video url", s.SourceError)])
def test_download_errors(tmp_path, monkeypatch, message, kind):
    import yt_dlp

    def fail(self, url):
        raise yt_dlp.utils.DownloadError(message)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fail)
    with pytest.raises(s.SourceError) as error:
        s.add_post(URL, tmp_path)
    assert error.type is kind


def test_by_hand_after_a_failed_download(tmp_path):
    def fail(*_):
        raise s.InstagramBlocked("no")
    with pytest.raises(s.InstagramBlocked):
        s.add_post(URL, tmp_path, download=fail)
    recording = make_video(tmp_path / "recording.mov")
    post = s.add_by_hand(URL, "1 cup rice", recording, tmp_path)
    assert [x["kind"] for x in post["sources"]] == ["caption", "video"]
    assert post["sources"][0]["text"] == "1 cup rice"
    assert post["cover"] == "frames/0001.jpg"
    assert recording.exists()


def test_pasted_text_is_added_to_the_caption(tmp_path):
    s.add_post(URL, tmp_path, download=downloader([]))
    s.add_by_hand(URL, "Fry it.", data=tmp_path)
    post = s.add_by_hand(URL, "Fry it.", data=tmp_path)
    assert post["sources"][0]["text"] == "2 tbsp oil\n\nFry it."
    assert post["caption"] == "2 tbsp oil"


def test_by_hand_needs_something(tmp_path):
    with pytest.raises(s.SourceError):
        s.add_by_hand(URL, " ", data=tmp_path)


# --- Video ----------------------------------------------------------------

def test_frame_numbers_are_seconds(tmp_path):
    frames = s.sample_frames(make_video(tmp_path / "v.mp4"), tmp_path)
    assert [f["frame"] for f in frames][:3] == [0, 1, 2]
    assert [color(tmp_path / f["file"]) for f in frames][:3] == ["red", "green", "blue"]


def test_video_is_read_again_only_when_it_changes(tmp_path):
    calls = []

    def speech(video):
        calls.append(video)
        return [{"start": 0, "end": 1, "text": "Add oil."}, {"start": 1, "end": 2, "text": "Stir."}]
    make_video(tmp_path / "x.mp4")
    post = s.prepare(tmp_path, {**s._post("x", URL, None), "video": "x.mp4"}, speech)
    assert post["sources"][0]["text"] == "Add oil. Stir."
    post["sources"][0]["on_screen"] = [{"frame": 1, "text": "2 tbsp"}]
    post = s.prepare(tmp_path, post, speech)
    assert len(calls) == 1 and post["sources"][0]["on_screen"]
    make_video(tmp_path / "x.mp4", seconds=2)
    post = s.prepare(tmp_path, post, speech)
    assert len(calls) == 2 and not post["sources"][0]["on_screen"]


def test_sound_is_decoded_for_whisper(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64:d=2", "-f", "lavfi", "-i",
                    "sine=d=2", "-c:a", "aac", "-pix_fmt", "yuv420p", str(video)], check=True)
    sound = s._sound(video)
    assert sound.dtype == "float32" and len(sound) == pytest.approx(32000, rel=0.05) and abs(sound).max() > 0.05


def test_silent_video_has_no_speech(tmp_path):
    assert s.transcribe(make_video(tmp_path / "v.mp4")) == []


@pytest.mark.parametrize("certainty, texts", [(1.0, ["Add oil."]), (0.35, [])])
def test_words_invented_from_music_are_dropped(monkeypatch, certainty, texts):
    segments = [SimpleNamespace(start=0, end=1, text=" Add oil.", avg_logprob=-0.2),
                SimpleNamespace(start=1, end=2, text=" Hello", avg_logprob=-1.4)]
    model = SimpleNamespace(transcribe=lambda *_, **__: (segments, SimpleNamespace(language_probability=certainty)))
    monkeypatch.setattr(s, "_whisper", lambda: model)
    monkeypatch.setattr(s, "_probe", lambda video: {"audio": "aac"})
    monkeypatch.setattr(s, "_sound", lambda video: None)
    assert [x["text"] for x in s.transcribe("v.mp4")] == texts


def test_failed_write_keeps_the_old_file(tmp_path):
    path = tmp_path / "source.json"
    s.write_json(path, {"a": 1})
    with pytest.raises(TypeError):
        s.write_json(path, {"a": object()})
    assert json.loads(path.read_text()) == {"a": 1}


# --- Web pages ------------------------------------------------------------

RECIPE = """<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@type": "Recipe",
"name": "Garlic pasta", "recipeYield": "4 servings", "recipeIngredient": ["2 tbsp olive oil", "6 garlic cloves"],
"recipeInstructions": [{"@type": "HowToStep", "text": "Fry the garlic."}, {"@type": "HowToStep", "text": "Add pasta."}]}
</script></head><body><p>My life story</p></body></html>"""


def test_page_with_recipe_data():
    page = s.read_page(RECIPE, "https://cook.example/pasta")
    assert page["structured"] and page["confirmed"] is False
    assert page["text"] == "Garlic pasta\nServes: 4 servings\n\n2 tbsp olive oil\n6 garlic cloves\n\nFry the garlic.\nAdd pasta."


def test_page_without_recipe_data():
    page = s.read_page("<nav>Menu</nav><script>x()</script><h1>Pasta</h1><ul><li><b>2 tbsp</b> oil</li><li>salt</li></ul>",
                       "https://cook.example/pasta")
    assert not page["structured"] and page["text"] == "Pasta\n2 tbsp oil\nsalt"


def fetch(handler, url="https://cook.example/a", check=lambda url: None):
    return s.fetch_page(url, httpx.MockTransport(handler), check)


def test_page_follows_redirects():
    def site(request):
        return httpx.Response(302, headers={"location": "/b"}) if request.url.path == "/a" else httpx.Response(200, html="hi")
    assert fetch(site) == ("hi", "https://cook.example/b")


def test_redirect_to_the_home_network_is_rejected():
    def site(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
    with pytest.raises(s.SourceError, match="not a public website"):
        fetch(site, check=lambda url: "cook.example" in url or s._check_address(url))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/a", "javascript:alert(1)", "https://", "http://127.0.0.1/",
                                 "http://192.168.1.1/", "http://[::1]/", "http://169.254.169.254/", "https://me@example.com/"])
def test_unsafe_links_are_rejected(url):
    with pytest.raises(s.SourceError):
        s.fetch_page(url, httpx.MockTransport(lambda r: pytest.fail("must not be requested")))


def test_page_limits(monkeypatch):
    with pytest.raises(s.SourceError, match="404"):
        fetch(lambda r: httpx.Response(404))
    with pytest.raises(s.SourceError, match="Not a web page"):
        fetch(lambda r: httpx.Response(200, content=b"x", headers={"content-type": "video/mp4"}))
    with pytest.raises(s.SourceError, match="redirects"):
        fetch(lambda r: httpx.Response(302, headers={"location": "/a"}))

    def slow(request):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(s.SourceError, match="too long"):
        fetch(slow)
    monkeypatch.setattr(s, "PAGE_LIMIT", 10)
    with pytest.raises(s.SourceError, match="too large"):
        fetch(lambda r: httpx.Response(200, html="x" * 11))
    monkeypatch.setattr(s, "PAGE_LIMIT", 100)
    monkeypatch.setattr(s, "PAGE_TIMEOUT", -1)
    with pytest.raises(s.SourceError, match="too long"):
        fetch(lambda r: httpx.Response(200, html="drip"))


@pytest.mark.parametrize("caption, links", [
    ("𝐅𝐔𝐋𝐋 𝐑𝐄𝐂𝐈𝐏𝐄\n𝐃𝐫𝐯𝐞𝐠𝐚𝐧𝐛𝐥𝐨𝐠 𝐝𝐨𝐭 𝐜𝐨𝐦 (𝐋𝐈𝐍𝐊 𝐈𝐍 𝐌𝐘 𝐁𝐈𝐎)", ["https://drveganblog.com"]),
    ("Full recipe: https://cook.example/Garlic-Pasta?x=1.", ["https://cook.example/Garlic-Pasta?x=1"]),
    ("see www.cook.com/Pasta, and www.cook.com/Pasta", ["https://www.cook.com/Pasta"]),
    ("write to me@cook.com or @cook.com on instagram.com/cook", []),
    ("Add a dot of butter. Comment RECIPE", [])])
def test_links_in_captions(caption, links):
    assert s.find_links(caption) == links


def test_page_is_unused_until_confirmed(tmp_path):
    s.add_by_hand(URL, "Pasta", data=tmp_path)
    folder = tmp_path / "AbC_1-x"

    def confirmed():
        return [x["confirmed"] for x in s.load(folder)["sources"] if x["kind"] == "web_page"]
    with pytest.raises(s.SourceError):
        s.confirm_page(folder)
    s.add_page(folder, "u", lambda url: (RECIPE, url))
    assert confirmed() == [False]
    s.confirm_page(folder)
    s.add_by_hand(URL, "More", data=tmp_path)
    assert confirmed() == [True]
    s.add_page(folder, "other", lambda url: (RECIPE, url))
    assert confirmed() == [False]


def test_the_checked_address_is_the_one_used():
    def site(request):
        assert (request.url.host, request.headers["host"]) == ("93.184.215.14", "cook.example")
        assert request.extensions["sni_hostname"] == "cook.example"
        return httpx.Response(200, html="hi")
    assert fetch(site, check=lambda url: "93.184.215.14") == ("hi", "https://cook.example/a")


def test_redirect_without_a_location():
    with pytest.raises(s.SourceError, match="answered 304"):
        fetch(lambda r: httpx.Response(304))


def test_failed_speech_never_means_a_second_download(tmp_path, monkeypatch):
    calls, prepare = [], s.prepare

    def fail(*_):
        raise s.SourceError("no model")
    monkeypatch.setattr(s, "prepare", fail)
    with pytest.raises(s.SourceError):
        s.add_post(URL, tmp_path, download=downloader(calls))
    monkeypatch.setattr(s, "prepare", prepare)
    assert s.add_post(URL, tmp_path, download=downloader(calls))["caption"] == "2 tbsp oil" and len(calls) == 1
