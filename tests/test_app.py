import json
from types import SimpleNamespace

import pytest

import app
import model
import sources

SCHEMA = model._object(name=model.TEXT, amount=model.MAYBE_TEXT)


def reply(answer=None, **change):
    result = {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "tool_use",
              "structured_output": answer, **change}
    return lambda message, schema: '{"type": "system"}\nnoise\n' + json.dumps(result)


def test_good_answer():
    assert model.ask("x", SCHEMA, reply({"name": "oil", "amount": None})) == {"name": "oil", "amount": None}


@pytest.mark.parametrize("run", [
    lambda *_: "", lambda *_: '{"type": "assistant"}', reply(None), reply({"name": "oil"}), reply({"name": 1, "amount": None}),
    reply({"name": "oil", "amount": None, "more": 1}), reply({"name": True, "amount": None}),
    reply({"name": "oil", "amount": None}, is_error=True, result="limit reached"),
    reply({"name": "oil", "amount": None}, subtype="error_max_turns"),
    reply({"name": "oil", "amount": None}, stop_reason="refusal"),
    reply({"name": "oil", "amount": None}, stop_reason="max_tokens")])
def test_bad_answers_are_rejected(run):
    with pytest.raises(model.ModelError):
        model.ask("x", SCHEMA, run)


def test_call_has_no_tools_and_never_uses_an_api_key(monkeypatch):
    seen = {}

    def fake(command, **options):
        seen.update(options, command=command)
        return SimpleNamespace(stdout="")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(model.subprocess, "run", fake)
    model._run({}, SCHEMA)
    assert "ANTHROPIC_API_KEY" not in seen["env"] and "PATH" in seen["env"]
    assert seen["command"][seen["command"].index("--tools") + 1] == ""


@pytest.mark.parametrize("steps", [[1], [1, 1], [1, 2, 3], [1, 3]])
def test_clip_answers_must_cover_every_step_once(steps):
    clips = [{"step": n, "start": None, "end": None, "confidence": "low"} for n in steps]
    with pytest.raises(model.ModelError):
        model.match_clips(None, [{"text": "a"}, {"text": "b"}], {"frames": [], "transcript": []}, 9, lambda *_: {"clips": clips})


# --- Processing -----------------------------------------------------------

def ing(id, name, amount=None):
    return {"id": id, "name": name, "amount": amount, "passage": amount and f"{amount} {name}", "frame": None}


class FakeAI:
    def __init__(self, fail=None):
        self.fail, self.calls = fail, []

    def _call(self, name):
        self.calls.append(name)
        if name == self.fail:
            raise model.ModelError("cut off")

    def read_screen(self, folder, source):
        self._call("read_screen")
        return []

    def extract(self, source, folder):
        self._call("extract")
        steps = [{"text": t, "uses": []} for t in ("Fry the rice.", "Serve.")]
        if source["kind"] == "caption":
            return {"servings": None, "ingredients": [ing("i1", "rice", "1 cup"), ing("i2", "oil", "9 tbsp")], "steps": steps}
        return {"servings": None, "ingredients": [ing("i1", "rice")], "steps": steps}

    def pair(self, main, other):
        self._call("pair")
        return [("i1", "i1"), ("i2", None)]

    def match_clips(self, folder, steps, video, duration):
        self._call("match_clips")
        return [{"start": 1, "end": 3, "confidence": "high"}, {"start": 4, "end": 5, "confidence": "low"}]


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "post"
    folder.mkdir()
    video = {"kind": "video", "text": "", "transcript": [], "frames": [], "on_screen": []}
    page = {"kind": "web_page", "text": "wrong page", "confirmed": False}
    sources.write_json(folder / "source.json", {
        "id": "post", "url": "u", "creator": "c", "cover": None, "duration": 9, "video_fingerprint": "f",
        "sources": [{"kind": "caption", "text": "1 cup rice, 2 tbsp oil"}, page, video]})
    return folder


def test_process(folder):
    ai = FakeAI()
    made = app.process(folder, ai)
    assert made == json.loads((folder / "recipe.json").read_text())
    assert [i["amount"] for i in made["ingredients"]] == ["1 cup", None]  # the source doesn't say 9 tbsp
    assert [s["clip"] for s in made["steps"]] == [{"start": 1, "end": 3}, None]
    assert [(d["source"], d["kind"]) for d in made["differences"]] == [("video", "missing from other")]
    assert ai.calls.count("extract") == 2  # not the unconfirmed page
    app.process(folder, ai)
    assert ai.calls.count("read_screen") == 1


@pytest.mark.parametrize("step", ["read_screen", "extract", "pair", "match_clips"])
def test_failed_ai_call_keeps_the_old_recipe(folder, step):
    (folder / "recipe.json").write_text("old")
    (folder / "edits.json").write_text("{}")
    with pytest.raises(model.ModelError):
        app.process(folder, FakeAI(step))
    assert (folder / "recipe.json").read_text() == "old" and (folder / "edits.json").read_text() == "{}"


def test_version_chosen_while_processing_is_kept(folder):
    ai = FakeAI()
    match = ai.match_clips

    def choose_meanwhile(*args):
        (folder / "edits.json").write_text('{"main_source": "video"}')
        return match(*args)
    ai.match_clips = choose_meanwhile
    made = app.process(folder, ai)
    assert made["main"]["steps_from"] == "video" and not made["unmatched"] and made["steps"][0]["clip"]
    assert ai.calls.count("match_clips") == 2


def test_adding_a_page_never_asks_instagram_again(tmp_path, monkeypatch):
    link = "https://www.instagram.com/reel/abc/"
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.setattr(sources, "add_post", lambda *_: pytest.fail("contacted Instagram"))
    monkeypatch.setattr(sources, "add_page", lambda folder, url: {"text": folder.name})
    sources.add_by_hand(link, "1 cup rice", data=tmp_path)
    app._add(SimpleNamespace(link=link, page="https://cook.example/", text=None, video=None))


# --- Scoring --------------------------------------------------------------

def test_amount_score():
    want = [ing("", "olive oil", "2 tbsp"), ing("", "oil", "1 tsp"), ing("", "salt"), ing("", "rice", "1 cup"),
            ing("", "flour", "1 cup"), {**ing("", "lime"), "optional": True}]
    got = [ing("", "oil", "1 teaspoon"), ing("", "olive oil", "3 tbsp"), ing("", "sea salt", "1 tsp"), ing("", "rice"), ing("", "egg", "1")]
    result = app.score_amounts(want, got)
    assert result["right"] == 1
    assert result["wrong"] == ["olive oil: 3 tbsp, expected 2 tbsp", "salt: 1 tsp, expected None"]
    assert result["missing"] == ["rice: 1 cup", "flour"] and result["extra"] == ["egg"]


def marked(start, end, **k):
    return {"text": "x", "start": start, "end": end, **k}


def clip(start=None, end=None):
    return {"clip": None if start is None else {"start": start, "end": end}}


@pytest.mark.parametrize("want, found, matches, right, visible, false", [
    ([marked(0, 4)], [clip(2, 6)], [[0]], 1, 1, 0),  # exactly half inside
    ([marked(0, 4)], [clip(3, 6)], [[0]], 0, 1, 0),
    ([marked(0, 4)], [clip()], [[0]], 0, 1, 0),
    ([marked(0, 4)], [clip(0, 4)], [[]], 0, 1, 0),  # right time, wrong step
    ([marked(0, 4), marked(4, 8)], [clip(0, 8)], [[0], [0]], 2, 2, 0),  # merged
    ([marked(0, 4), marked(4, 8)], [clip(0, 4)], [[0], [0]], 1, 2, 0),
    ([marked(0, 9)], [clip(), clip(5, 9)], [[0, 1]], 1, 1, 0),  # split
    ([marked(0, 4, may_be_empty=True)], [clip()], [[0]], 0, 0, 0),
    ([marked(0, 4, may_be_empty=True)], [clip(7, 9)], [[0]], 0, 1, 0),
    ([marked(None, None)], [clip(1, 2)], [[0]], 0, 0, 1),
    ([marked(0, 4), marked(None, None)], [clip(0, 4)], [[0], [0]], 1, 1, 0)])
def test_clip_score(want, found, matches, right, visible, false):
    result = app.score_clips(want, found, matches)
    assert (result["right"], result["visible"], len(result["false_clips"])) == (right, visible, false)
