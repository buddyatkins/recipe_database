import subprocess
import threading

import pytest

import app
import model
import sources

KEY = "test-key"


def ing(id, name, amount=None):
    return {"id": id, "name": name, "amount": amount, "passage": None, "frame": None}


def use(id, amount=None):
    return {"ingredient": id, "amount": amount, "passage": None, "frame": None}


def save_recipe(data, id="rice", **change):
    folder = data / id
    folder.mkdir()
    listed = [ing("a", "rice", "1 cup"), ing("b", "honey", "2 tbsp"), ing("c", "<script>document.title='bad'</script>")]
    steps = [
        {"text": "Stir the rice & <img src=x onerror=\"document.title='bad'\"> honey.", "uses": [use("a"), use("b"), use("c")],
         "clip": {"start": 1, "end": 2}},
        {"text": "Drizzle with honey.", "uses": [use("b")], "clip": None},
        {"text": "Serve.", "uses": [], "clip": {"start": 2, "end": 3}}]
    video = {"title": "Rice", "ingredients": [ing("x", "rice", "2 cups")], "steps": [{"text": "Cook it all.", "uses": []}], "flags": []}
    recipe = {"id": id, "url": "https://www.instagram.com/reel/rice/", "creator": "cook", "cover": None, "video": "f" * 64,
              "duration": 3, "title": "Honey rice", "servings": "2 people", "ingredients": listed, "steps": steps, "flags": [],
              "main": {"ingredients_from": "caption", "steps_from": "caption", "complete": True, "needs_attention": None},
              "checked": {"caption": {"title": "Honey rice", "servings": "2 people", "ingredients": listed, "steps": steps, "flags": []}, "video": video},
              "differences": [{"source": "video", "kind": "different", "ingredient": "rice", "id": "a", "main_amount": "1 cup", "other_amount": "2 cups"},
                              {"source": "video", "kind": "missing from main", "ingredient": "lime", "id": None, "main_amount": None, "other_amount": None}],
              **change}
    sources.write_json(folder / "recipe.json", recipe)
    sources.write_json(folder / "source.json", {"id": id, "video": "v.mp4", "video_fingerprint": "f" * 64, "cover": None, "secret": 1, "duration": 3,
                        "sources": [{"kind": "caption"}, {"kind": "video"}]})
    return folder


@pytest.fixture(scope="session")
def clip_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("video") / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=180x320:d=3:r=10", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)], check=True)
    return path


@pytest.fixture
def data(tmp_path, clip_file):
    folder = save_recipe(tmp_path)
    (folder / "v.mp4").write_bytes(clip_file.read_bytes())
    return tmp_path


class FakeAI:
    """Matches one clip per step. Clear `hold` to make it wait."""
    def __init__(self):
        self.hold, self.broken, self.calls = threading.Event(), False, 0
        self.hold.set()

    def pair(self, main, other):
        return []

    def match_clips(self, folder, steps, video, duration):
        self.calls += 1
        self.hold.wait(10)
        if self.broken:
            raise model.ModelError("cut off")
        return [{"start": 0, "end": 1, "confidence": "high"} for _ in steps]


@pytest.fixture
def ai():
    return FakeAI()


@pytest.fixture
def site(data, ai):
    server = app.make_server(data, KEY, ("127.0.0.1", 0), ai)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/{KEY}/"
    server.shutdown()
    server.server_close()
