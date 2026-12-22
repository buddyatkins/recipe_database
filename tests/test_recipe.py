import copy

import pytest

import recipe as r


def ing(id, name, amount=None, passage=None, frame=None):
    return {"id": id, "name": name, "amount": amount, "passage": passage, "frame": frame}


def use(id, amount=None, passage=None):
    return {"ingredient": id, "amount": amount, "passage": passage, "frame": None}


def step(text, *uses):
    return {"text": text, "uses": list(uses)}


def source(kind="caption", text="", ingredients=(), steps=(), **extra):
    return {"kind": kind, "text": text, **extra,
            "recipe": {"servings": extra.get("servings"), "ingredients": list(ingredients), "steps": list(steps)}}


def supported(name, amount, text, passage=None, others=()):
    return r.amount_supported(name, amount, passage or text, text, others)


# --- Amounts the source does give -----------------------------------------

@pytest.mark.parametrize("name, amount, text", [
    ("butter", "2 tbsp", "two tablespoons of butter"),
    ("butter", "2 tbsp", "2 Tbsp. butter"),
    ("milk", "1/2 cup", "half a cup of milk"),
    ("milk", "½ cup", "0.5 cups milk"),
    ("milk", "1 1/2 cups", "one and a half cups of milk"),
    ("milk", "1½ cups", "1-1/2 cups milk"),
    ("milk", "1.5 cups", "a cup and a half of milk"),
    ("milk", "3/4 cup", "three quarters of a cup of milk"),
    ("flour", "1000 g", "1,000g flour"),
    ("butter", "2 tbsp", "𝟐 𝐭𝐛𝐬𝐩 𝐛𝐮𝐭𝐭𝐞𝐫"),
    ("butter", "2 tbsp", "Butter: 2 tbsp"),
    ("butter", "2 tbsp", "butter (2 tbsp)"),
    ("butter", "4 tbsp (56 g)", "4 tbsp butter (56 g)"),
    ("butter", "2 tbsp", "2 TBSP\nBUTTER"),
    ("salt", "a pinch", "a generous pinch of salt and pepper"),
    ("pepper", "a pinch", "a generous pinch of salt and pepper"),
    ("onion", "1", "chop an onion"),
    ("chickpeas", "2 cans (15 oz)", "2 cans (15 oz each) chickpeas"),
    # Lines from the real test posts.
    ("shrimp", "1/2 lb", "½ lb shrimp"),
    ("garlic cloves, minced", "2", "2 garlic cloves, minced"),
    ("garlic", "2 cloves", "2 garlic cloves, minced"),
    ("cold butter", "4 tbsp", "4 tbsp cold butter"),
    ("red pepper flakes", "to taste", "Red pepper flakes to taste"),
    ("butternut squash", "2-2 1/2 lb", "1 medium-large butternut squash (2-2 1/2 lb)"),
    ("unsalted butter", "4 tbsp (56 g)", "4 tbsp (56 g) unsalted butter"),
    ("maple syrup", "2 1/2 tbsp", "2-1/2 tbsp maple syrup"),
    ("paprika", "1/4-1/2 tsp", "1/4-1/2 tsp paprika"),
    ("chickpeas", "15 oz", "1 can (15 oz) chickpeas, drained and rinsed"),
    ("chicken thighs", "340 g (12 oz)", "340 g (12 oz) boneless, skinless chicken thighs"),
    ("gochujang", "1 tbsp + 2 tsp", "27 g (1 tbsp + 2 tsp) gochujang"),
    ("coconut milk", "¾ cup + 2 tbsp", "210 g (¾ cup + 2 tbsp) unsweetened coconut milk"),
    ("garlic cloves", "4-5", "4-5 freshly minced garlic cloves, and 1 tbsp honey"),
    ("oil from the cooked garlic", "1 tbsp", "1 tbsp oil from the cooked garlic"),
    ("bone in, skin on chicken thighs", "2 lb", "2 lb bone-in, skin-on chicken thighs"),
    ("boneless, skinless chicken thighs", "340 g", "340 g boneless, skinless chicken thighs"),
    ("onion", "a giant", "one pepper and a giant onion, and it does not"),
    ("tomato paste", "a lot of", "smoked paprika, a lot of tomato paste"),
    ("ears of corn", "7-8", "Pack it nice and tight with 7-8 ears of corn"),
    ("cream", "1 cup", "Pour one cup of cream around the corn"),
])
def test_supported_amounts(name, amount, text):
    assert supported(name, amount, text)


# --- Amounts the source doesn't give --------------------------------------

@pytest.mark.parametrize("name, amount, text", [
    ("oil", "2 tbsp", "2 tbsp butter and 1 tbsp oil"),
    ("butter", "1 tbsp", "2 tbsp butter, 1 tbsp oil"),
    ("oil", "2 tbsp", "Butter 2 tbsp, oil 1 tbsp"),
    ("oil", "2 tbsp", "2 tbsp butter and oil"),
    ("salt", "1 tbsp", "Salt, 1 tbsp oil"),
    ("salt", "2 tbsp", "Butter 2 tbsp. Salt to finish"),
    ("butter", "2 tbsp", "2 tbsp peanut butter"),
    ("garlic", "1 tsp", "1 tsp garlic powder"),
    ("chicken", "1 cup", "1 cup chicken stock"),
    ("olive oil", "2 tbsp", "2 tbsp oil"),
    ("butter", "2 tbsp", "2 tsp butter"),
    ("butter", "2", "2 tbsp butter"),
    ("garlic", "4", "4-5 garlic cloves"),
    ("milk", "1 cup", "1 cup plus 2 tbsp milk"),
    ("milk", "1 cup", "a cup and a half of milk"),
    ("chickpeas", "15 oz", "2 cans (15 oz each) chickpeas"),
    ("butter", "1/2", "add half the butter"),
    ("butter", "2 tbsp", "add some butter"),
    ("butter", "2 tbsp or more", "2 tbsp butter"),
    ("butter", "to taste", "butter"),
    ("oil", "1 tbsp", "salt\n1 tbsp\noil"),
    ("oil", "1 tbsp", "1 tbsp butter\noil"),
    ("tomato paste", "1", "a lot of tomato paste"),
    ("garlic", "", "2 garlic cloves"),
])
def test_unsupported_amounts(name, amount, text):
    assert not supported(name, amount, text)


def test_passage_must_be_in_the_source():
    assert not supported("oil", "2 tbsp", "some oil", passage="2 tbsp oil")
    assert not supported("oil", "2 tbsp", "2 tbsp oil", passage=" ")


@pytest.mark.parametrize("text", ["1 1/2 tsp salt", "1½ tsp salt"])
def test_passage_cannot_cut_a_number_short(text):
    assert not supported("salt", "1/2 tsp", text, passage="1/2 tsp salt")


def test_passage_cannot_start_inside_a_number():
    assert not supported("oil", "2 tbsp", "12 tbsp oil", passage="2 tbsp oil")


def test_passage_may_flatten_line_breaks():
    assert supported("oil", "1 tbsp", "2 tbsp butter\n1 tbsp oil", passage="2 tbsp butter 1 tbsp oil")


# --- Checking a source ----------------------------------------------------

def test_unsupported_amount_becomes_not_stated_and_is_flagged():
    original = source(text="2 tbsp butter and 1 tbsp oil", ingredients=[
        ing("a", "butter", "2 tbsp", "2 tbsp butter"),
        ing("b", "oil", "2 tbsp", "2 tbsp butter and 1 tbsp oil")])
    before = copy.deepcopy(original)
    checked = r.check_source(original)
    assert [i["amount"] for i in checked["ingredients"]] == ["2 tbsp", None]
    assert [(f["ingredient"], f["claimed"]) for f in checked["flags"]] == [("oil", "2 tbsp")]
    assert original == before


def test_on_screen_amount_is_checked_against_its_own_frame():
    screens = [{"frame": 3, "text": "2 tbsp\nhoney"}, {"frame": 9, "text": "enjoy"}]
    checked = r.check_source(source("video", "add the honey", on_screen=screens, ingredients=[
        ing("a", "honey", "2 tbsp", "2 tbsp honey", frame=3),
        ing("b", "honey", "2 tbsp", "2 tbsp honey", frame=9)]))
    assert [i["amount"] for i in checked["ingredients"]] == ["2 tbsp", None]


def check_step(text, source_text, names):
    checked = r.check_source(source(text=source_text, steps=[step(text)],
                                    ingredients=[ing(n, n) for n in names]))
    return checked["steps"][0]["text"], len(checked["flags"])


def test_amounts_in_step_text_are_checked():
    text = "Mix 3 tablespoons olive oil and 1 tbsp honey, then bake at 425F for 35 minutes."
    names = ["olive oil", "honey"]
    assert check_step("Whisk 3 tbsp olive oil with 1 tbsp honey.", text, names) == (
        "Whisk 3 tbsp olive oil with 1 tbsp honey.", 0)
    assert check_step("Whisk 1 tbsp olive oil with 1 tbsp honey.", text, names) == (
        "Whisk [not stated] olive oil with 1 tbsp honey.", 1)
    assert check_step("Bake at 425°F for 35 min.", text, names) == ("Bake at 425°F for 35 min.", 0)
    assert check_step("Bake at 375°F for 40 minutes.", text, names) == (
        "Bake at [not stated] for [not stated].", 2)


def test_step_amount_for_an_unlisted_ingredient_is_checked():
    assert check_step("Add 2 tbsp vinegar.", "2 tbsp honey", ["honey"])[1] == 1
    assert check_step("Add 2 tsp onion powder.", "2 tsp onion powder", ["honey"])[1] == 0


def test_plain_counts_in_steps_are_left_alone():
    assert check_step("Cut into 4 pieces, one by one.", "cut it up", ["honey"])[1] == 0


def test_step_text_keeps_its_original_characters():
    assert check_step("Sauté ½ tsp salt — Then add 9 tbsp honey!", "½ tsp salt", ["salt", "honey"])[0] == (
        "Sauté ½ tsp salt — Then add [not stated] honey!")


def test_step_ingredient_amounts_are_checked():
    checked = r.check_source(source(text="Fry in 1 tbsp oil.", ingredients=[ing("a", "oil")], steps=[
        step("Fry.", use("a", "1 tbsp", "1 tbsp oil"), use("a", "3 tbsp", "1 tbsp oil"), use("zz", "1 cup", "x"))]))
    assert [u["amount"] for u in checked["steps"][0]["uses"]] == ["1 tbsp", None]
    assert len(checked["flags"]) == 2


@pytest.mark.parametrize("text, kept", [
    ("Rice bowl (2 people)", True), ("2 tbsp oil, serves 4", False), ("2 tbsp oil", False)])
def test_servings_are_checked(text, kept):
    assert (r.check_source(source(text=text, servings="2"))["servings"] == "2") is kept


# --- Choosing the main recipe ---------------------------------------------

def checked(amounts, total, steps):
    return {"ingredients": [ing(str(n), f"item {n}", "1 cup" if n < amounts else None) for n in range(total)],
            "steps": [step(f"step {n}") for n in range(steps)]}


@pytest.mark.parametrize("sources, ingredients, steps, complete", [
    ({"video": checked(4, 4, 9), "caption": checked(2, 4, 1)}, "caption", "caption", True),
    ({"caption": checked(1, 4, 3), "web_page": checked(4, 4, 3)}, "web_page", "web_page", True),
    ({"caption": checked(4, 4, 0), "video": checked(0, 4, 5)}, "caption", "video", False),
    ({"caption": checked(1, 3, 2), "video": checked(1, 5, 2)}, "video", "caption", False),
    ({"video": checked(0, 3, 2), "web_page": checked(0, 3, 2)}, "web_page", "web_page", False),
])
def test_main_recipe_choice(sources, ingredients, steps, complete):
    main = r.choose_main(sources)
    assert (main["ingredients_from"], main["steps_from"], main["complete"]) == (ingredients, steps, complete)
    assert main["needs_attention"] is None


@pytest.mark.parametrize("sources, reason", [
    ({"caption": checked(2, 2, 0)}, "No steps found in any source"),
    ({"caption": checked(0, 0, 2)}, "No ingredients found in any source"),
    ({}, "No ingredients or steps found in any source")])
def test_recipe_needs_attention(sources, reason):
    assert r.choose_main(sources)["needs_attention"] == reason


def test_owner_can_switch_the_main_recipe():
    both = {"caption": checked(3, 3, 3), "video": checked(0, 3, 3), "web_page": checked(3, 3, 0)}
    assert r.choose_main(both, "video")["ingredients_from"] == "video"
    assert r.choose_main(both, "web_page")["steps_from"] == "caption"  # it has no steps


def test_unconfirmed_web_page_is_never_used():
    page = source("web_page", "1 cup rice", [ing("a", "rice", "1 cup", "1 cup rice")], [step("Cook.")])
    assert r.build_recipe([page])["main"]["needs_attention"]
    assert r.build_recipe([{**page, "confirmed": True}])["main"]["complete"]


def test_unsupported_amounts_do_not_count_as_complete():
    caption = source("caption", "rice", [ing("a", "rice", "1 cup", "1 cup rice")], [step("Cook.")])
    assert not r.build_recipe([caption])["main"]["complete"]


def test_two_source_recipe_links_steps_to_the_ingredient_list():
    caption = source("caption", "½ lb shrimp\n4 tbsp cold butter", [
        ing("c1", "shrimp", "½ lb", "½ lb shrimp"), ing("c2", "cold butter", "4 tbsp", "4 tbsp cold butter")])
    video = source("video", "melt the butter, then add the noodles", [ing("v1", "butter"), ing("v2", "noodles")],
                   [step("Melt the butter.", use("v1")), step("Add the noodles.", use("v2"))])
    recipe = r.build_recipe([caption, video])
    assert (recipe["main"]["ingredients_from"], recipe["main"]["steps_from"]) == ("caption", "video")
    assert r.step_amounts(recipe) == [
        [{"name": "cold butter", "amount": "4 tbsp", "total": None, "all": True}],
        [{"name": "noodles", "amount": None, "total": None, "all": False}]]


def test_step_amounts_above_the_total_are_flagged():
    text = "2 tbsp oil. Heat 1 tbsp oil. Add 3 tsp oil. Finish with 2 tbsp oil."
    a, b, c = use("a", "1 tbsp", "1 tbsp oil"), use("a", "3 tsp", "3 tsp oil"), use("a", "2 tbsp", "2 tbsp oil")
    oil = [ing("a", "oil", "2 tbsp", "2 tbsp oil")]
    assert not r.build_recipe([source(text=text, ingredients=oil, steps=[step("x", a), step("y", b)])])["flags"]
    flags = r.build_recipe([source(text=text, ingredients=oil, steps=[step("x", a), step("y", c)])])["flags"]
    assert [f["reason"] for f in flags] == ["more than the total of 2 tbsp"]


# --- Comparing sources ----------------------------------------------------

@pytest.mark.parametrize("main, other, kind", [
    ("4 tbsp", "1/4 cup", None),
    ("1 lb", "450 g", None),
    ("4 tbsp (56 g)", "55 g", None),
    ("to taste", "To taste", None),
    ("2 tbsp", "1 tbsp", "different"),
    ("1 cup", "200 g", "not comparable"),
    ("2 cloves", "2", None),
    ("2 cloves", "1 tsp", "not comparable"),
    (None, "1 tbsp", "only other states it"),
    ("1 tbsp", None, None),
])
def test_amount_differences(main, other, kind):
    found = r.compare([ing("a", "x", main)], [ing("b", "x", other)], [("a", "b")])
    assert [d["kind"] for d in found] == ([kind] if kind else [])


def test_missing_ingredients():
    found = r.compare([ing("a", "honey", "1 tbsp")], [ing("b", "lime")], [("a", None), (None, "b"), ("?", "?")])
    assert [(d["kind"], d["ingredient"]) for d in found] == [
        ("missing from other", "honey"), ("missing from main", "lime")]


# --- What a step shows ----------------------------------------------------

def shown(ingredient, *steps):
    return [(row["amount"], row["total"]) for rows in
            r.step_amounts({"ingredients": [ingredient], "steps": list(steps)}) for row in rows]


HONEY = ing("h", "honey", "2 tbsp")


def test_single_use_shows_the_full_amount():
    assert shown(HONEY, step("Stir in the honey.", use("h"))) == [("2 tbsp", None)]


def test_several_uses_show_not_stated_with_the_total():
    assert shown(HONEY, step("Add honey.", use("h")), step("Add honey.", use("h"))) == [(None, "2 tbsp")] * 2


def test_a_stated_step_amount_is_used():
    assert shown(HONEY, step("Add honey.", use("h", "1 tbsp")), step("Add honey.", use("h"))) == [
        ("1 tbsp", None), (None, "2 tbsp")]


@pytest.mark.parametrize("text", [
    "Add half the honey.", "Add some honey.", "Add the honey, reserving a little.", "Add half of it."])
def test_partial_use_blocks_the_full_amount(text):
    assert shown(HONEY, step(text, use("h"))) == [(None, "2 tbsp")]


def test_a_later_step_using_the_rest_blocks_the_full_amount():
    assert shown(HONEY, step("Add honey.", use("h")), step("Drizzle the remaining honey."))[0] == (None, "2 tbsp")


def test_divided_ingredient_blocks_the_full_amount():
    assert shown(ing("h", "honey, divided", "2 tbsp"), step("Add honey.", use("h"))) == [(None, "2 tbsp")]


def test_half_an_hour_is_not_partial_use():
    assert shown(HONEY, step("Simmer the honey for half an hour.", use("h"))) == [("2 tbsp", None)]


# --- Clips and edits ------------------------------------------------------

@pytest.mark.parametrize("args, expected", [
    ((1, 4, 10), {"start": 1, "end": 4}),
    ((8, 10.3, 10), {"start": 8, "end": 10}),
    ((1, 4, 10, "low"), None), ((1, 4, 10, None), None), ((4, 4, 10), None), ((5, 4, 10), None),
    ((-1, 4, 10), None), ((8, 12, 10), None), ((10.1, 10.4, 10), None),
    ((float("nan"), 4, 10), None), (("1", 4, 10), None), ((1, 4, None), None),
])
def test_clip_times(args, expected):
    assert r.valid_clip(*args) == expected


def edited(texts=("Fry.", "Serve."), video="v1", **edit):
    recipe = {"video": video, "duration": 30, "steps": [
        {"text": t, "uses": [], "clip": {"start": 0, "end": 1}} for t in texts]}
    edits = {"note": "less salt", "clips": [
        {"step": 0, "step_text": "Fry.", "video": "v1", "start": 5, "end": 9, **edit}]}
    before = copy.deepcopy((recipe, edits))
    result = r.apply_edits(recipe, edits)
    assert (recipe, edits) == before
    return [s["clip"].get("edited", False) for s in result["steps"]], [e["reason"] for e in result["set_aside"]]


def test_edits_are_kept_after_a_rerun():
    assert edited() == ([True, False], [])
    assert edited(texts=("Chop.", "Fry.")) == ([False, True], [])  # the step moved
    assert edited(texts=("Fry.", "Fry."), step=1) == ([False, True], [])


@pytest.mark.parametrize("change, reason", [
    ({"texts": ("Fry gently.", "Serve.")}, "the step changed"),
    ({"texts": ("Chop.", "Fry.", "Fry.")}, "the step changed"),
    ({"video": "v2"}, "the video was replaced"),
    ({"end": 99}, "the times don't fit the video")])
def test_edits_that_no_longer_fit_are_set_aside(change, reason):
    edits, reasons = edited(**change)
    assert not any(edits) and reasons == [reason]


def test_note_is_carried_over_and_missing_edits_are_fine():
    recipe = {"steps": []}
    assert r.apply_edits(recipe, {"note": "less salt"})["note"] == "less salt"
    assert r.apply_edits(recipe, {})["set_aside"] == []


@pytest.mark.parametrize("text, expected", [
    ("Bake for 45 to 60 minutes, checking from 40 minutes.", [("45 to 60 minutes", 2700), ("40 minutes", 2400)]),
    ("Rest 1 hour and 15 minutes.", [("1 hour and 15 minutes", 4500)]),
    ("Rest 1 hr 15 min, then 5 minutes", [("1 hr 15 min", 4500), ("5 minutes", 300)]),
    ("Rest 1½ hours", [("1½ hours", 5400)]), ("Simmer half an hour", [("half an hour", 1800)]),
    ("🔥 Fry 30 seconds", [("30 seconds", 30)]),
    ("Cook 1 minute 30 seconds", [("1 minute 30 seconds", 90)]),
    ("Bake 45 min to 1 hour 15 minutes, then rest 5 minutes", [("45 min to 1 hour 15 minutes", 2700), ("5 minutes", 300)]),
    ("Bake 1 hour to 1 hour 30 minutes", [("1 hour to 1 hour 30 minutes", 3600)]),
    ("Bake 1 hour or 90 minutes", [("1 hour", 3600), ("90 minutes", 5400)]),
    ("Heat a second pan to 350°F with 2 cups of oil for a few minutes", [])])
def test_times_for_timers(text, expected):
    assert [(text[t["start"]:t["end"]], t["seconds"]) for t in r.find_times(text)] == expected


def test_clip_edits_replace_reset_and_keep_the_rest():
    recipe = {"video": "v1", "duration": 30, "steps": [
        {"text": t, "clip": {"start": 0, "end": 1}} for t in ("Fry.", "Fry.", "Serve.")]}
    old = {"step": 0, "step_text": "Gone.", "video": "v1", "start": 1, "end": 2}
    edits = r.edit_clip(recipe, {"note": "n", "clips": [old]}, 1, 5, 9)
    edits = r.edit_clip(recipe, edits, 1, 6, 9)
    assert edits["note"] == "n" and edits["clips"][0] == old and len(edits["clips"]) == 2
    assert [s["clip"]["start"] for s in r.apply_edits(recipe, edits)["steps"]] == [0, 6, 0]
    assert r.edit_clip(recipe, edits, 1, 0, 1)["clips"] == [old]
    assert r.edit_clip(recipe, edits, 1, 9, 6) is None


def test_a_use_of_an_unknown_ingredient_is_dropped():
    made = r.check_source({"kind": "caption", "text": "1 cup rice", "recipe": {"servings": None, "ingredients": [
        {"id": "a", "name": "rice", "amount": "1 cup", "passage": "1 cup rice", "frame": None}],
        "steps": [{"text": "Fry.", "uses": [{"ingredient": "i9", "amount": None}, {"ingredient": "a", "amount": None}]}]}})
    assert [u["ingredient"] for u in made["steps"][0]["uses"]] == ["a"]
    assert [f["reason"] for f in made["flags"]] == ["unknown ingredient"]
