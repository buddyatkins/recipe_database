import json

import httpx
import pytest

from conftest import save_recipe


def test_list_and_recipe(site, data):
    save_recipe(data, "stuck", title=None, main={"ingredients_from": None, "steps_from": "video", "complete": False,
                                                 "needs_attention": "No ingredients found in any source"})
    rows = httpx.get(site + "api/recipes").json()
    assert [(r["title"], r["clips"], r["sources"], bool(r["needs_attention"])) for r in rows] == [
        ("Honey rice", 2, ["Caption"], False), ("Recipe by cook", 2, ["Video"], True)]
    recipe = httpx.get(site + "api/recipes/rice").json()
    rice, honey, _ = recipe["steps"][0]["uses"]
    assert (rice["amount"], rice["said"]) == ("1 cup", ["Video says 2 cups"])
    assert (honey["amount"], honey["total"]) == (None, "2 tbsp")
    assert recipe["differences"] == ["Video also uses lime"]
    assert "secret" not in json.dumps(recipe)


@pytest.mark.parametrize("path", ["", "wrong/", "wrong/api/recipes", "test-ke/", "test-key2/", "api/recipes"])
def test_nothing_without_the_key(site, path):
    assert httpx.get(site.removesuffix("test-key/") + path).status_code == 404


def test_link_without_the_last_slash(site):
    assert httpx.get(site[:-1], follow_redirects=True).status_code == 200


@pytest.mark.parametrize("path", [
    "api/recipes/nope", "api/recipes/..", "api/recipes/%2e%2e%2frice", "media/rice/source.json", "media/rice/..%2frecipe.json",
    "media/%2e%2e/video", "media/rice/cover", "fonts/..%2fapp.py", "app.py", "data/rice/recipe.json"])
def test_other_files_are_refused(site, path):
    assert httpx.get(site + path).status_code == 404


def test_video_in_parts(site, clip_file):
    whole, url = clip_file.read_bytes(), site + "media/rice/video"
    size = len(whole)

    def part(value):
        reply = httpx.get(url, headers={"Range": value})
        return reply.status_code, reply.content, reply.headers.get("content-range")
    assert httpx.get(url).content == whole
    assert part("bytes=0-1") == (206, whole[:2], f"bytes 0-1/{size}")
    assert part("bytes=100-") == (206, whole[100:], f"bytes 100-{size - 1}/{size}")
    assert part("bytes=-10") == (206, whole[-10:], f"bytes {size - 10}-{size - 1}/{size}")
    assert part(f"bytes=5-{size * 2}")[1] == whole[5:]
    assert part(f"bytes={size}-")[0] == 416
    assert httpx.head(url).headers["content-length"] == str(size)


def note(site, body, **headers):
    origin = site.removesuffix("/test-key/")
    return httpx.post(site + "api/recipes/rice/note", content=body,
                      headers={"Content-Type": "application/json", "Origin": origin, **headers}).status_code


def test_note_is_saved_and_keeps_other_edits(site, data):
    edits = data / "rice" / "edits.json"
    edits.write_text('{"main_source": "caption"}')
    before = (data / "rice" / "recipe.json").read_bytes()
    assert note(site, '{"note": " less salt "}') == 200
    assert json.loads(edits.read_text()) == {"main_source": "caption", "note": "less salt"}
    assert httpx.get(site + "api/recipes/rice").json()["note"] == "less salt"
    assert (data / "rice" / "recipe.json").read_bytes() == before


def test_bad_notes_are_refused(site, data):
    good = '{"note": "x"}'
    assert note(site, good, Origin="http://evil.example") == 403
    assert note(site, good, **{"Content-Type": "text/plain"}) == 403
    assert note(site, json.dumps({"note": "x" * 5001})) == 400
    assert note(site, "x" * 40000) == 413
    assert note(site, "nonsense") == note(site, "[]") == note(site, '{"note": 1}') == 400
    assert httpx.post(site.replace("test-key", "wrong") + "api/recipes/rice/note", content=good).status_code == 404
    assert not (data / "rice" / "edits.json").exists()
