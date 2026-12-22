"""Commands for building the cookbook.

    uv run python app.py add <post link> [--page LINK] [--text FILE] [--video FILE]
    uv run python app.py confirm <post id>
    uv run python app.py process <post id> [...]
    uv run python app.py score
    uv run python app.py serve
"""

import argparse
import hmac
import ipaddress
import json
import re
import secrets
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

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


# --- What the phone shows -------------------------------------------------

SOURCE_NAMES = {"caption": "Caption", "web_page": "Web page", "video": "Video"}


def _title(made):
    return made.get("title") or f"Recipe by {made.get('creator') or 'unknown'}"


def list_recipes(data):
    rows = []
    for path in sorted(Path(data).glob("*/recipe.json")):
        made = _read(path)
        main = made["main"]
        kinds = dict.fromkeys(k for k in (main["ingredients_from"], main["steps_from"]) if k)
        rows.append({"id": made["id"], "title": _title(made), "has_cover": bool(made["cover"]),
                     "sources": [SOURCE_NAMES[k] for k in kinds], "needs_attention": main["needs_attention"],
                     "clips": sum(1 for s in made["steps"] if s.get("clip"))})
    return sorted(rows, key=lambda r: r["title"].lower())


def view_recipe(folder):
    """Everything the cook view needs for one recipe, with the owner's edits applied."""
    made = _read(folder / "recipe.json")
    made = rules.apply_edits(made, _read(folder / "edits.json") or {})
    main, post = made["main"], sources.load(folder) or {}

    said = {}  # ingredient id -> what the other sources say instead
    for d in made["differences"]:
        if d["id"] and d["kind"] in ("different", "not comparable", "only other states it"):
            said.setdefault(d["id"], []).append(f"{SOURCE_NAMES[d['source']]} says {d['other_amount']}")
    also, without = {}, {}
    for d in made["differences"]:
        if d["kind"] == "missing from main":
            also.setdefault(SOURCE_NAMES[d["source"]], []).append(
                d["ingredient"] + (f" ({d['other_amount']})" if d["other_amount"] else ""))
        elif d["kind"] == "missing from other":
            without.setdefault(SOURCE_NAMES[d["source"]], []).append(d["ingredient"])

    steps = []
    for step, rows in zip(made["steps"], rules.step_amounts(made)):
        uses = []
        for use, row in zip(step.get("uses", []), rows):
            uses.append({**row, "id": use["ingredient"], "said": [
                text if row["amount"] else f"{text} in the whole recipe" for text in said.get(use["ingredient"], [])]})
        steps.append({"text": step["text"], "clip": step.get("clip"), "uses": uses})
    video = post.get("video")
    return {
        "id": made["id"], "title": _title(made), "creator": made["creator"], "url": made["url"],
        "servings": made["servings"], "note": made["note"], "has_cover": bool(made["cover"]),
        "needs_attention": main["needs_attention"],
        "video": made["video"][:16] if video and made["video"] and (folder / video).exists() else None,
        "ingredients_from": SOURCE_NAMES.get(main["ingredients_from"]), "steps_from": SOURCE_NAMES.get(main["steps_from"]),
        "ingredients": [{"id": i["id"], "name": i["name"], "amount": i["amount"], "said": said.get(i["id"], [])}
                        for i in made["ingredients"]],
        "steps": steps,
        "differences": [f"{k} also uses {', '.join(v)}" for k, v in also.items()]
        + [f"{k} doesn't mention {', '.join(v)}" for k, v in without.items()],
        "versions": [{"kind": k, "name": SOURCE_NAMES[k],
                      "ingredients": [{"name": i["name"], "amount": i["amount"]} for i in v["ingredients"]],
                      "steps": [s["text"] for s in v["steps"]]}
                     for k, v in made["checked"].items() if v["ingredients"] or v["steps"]],
    }


# --- Server ---------------------------------------------------------------

HERE = Path(__file__).parent
NOTE_LIMIT = 5000
_edits_lock = threading.Lock()


def save_note(folder, note):
    with _edits_lock:
        path = folder / "edits.json"
        sources.write_json(path, {**(_read(path) or {}), "note": note.strip()})


def make_server(data, key, address=("0.0.0.0", 8000)):
    """Serve the cook view under /<key>/. Anything else is "not found"."""
    data = Path(data)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, *args):
            pass  # addresses contain the key

        def reply(self, status, body=b"", kind="text/plain; charset=utf-8", **headers):
            self.send_response(status)
            headers = {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                       "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                       **{k.replace("_", "-"): v for k, v in headers.items()}}
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, value, status=200):
            self.reply(status, json.dumps(value, ensure_ascii=False).encode(), "application/json")

        def path_parts(self):
            """The address after the key, or None if this visitor isn't allowed."""
            visitor = ipaddress.ip_address(self.client_address[0])
            if not (visitor.is_private or visitor.is_loopback or visitor.is_link_local):
                return None
            _, given, *rest = [*unquote(urlsplit(self.path).path).split("/"), ""]
            return rest[:-1] if hmac.compare_digest(given.encode(), key.encode()) else None

        def folder(self, name):
            if re.fullmatch(r"[\w-]+", name) and (data / name / "recipe.json").is_file():
                return data / name
            return None

        def do_GET(self):
            parts = self.path_parts()
            match parts:
                case []:  # the link without its last slash
                    return self.reply(301, Location=f"/{key}/")
                case [""]:
                    nonce = secrets.token_urlsafe(16)
                    page = (HERE / "cook.html").read_text(encoding="utf-8").replace("NONCE", nonce)
                    policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; img-src 'self'; "
                              "media-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                              "frame-ancestors 'none'")
                    return self.reply(200, page.encode(), "text/html; charset=utf-8", Content_Security_Policy=policy)
                case ["fonts", "regular.woff2" | "bold.woff2" as name]:
                    return self.file(HERE / "fonts" / name, "font/woff2")
                case ["api", "recipes"]:
                    return self.json(list_recipes(data))
                case ["api", "recipes", name] if folder := self.folder(name):
                    return self.json(view_recipe(folder))
                case ["media", name, "video" | "cover" as what] if folder := self.folder(name):
                    file = (sources.load(folder) or {}).get(what)
                    if file and (folder / file).is_file():
                        kinds = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".png": "image/png"}
                        return self.file(folder / file, kinds[Path(file).suffix])
            self.reply(404, b"Not found")

        do_HEAD = do_GET

        def file(self, path, kind):
            """Send a file, or the part asked for. iPhones play video only in parts."""
            size = path.stat().st_size
            start, end, status = 0, size - 1, 200
            asked = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if asked and any(asked.groups()):
                first, last = asked.groups()
                start = int(first) if first else max(0, size - int(last))
                end = min(int(last), size - 1) if first and last else size - 1
                if start > end or start >= size:
                    return self.reply(416, Content_Range=f"bytes */{size}")
                status = 206
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(path, "rb") as file:
                file.seek(start)
                left = end - start + 1
                while left and (chunk := file.read(min(left, 256 * 1024))):
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):  # the phone moved on
                        self.close_connection = True
                        return
                    left -= len(chunk)

        def do_POST(self):
            self.close_connection = True  # the body may be unread
            origin = self.headers.get("Origin")
            ours = origin and urlsplit(origin).netloc == self.headers.get("Host")
            match self.path_parts():
                case ["api", "recipes", name, "note"] if folder := self.folder(name):
                    length = self.headers.get("Content-Length", "")
                    if not ours or self.headers.get("Content-Type") != "application/json":
                        return self.reply(403, b"Not allowed")
                    if not length.isdigit() or int(length) > NOTE_LIMIT * 6:
                        return self.reply(413, b"Too long")
                    try:
                        note = json.loads(self.rfile.read(int(length)))["note"]
                    except (ValueError, KeyError, TypeError):
                        note = None
                    if not isinstance(note, str) or len(note) > NOTE_LIMIT:
                        return self.reply(400, b"Not a note")
                    save_note(folder, note)
                    return self.json({"saved": True})
            self.reply(404, b"Not found")

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, visitor):
            if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):  # phones drop connections all the time
                super().handle_error(request, visitor)

    server = Server(address, Handler)
    return server


def _server_key():
    """The random code in the link. Kept, so a bookmark keeps working."""
    path = DATA / "server-key.txt"
    if not path.exists():
        DATA.mkdir(exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(24))
    return path.read_text().strip()


def _serve(args):
    key = _server_key()
    try:
        server = make_server(DATA, key, ("0.0.0.0", args.port))
    except OSError as error:
        raise sources.SourceError(f"Can't use port {args.port}: {error.strerror}. Try --port 8001.") from None
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip()
    except OSError:
        name = ""
    print("Open this on your phone, on the same Wi-Fi, and bookmark it:\n")
    if name:
        print(f"  http://{name}.local:{args.port}/{key}/")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # sends nothing, only finds this computer's own address
            print(f"  http://{probe.getsockname()[0]}:{args.port}/{key}/   (if the first doesn't work)")
        except OSError:
            print("  This computer doesn't seem to be on a network.")
    print("\nAnyone on your Wi-Fi with this link can open it. Keep the computer awake. Stop with Control-C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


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
    serve = commands.add_parser("serve", help="open the cookbook to your phone")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(run=_serve)
    args = parser.parse_args()
    try:
        args.run(args)
    except (sources.SourceError, model.ModelError, OSError) as error:
        sys.exit(f"Error: {error}")


if __name__ == "__main__":
    main()
