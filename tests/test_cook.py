"""The cook view in a real browser, at phone size. Uses the installed Chrome."""

import pytest
from playwright.sync_api import expect, sync_playwright

from conftest import save_recipe


@pytest.fixture(scope="module")
def chrome():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def page(chrome, site):
    context = chrome.new_context(viewport={"width": 390, "height": 760}, has_touch=True)
    context.set_default_timeout(4000)
    page = context.new_page()
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.goto(site)
    yield page
    context.close()
    assert page.errors == []


def open_step(page, n):
    page.get_by_role("link", name="Honey rice").click()
    page.get_by_role("link", name="Start cooking").click()
    for i in range(1, n):
        page.get_by_role("link", name="Next").click()
    expect(page.get_by_text(f"Step {n} of 3")).to_be_visible()


def test_cook_through(page):
    page.get_by_role("link", name="Honey rice").click()
    expect(page.get_by_text("2 people · 3 steps · 2 clips")).to_be_visible()
    expect(page.get_by_text("Video also uses lime")).to_be_visible()
    page.get_by_role("link", name="Start cooking").click()
    expect(page.locator("video")).to_be_visible()
    expect(page.locator("li", has_text="rice")).to_contain_text("1 cup")
    expect(page.get_by_text("Video says 2 cups")).to_be_visible()
    expect(page.get_by_text("honey: amount for this step not stated")).to_be_visible()
    expect(page.get_by_text("2 tbsp in the whole recipe")).to_be_visible()
    page.get_by_role("link", name="Next").click()
    expect(page.get_by_text("No matching clip found")).to_be_visible()
    expect(page.locator("video")).to_have_count(0)
    page.get_by_role("link", name="Next").click()
    page.get_by_role("link", name="Finish").click()
    page.get_by_label("Anything to change next time?").fill("less honey")
    page.get_by_role("button", name="Save note").click()
    expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    page.get_by_role("link", name="All recipes").click()
    page.get_by_role("link", name="Honey rice").click()
    expect(page.get_by_text("less honey")).to_be_visible()


def test_recipe_text_is_never_run_as_html(page):
    open_step(page, 1)
    expect(page.get_by_text("<img src=x onerror=")).to_be_visible()
    expect(page.get_by_text("<script>document.title='bad'</script>").first).to_be_visible()
    assert page.title() == "Cookbook"


def test_clip_loops_inside_its_time(page):
    open_step(page, 1)
    expect(page.locator("video")).not_to_have_js_property("currentTime", 0)
    times = page.evaluate("""async () => { const v = document.querySelector('video'), seen = [];
        for (let i = 0; i < 50; i++) { seen.push(v.currentTime); await new Promise(r => setTimeout(r, 40)); } return seen; }""")
    assert 0.9 <= min(times) and max(times) <= 2.15
    assert any(b < a - 0.5 for a, b in zip(times, times[1:])), "never went back to the start"


def test_clip_gets_bigger_and_smaller(page):
    open_step(page, 1)
    video = page.locator("video")
    assert video.bounding_box()["height"] <= 380
    video.click()
    assert video.bounding_box()["height"] == 760
    video.click()
    assert video.bounding_box()["height"] <= 380


def test_back(page):
    open_step(page, 2)
    page.get_by_role("link", name="Back").click()
    expect(page.get_by_text("Step 1 of 3")).to_be_visible()
    page.get_by_role("link", name="Back").click()
    expect(page.get_by_role("heading", name="Honey rice")).to_be_visible()


def test_reload_and_resume(page):
    open_step(page, 2)
    page.reload()
    expect(page.get_by_text("Step 2 of 3")).to_be_visible()
    page.goto(page.url.split("#")[0])
    page.get_by_role("link", name="Honey rice").click()
    expect(page.get_by_role("link", name="Start over")).to_be_visible()
    page.get_by_role("link", name="Resume step 2").click()
    expect(page.get_by_text("Step 2 of 3")).to_be_visible()


def test_ingredients_sheet_keeps_the_step(page):
    open_step(page, 2)
    page.get_by_role("button", name="All ingredients").click()
    sheet = page.get_by_role("dialog")
    expect(sheet.locator("li.now")).to_have_count(1)
    expect(sheet.locator("li.now")).to_contain_text("honey")
    sheet.get_by_role("button", name="Close").click()
    expect(sheet).to_be_hidden()
    expect(page.get_by_text("Step 2 of 3")).to_be_visible()


def test_cooking_continues_when_the_computer_is_gone(page):
    open_step(page, 1)
    page.context.set_offline(True)
    page.get_by_role("link", name="Next").click()
    expect(page.get_by_text("Drizzle with honey.")).to_be_visible()
    page.get_by_role("link", name="Next").click()
    page.get_by_role("link", name="Finish").click()
    page.get_by_label("Anything").fill("keep me")
    page.get_by_role("button", name="Save note").click()
    expect(page.get_by_text("Not saved.")).to_be_visible()
    page.get_by_role("link", name="All recipes").click()
    expect(page.get_by_text("Can't reach your computer")).to_be_visible()
    page.context.set_offline(False)
    page.get_by_role("button", name="Retry").click()
    open_step(page, 3)
    page.get_by_role("link", name="Finish").click()
    expect(page.get_by_label("Anything")).to_have_value("keep me")


def test_broken_video_keeps_the_text(page, data):
    good = (data / "rice" / "v.mp4").read_bytes()
    (data / "rice" / "v.mp4").write_bytes(b"not a video")
    open_step(page, 1)
    expect(page.get_by_text("Video unavailable.")).to_be_visible()
    expect(page.get_by_text("Stir the rice")).to_be_visible()
    assert good


def test_looking_at_a_version_changes_nothing(page, data):
    before = (data / "rice" / "recipe.json").read_bytes()
    page.get_by_role("link", name="Honey rice").click()
    page.get_by_role("link", name="Video", exact=True).click()
    expect(page.get_by_text("Cook it all.")).to_be_visible()
    page.get_by_role("link", name="Back to the recipe").click()
    expect(page.get_by_text("Drizzle with honey.")).to_be_visible()
    assert (data / "rice" / "recipe.json").read_bytes() == before and not (data / "rice" / "edits.json").exists()


def test_sideways_puts_the_clip_beside_the_text(page):
    open_step(page, 1)
    page.set_viewport_size({"width": 760, "height": 390})
    video, text = page.locator("video").bounding_box(), page.locator(".instruction").bounding_box()
    assert video["x"] + video["width"] <= text["x"] and video["height"] > 300
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_empty_and_stuck_recipes(page, data):
    save_recipe(data, "stuck", title="Mystery", main={"ingredients_from": None, "steps_from": "video", "complete": False,
                                                      "needs_attention": "No ingredients found in any source"})
    page.reload()
    expect(page.get_by_role("heading", name="Needs attention")).to_be_visible()
    page.get_by_role("link", name="Mystery").click()
    expect(page.get_by_text("Add the missing part")).to_be_visible()
    expect(page.get_by_role("link", name="Start cooking")).to_have_count(0)
    for folder in ("rice", "stuck"):
        (data / folder / "recipe.json").unlink()
    page.goto(page.url.split("#")[0])
    expect(page.get_by_text("No recipes yet")).to_be_visible()


@pytest.mark.parametrize("width", [320, 390])
def test_nothing_is_cut_off_sideways(page, width):
    page.set_viewport_size({"width": width, "height": 640})
    page.get_by_role("link", name="Honey rice").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Start cooking").click()
    expect(page.locator("video")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for name in ("Back", "Next"):
        assert page.get_by_role("link", name=name).bounding_box()["height"] >= 48
