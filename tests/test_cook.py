"""The cook view in a real browser, at phone size. Uses the installed Chrome."""

import json
import time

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


def until(page, script, wanted=True):
    """Wait for a value on the page. The page's own policy blocks Playwright's wait_for_function."""
    for _ in range(80):
        if (value := page.evaluate(script)) == wanted:
            return
        time.sleep(0.05)
    raise AssertionError(f"{script} is {value}, not {wanted}")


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
    page.route("**/fonts/*", lambda route: route.abort())  # the phone's own font is wider
    page.reload()
    page.set_viewport_size({"width": width, "height": 640})
    page.get_by_role("link", name="Honey rice").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Start cooking").click()
    expect(page.locator("video")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for name in ("Back", "Next"):
        assert page.get_by_role("link", name=name).bounding_box()["height"] >= 48


# --- Timers ---------------------------------------------------------------

@pytest.fixture
def timed(page, data):
    """A recipe with times in its second step, and a clock the test controls."""
    recipe = json.loads((data / "rice" / "recipe.json").read_text())
    recipe["steps"][1]["text"] = "🔥 Simmer for 10 to 12 minutes, then rest 5 minutes."
    (data / "rice" / "recipe.json").write_text(json.dumps(recipe))
    page.clock.install()
    page.reload()
    open_step(page, 2)
    return page


def test_timer_survives_steps_and_reload(timed):
    page = timed
    page.get_by_role("button", name="10 to 12 minutes").click()
    page.get_by_role("button", name="10 to 12 minutes").click()
    timer = page.locator(".timer")
    expect(timer).to_have_count(1)
    expect(timer).to_contain_text("Step 2, 10 to 12 minutes")
    expect(page.get_by_text("It may not ring")).to_be_visible()
    page.locator(".timer-notice button").click()
    expect(page.get_by_text("It may not ring")).to_have_count(0)
    page.clock.run_for(61_000)
    page.get_by_role("link", name="Next").click()
    expect(timer).to_contain_text("8:5")
    page.reload()
    expect(timer).to_contain_text("8:5")
    page.clock.fast_forward(12 * 60_000)
    expect(timer).to_contain_text("Time's up, 3 min ago")
    timer.get_by_role("link").click()
    expect(page.get_by_text("Step 2 of 3")).to_be_visible()
    timer.get_by_role("button", name="OK").click()
    page.reload()
    expect(page.get_by_text("Step 2 of 3")).to_be_visible()
    expect(timer).to_have_count(0)


def test_timer_rings_and_stops(timed):
    page = timed
    page.evaluate("""() => { window.tones = 0; const start = OscillatorNode.prototype.start;
        OscillatorNode.prototype.start = function (...a) { window.tones++; return start.apply(this, a); }; }""")
    page.get_by_role("button", name="5 minutes", exact=True).click()
    until(page, "sound && sound.state === 'running'")
    page.clock.run_for(290_000)
    assert page.evaluate("tones") == 0
    page.get_by_role("button", name="All ingredients").click()
    page.clock.run_for(15_000)
    assert page.evaluate("tones") > 0
    expect(page.get_by_role("dialog")).to_be_hidden()
    page.clock.run_for(70_000)
    quiet = page.evaluate("tones")
    page.clock.run_for(10_000)
    assert page.evaluate("tones") == quiet  # it doesn't ring forever


def test_stopping_a_timer_takes_two_taps(timed):
    page = timed
    page.get_by_role("button", name="5 minutes", exact=True).click()
    page.get_by_role("button", name="10 to 12 minutes").click()
    expect(page.locator(".timer")).to_have_count(2)
    page.locator(".timer").first.get_by_role("button").click()
    page.get_by_role("button", name="Stop it?").click()
    expect(page.locator(".timer")).to_have_count(1)
    expect(page.locator(".timer")).to_contain_text("10 to 12 minutes")


# --- Adjusting a clip -----------------------------------------------------

TIMES = "[...document.querySelectorAll('.top span')].map(x => x.textContent).filter(t => /s$/.test(t)).slice(-2)"


def test_adjust_save_cancel_and_reset(page):
    open_step(page, 1)
    page.get_by_role("link", name="Adjust clip").click()
    until(page, TIMES, ["1.0s", "2.0s"])
    page.get_by_role("button", name="Start earlier by 0.5 seconds").click()
    page.get_by_role("link", name="Cancel").click()
    page.get_by_role("link", name="Adjust clip").click()
    until(page, TIMES, ["1.0s", "2.0s"])
    page.get_by_role("button", name="End later by 1 seconds").click()
    page.get_by_role("button", name="End later by 1 seconds").click()  # stops at the end of the video
    page.get_by_role("button", name="Start later by 0.5 seconds").click()
    until(page, TIMES, ["1.5s", "3.0s"])
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    page.reload()
    page.get_by_role("link", name="Adjust clip").click()
    until(page, TIMES, ["1.5s", "3.0s"])
    page.get_by_role("button", name="Reset").click()
    until(page, TIMES, ["1.0s", "2.0s"])


def test_adjust_with_the_current_moment(page):
    open_step(page, 1)
    page.get_by_role("link", name="Adjust clip").click()
    page.get_by_label("Look through the video").fill("0.4")
    until(page, "!player.seeking && Math.abs(player.currentTime - 0.4) < 0.05")
    page.get_by_role("button", name="Start at the current moment").click()
    until(page, TIMES, ["0.4s", "2.0s"])
    until(page, "!player.paused && player.currentTime > 0.5")


def test_adjust_keeps_changes_when_saving_fails(page):
    open_step(page, 1)
    page.get_by_role("link", name="Adjust clip").click()
    page.get_by_role("button", name="Start later by 0.5 seconds").click()
    page.context.set_offline(True)
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Not saved.")).to_be_visible()
    until(page, TIMES, ["1.5s", "2.0s"])
    page.context.set_offline(False)
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Step 1 of 3")).to_be_visible()


# --- Switching versions ---------------------------------------------------

def test_use_this_version_and_go_back(page, ai):
    ai.hold.clear()
    page.get_by_role("link", name="Honey rice").click()
    page.get_by_role("link", name="Video", exact=True).click()
    page.get_by_role("button", name="Use this version").click()
    page.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Use this version").click()
    page.get_by_role("button", name="Yes, switch").click()
    expect(page.get_by_text("Matching clips...")).to_be_visible()
    page.get_by_role("link", name="Start cooking").click()
    expect(page.get_by_text("Cook it all.")).to_be_visible()
    expect(page.get_by_text("Matching clips...")).to_be_visible()
    ai.hold.set()
    expect(page.locator("video")).to_be_visible(timeout=8000)
    page.get_by_role("link", name="Back").click()
    page.get_by_role("button", name="Go back to the automatic choice").click()
    expect(page.get_by_text("Drizzle with honey.")).to_be_visible()
    expect(page.get_by_text("3 steps · 2 clips")).to_be_visible()


def test_failed_matching_offers_retry(page, ai):
    ai.broken = True
    page.get_by_role("link", name="Honey rice").click()
    page.get_by_role("link", name="Video", exact=True).click()
    page.get_by_role("button", name="Use this version").click()
    page.get_by_role("button", name="Yes, switch").click()
    expect(page.get_by_text("Couldn't match clips.")).to_be_visible(timeout=8000)
    ai.broken = False
    page.get_by_role("button", name="Retry").click()
    expect(page.get_by_text("1 step · 1 clip")).to_be_visible(timeout=8000)


def test_clips_found_while_the_sheet_is_open_appear_after_it(page, ai):
    ai.hold.clear()
    page.get_by_role("link", name="Honey rice").click()
    page.get_by_role("link", name="Video", exact=True).click()
    page.get_by_role("button", name="Use this version").click()
    page.get_by_role("button", name="Yes, switch").click()
    page.get_by_role("link", name="Start cooking").click()
    page.get_by_role("button", name="All ingredients").click()
    ai.hold.set()
    for _ in range(160):
        if page.evaluate("stale"):
            break
        time.sleep(0.05)
    page.get_by_role("button", name="Close").click()
    expect(page.locator("video")).to_be_visible()
