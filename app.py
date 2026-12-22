"""Commands for building the cookbook.

    uv run python app.py add <post link> [--page LINK] [--text FILE] [--video FILE]
    uv run python app.py confirm <post id>
    uv run python app.py process <post id> [...]
    uv run python app.py score
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import model
import recipe as rules
import sources

DATA = sources.DATA


# --- Making a recipe ------------------------------------------------------

def _read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def process(folder, ai=model):
    """Build recipe.json. If anything fails, the previous one stays as it was."""
    folder = Path(folder)
    post = sources.load(folder)
    if post is None:
        raise sources.SourceError(f"No post in {folder.name}. Add it first.")
    chosen = (_read(folder / "edits.json") or {}).get("main_source")
    video = next((s for s in post["sources"] if s["kind"] == "video"), None)
    if video and "screen_read" not in video:
        video["on_screen"] = ai.read_screen(folder, video)
        video["screen_read"] = True
        sources.write_json(folder / "source.json", post)

    usable = [s for s in post["sources"] if s["kind"] != "web_page" or s["confirmed"]]
    with ThreadPoolExecutor() as pool:
        for source, found in zip(usable, pool.map(lambda s: ai.extract(s, folder), usable)):
            source["recipe"] = found
        result = rules.build_recipe(usable, chosen)
        main = result["main"]
        others = [k for k, r in result["checked"].items()
                  if main["ingredients_from"] and k != main["ingredients_from"] and r["ingredients"]]
        pairs = pool.map(lambda k: ai.pair(result["ingredients"], result["checked"][k]["ingredients"]), others)
        clips = pool.submit(ai.match_clips, folder, result["steps"], video, post["duration"]) \
            if video and result["steps"] and not main["needs_attention"] else None
        result["differences"] = [
            {"source": kind, **difference} for kind, matched in zip(others, pairs)
            for difference in rules.compare(result["ingredients"], result["checked"][kind]["ingredients"], matched)]
        for step, clip in zip(result["steps"], clips.result() if clips else [None] * len(result["steps"])):
            step["clip"] = clip and rules.valid_clip(clip["start"], clip["end"], post["duration"], clip["confidence"])
    result.update(id=post["id"], url=post["url"], creator=post["creator"], cover=post["cover"],
                  video=post["video_fingerprint"], duration=post["duration"])
    sources.write_json(folder / "recipe.json", result)
    return result


# --- Scoring --------------------------------------------------------------

def _words(name):
    return set(rules._core_name(name))


def _same_amount(want, got):
    if not want or not got:
        return want == got
    if not rules._find_total(want) and not rules._find_total(got):  # "to taste, plus extra for the water"
        return want.lower() in got.lower() or got.lower() in want.lower()
    return rules._compare_amounts(want, got) is None


def score_amounts(expected, found):
    """Compare an ingredient list with the answer key. Pairs each once, closest names first."""
    options = sorted(((len(_words(e["name"]) ^ _words(f["name"])), i, j)
                      for i, e in enumerate(expected) for j, f in enumerate(found)
                      if _words(e["name"]) <= _words(f["name"]) or _words(f["name"]) <= _words(e["name"])))
    pairs, used = {}, set()
    for _, i, j in options:
        if i not in pairs and j not in used:
            pairs[i] = j
            used.add(j)
    result = {"right": 0, "wrong": [], "missing": [], "extra": [f["name"] for j, f in enumerate(found) if j not in used]}
    for i, want in enumerate(expected):
        if i not in pairs:
            if not want.get("optional"):
                result["missing"].append(want["name"])
            continue
        got = found[pairs[i]]["amount"]
        if _same_amount(want["amount"], got):
            result["right"] += 1
        elif got is None:
            result["missing"].append(f"{want['name']}: {want['amount']}")
        else:
            result["wrong"].append(f"{want['name']}: {got}, expected {want['amount']}")
    return result


def score_clips(expected, found, matches):
    """A clip is right when at least half of it falls inside the marked time.

    A step that covers several marked steps may use any of their times, but its
    clip must still reach the step being scored.
    """
    def overlap(clip, marked):
        return max(0, min(clip["end"], marked["end"]) - max(clip["start"], marked["start"]))

    result = {"right": 0, "visible": 0, "missed": [], "false_clips": []}
    for n, want in enumerate(expected):
        clips = [(j, found[j]["clip"]) for j in matches[n] if found[j].get("clip")]
        if want["start"] is None:
            # A merged step may rightly show a neighbor that is visible.
            if any(not any(j in matches[m] and overlap(c, other) > 0 for m, other in enumerate(expected)
                           if other["start"] is not None) for j, c in clips):
                result["false_clips"].append(want["text"])
            continue
        if want.get("optional") or (want.get("may_be_empty") and not clips):
            continue
        result["visible"] += 1
        good = any(overlap(c, want) > 0 and
                   2 * sum(overlap(c, other) for m, other in enumerate(expected)
                           if other["start"] is not None and j in matches[m]) >= c["end"] - c["start"]
                   for j, c in clips)
        if good:
            result["right"] += 1
        else:
            shown = ", ".join(f"{c['start']:g}-{c['end']:g}" for _, c in clips) or ("no clip" if matches[n] else "no such step")
            result["missed"].append(f"{want['text']} ({want['start']:g}-{want['end']:g}): {shown}")
    return result


def score(data=DATA, ai=model):
    key = _read(Path(data) / "answer-key" / "answer-key.json")
    if key is None:
        raise sources.SourceError("There is no answer key.")
    right = visible = wrong = 0
    for want in key["recipes"]:
        made = _read(Path(data) / want["id"] / "recipe.json")
        if made is None:
            raise sources.SourceError(f"Process {want['id']} first.")
        amounts = score_amounts(want["ingredients"], made["ingredients"])
        matches = ai.match_steps([s["text"] for s in want["steps"]], [s["text"] for s in made["steps"]])
        clips = score_clips(want["steps"], made["steps"], matches)
        right, visible, wrong = right + clips["right"], visible + clips["visible"], wrong + len(amounts["wrong"])
        main = made["main"]
        print(f"\n{want['id']}: ingredients from {main['ingredients_from']}, steps from {main['steps_from']}"
              f" (expected {want['source']})")
        print(f"  Ingredients right: {amounts['right']} of {len(want['ingredients'])}")
        for label, items in (("Wrong amount", amounts["wrong"]), ("Missing", amounts["missing"]), ("Extra", amounts["extra"])):
            for item in items:
                print(f"    {label}: {item}")
        print(f"  Clips right: {clips['right']} of {clips['visible']}")
        for item in clips["missed"]:
            print(f"    Missed: {item}")
        for item in clips["false_clips"]:
            print(f"    Clip for a step that is never shown: {item}")
        for flag in made["flags"]:
            print(f"    Flagged: {flag.get('ingredient') or flag['where']}: {flag['claimed']} ({flag['reason']})")
    print(f"\nWrong or invented amounts: {wrong}")
    print(f"Clips right: {right} of {visible}, {right / visible:.0%} (target 80%)" if visible else "No visible steps")
    if not key.get("checked_by_owner"):
        print("The answer key was written by AI and hasn't been checked by you.")
    return {"right": right, "visible": visible, "wrong": wrong}


# --- Commands -------------------------------------------------------------

def _folder(name):
    if not name.replace("-", "").replace("_", "").isalnum() or not (DATA / name / "source.json").exists():
        raise sources.SourceError(f"No post called {name}. Add it first.")
    return DATA / name


def _add(args):
    if args.text or args.video:
        text = Path(args.text).read_text(encoding="utf-8") if args.text else None
        post = sources.add_by_hand(args.link, text, args.video)
    else:
        post = sources.add_post(args.link)
    print(f"Saved {post['id']}: {', '.join(s['kind'] for s in post['sources'])}")
    if args.page:
        page = sources.add_page(DATA / post["id"], args.page)
        print(f"\n{page['text'][:600]}\n\nIf this is the right recipe: uv run python app.py confirm {post['id']}")
    elif not any(s["kind"] == "web_page" for s in post["sources"]):
        for link in sources.find_links(post["caption"] or ""):
            print(f"The caption mentions {link}. Find the recipe there and add it with --page.")


def _process(args):
    for name in args.ids:
        made = process(_folder(name))
        clips = sum(1 for s in made["steps"] if s["clip"])
        print(f"{name}: " + (made["main"]["needs_attention"] or
                             f"{len(made['ingredients'])} ingredients, {len(made['steps'])} steps, {clips} clips, {len(made['flags'])} flags"))


def main():
    parser = argparse.ArgumentParser(description="Build the cookbook")
    commands = parser.add_subparsers(required=True)
    add = commands.add_parser("add", help="fetch a post")
    add.add_argument("link")
    add.add_argument("--page", help="the recipe's web page")
    add.add_argument("--text", help="a file with pasted recipe text")
    add.add_argument("--video", help="a screen recording")
    add.set_defaults(run=_add)
    confirm = commands.add_parser("confirm", help="confirm a post's web page")
    confirm.add_argument("id")
    confirm.set_defaults(run=lambda a: (sources.confirm_page(_folder(a.id)), print("Confirmed.")))
    build = commands.add_parser("process", help="make recipes")
    build.add_argument("ids", nargs="+")
    build.set_defaults(run=_process)
    commands.add_parser("score", help="compare with the answer key").set_defaults(run=lambda a: score())
    args = parser.parse_args()
    try:
        args.run(args)
    except (sources.SourceError, model.ModelError, OSError) as error:
        sys.exit(f"Error: {error}")


if __name__ == "__main__":
    main()
