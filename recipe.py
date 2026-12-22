"""Every rule about recipes. No network, video or AI access.

The rule behind most of this file: an amount is shown only if the source's own
words give that amount for that ingredient. When in doubt the amount becomes
None ("not stated") and a flag records what was claimed.

Shapes (plain dicts, stored as JSON):

source      {"kind": "caption" | "web_page" | "video", "text": str,
             "confirmed": bool,                      # web pages only
             "on_screen": [{"frame": int, "text": str}],
             "recipe": {"servings": str | None,
                        "ingredients": [ingredient], "steps": [step]}}
ingredient  {"id": str, "name": str, "amount": str | None,
             "passage": str | None, "frame": int | None}
step        {"text": str, "uses": [{"ingredient": <ingredient id>,
             "amount": str | None, "passage": str | None, "frame": int | None}]}

An amount is text including its unit ("1 tbsp + 2 tsp"), so ranges and
double units survive exactly as the source gives them.
"""

import copy
import math
import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction

SOURCE_ORDER = ("caption", "web_page", "video")
NOT_STATED = "[not stated]"

# --- Text -----------------------------------------------------------------

_CHARS = {"\u2044": "/", "\u201c": '"', "\u201d": '"', "\u2033": '"',
          "\u2018": "'", "\u2019": "'", "\u00d7": "x", "\u00ba": "\u00b0"}


def _normalize(text):
    """Lowercase, plain digits and punctuation, single spaces.

    Returns the new text and, for each character, its index in the original.
    A line break stays "\\n" and a blank line becomes "\\f", because they
    separate ingredients.
    """
    out, where = [], []
    for i, ch in enumerate(text):
        if unicodedata.category(ch) == "No" and "\u2044" in unicodedata.normalize("NFKC", ch):
            new = unicodedata.normalize("NFKC", ch).replace("\u2044", "/")
            if out and out[-1].isdigit():
                new = " " + new
        elif ch in _CHARS:
            new = _CHARS[ch]
        elif unicodedata.category(ch) == "Pd" or ch == "\u2212":
            new = "-"
        elif unicodedata.category(ch) == "Cf":
            continue
        elif ch.isspace():
            new = "\n" if ch in "\n\r\u2028\u2029" else " "
            if ch == "\n" and i and text[i - 1] == "\r":
                continue
        else:
            new = unicodedata.normalize("NFKC", ch).lower()
        for c in new:
            if c in " \n" and out and out[-1] in " \n\f":
                if c == "\n":
                    out[-1] = "\n" if out[-1] == " " else "\f"
                continue
            out.append(c)
            where.append(i)
    return "".join(out), where


def _flat(text):
    """Normalized text with line breaks as spaces. Same length as normalized."""
    return re.sub(r"[\n\f]", " ", text)


# --- Amounts --------------------------------------------------------------

_UNITS = {}


def _unit(name, dimension, factor, *aliases):
    for alias in (name, *aliases):
        _UNITS[alias] = (name, dimension, factor)


_unit("tsp", "volume", 4.92892, "tsps", "teaspoon", "teaspoons")
_unit("tbsp", "volume", 14.78676, "tbsps", "tbs", "tbl", "tablespoon", "tablespoons")
_unit("cup", "volume", 236.588, "cups", "c")
_unit("fl oz", "volume", 29.5735, "fluid ounce", "fluid ounces", "fl. oz")
_unit("pint", "volume", 473.176, "pints", "pt")
_unit("quart", "volume", 946.353, "quarts", "qt")
_unit("ml", "volume", 1, "mls", "milliliter", "milliliters", "millilitre", "millilitres")
_unit("l", "volume", 1000, "liter", "liters", "litre", "litres")
_unit("g", "weight", 1, "gram", "grams", "gr")
_unit("kg", "weight", 1000, "kgs", "kilo", "kilos", "kilogram", "kilograms")
_unit("oz", "weight", 28.3495, "ounce", "ounces")
_unit("lb", "weight", 453.592, "lbs", "pound", "pounds")
_unit("second", "time", 1, "seconds", "sec", "secs")
_unit("minute", "time", 60, "minutes", "min", "mins")
_unit("hour", "time", 3600, "hours", "hr", "hrs")
_unit("mm", "length", 1)
_unit("cm", "length", 10)
_unit("inch", "length", 25.4, "inches", '"')
_unit("\u00b0f", "temp f", 1, "\u00b0 f", "degrees f", "degrees fahrenheit", "f")
_unit("\u00b0c", "temp c", 1, "\u00b0 c", "degrees c", "degrees celsius")
_unit("degrees", "temp", 1, "\u00b0", "degree")
_unit("%", "percent", 1, "percent")
for _name in ("clove", "can", "tin", "jar", "packet", "package", "bag", "bottle", "stick",
              "slice", "piece", "sprig", "stalk", "ear", "bunch", "head", "sheet", "scoop"):
    _unit(_name, "count", 1, _name + ("es" if _name == "bunch" else "s"))
_unit("dozen", "count", 1)
_VAGUE = ("pinch", "dash", "handful", "drizzle", "splash", "knob", "sprinkle", "squeeze")
for _name in _VAGUE:
    _unit(_name, "vague", 1, _name + ("es" if _name[-2:] in ("ch", "sh") else "s"))

_MEASURED = ("volume", "weight")
_ANYWHERE = ("time", "length", "temp f", "temp c", "temp", "percent")

_ONES = {w: n for n, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen".split(), 1)}
_TENS = {w: n * 10 for n, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_PARTS = {"half": Fraction(1, 2), "third": Fraction(1, 3), "quarter": Fraction(1, 4)}

_INT_WORD = (rf"(?:(?:{'|'.join(_TENS)})(?:[- ](?:{'|'.join(list(_ONES)[:9])}))?"
             rf"|{'|'.join(sorted(_ONES, key=len, reverse=True))})\b")
# "half the butter" is a share of something, not an amount.
_SHARE = r"(?!\s+(?:of\s+)?(?:the|it|this|that|your|them|and)\b|-and)"
_NUMBER = (
    r"(?:\d+(?: | and |-)\d+/\d+|\d+/\d+|\d{1,3}(?:,\d{3})+|\d*\.\d+|\d+"
    rf"|(?:two|three) (?:thirds|quarters)\b{_SHARE}(?: of an?\b)?"
    rf"|{_INT_WORD}(?: and an? (?:half|third|quarter)\b)?"
    rf"|(?<!in )(?:an? )?(?:half|quarter)\b{_SHARE}(?:(?: of)? an?\b)?"
    r"|a third of an?\b"
    r"|an?\b(?! (?:half|third|quarter|lot|few|little|bit|couple|\d)))"
)
_ADJECTIVE = r"(?:(?:generous|big|small|good|heaping|heaped|level|rounded|large|scant|full)\s+)*"
_UNIT_RE = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
_AMOUNT_RE = re.compile(
    rf"(?<![\w./])(?P<low>{_NUMBER})"
    rf"(?:\s*(?:-|\bto\b|\bor\b)\s*(?P<high>{_NUMBER}))?"
    rf"(?:\s*-?\s*{_ADJECTIVE}(?P<unit>{_UNIT_RE})(?![a-z0-9])"
    rf"(?P<more> and an? (?:half|third|quarter)\b(?!\s+(?:{_UNIT_RE})\b))?)?"
    rf"|\b(?P<bare>{'|'.join(_VAGUE)})(?= of\b)"
)


@dataclass(frozen=True)
class Amount:
    low: float
    high: float
    unit: str
    dimension: str
    factor: float
    start: int
    end: int


def _number(text):
    text = text.replace(",", "")
    if m := re.fullmatch(r"(\d+)(?: | and |-)(\d+)/(\d+)", text):
        whole, top, bottom = map(int, m.groups())
        return whole + Fraction(top, bottom) if bottom else None
    if m := re.fullmatch(r"(\d+)/(\d+)", text):
        return Fraction(int(m[1]), int(m[2])) if int(m[2]) else None
    if re.fullmatch(r"\d*\.?\d+", text):
        return Fraction(text)
    if m := re.match(r"(two|three) (third|quarter)s", text):
        return _ONES[m[1]] * _PARTS[m[2]]
    total = Fraction(0)
    head, _, part = text.partition(" and a")
    for word in re.split(r"[- ]", head):
        total += _ONES.get(word, 0) + _TENS.get(word, 0) + _PARTS.get(word, 0)
    for word in part.split():
        total += _PARTS.get(word, 0)
    return total or Fraction(1)  # "a", "an"


def _find_amounts(norm):
    found = []
    for m in _AMOUNT_RE.finditer(norm):
        if m["bare"]:
            found.append(Amount(1, 1, m["bare"], "vague", 1, *m.span()))
            continue
        low = _number(m["low"])
        high = _number(m["high"]) if m["high"] else low
        if low is None or high is None:
            continue
        if not m["unit"] and m.end() < len(norm) and m[0][-1].isdigit() and norm[m.end()].isalpha():
            continue  # "3d", "2x"
        if m["more"]:
            extra = _PARTS[m["more"].split()[-1]]
            low, high = low + extra, high + extra
        unit, dimension, factor = _UNITS[m["unit"]] if m["unit"] else ("", "count", 1)
        if m["unit"] == "c" and low > 20:
            unit, dimension, factor = _UNITS["\u00b0c"]
        if unit == "dozen":
            unit, low, high = "", low * 12, high * 12
        found.append(Amount(float(low), float(high), unit, dimension, factor, *m.span()))
    return found


_JOIN = re.compile(r"\.?\s*\)?\s*[(\[/x=]?\s*(?:(?:or|about|approx\.?|~)\s*)?|(?P<sum>\s*(?:\+|plus|and)\s*)")


def _groups(norm):
    """Amounts that describe one thing: "4 tbsp (56 g)", "1 tbsp + 2 tsp"."""
    groups = []
    for amount in _find_amounts(norm):
        if groups:
            last = groups[-1][-1]
            join = _JOIN.fullmatch(norm[last.end:amount.start])
            if join and "\n" not in join[0] and "\f" not in join[0]:
                if not join["sum"]:
                    groups[-1].append(amount)
                    continue
                if last.dimension == amount.dimension and last.dimension in _MEASURED + ("time",):
                    scale = amount.factor / last.factor
                    groups[-1][-1] = Amount(
                        last.low + amount.low * scale, last.high + amount.high * scale,
                        last.unit, last.dimension, last.factor, last.start, amount.end)
                    continue
        groups.append([amount])
    return groups


def _same(a, b, tolerance=0.015):
    """True, False, or None when the units can't be compared."""
    if a.dimension != b.dimension:
        return None
    if a.dimension in ("count", "vague"):
        if a.unit and b.unit and a.unit != b.unit:
            return None
        return (a.low, a.high) == (b.low, b.high)
    return all(math.isclose(x * a.factor, y * b.factor, rel_tol=tolerance)
               for x, y in ((a.low, b.low), (a.high, b.high)))


# --- Which ingredient an amount belongs to --------------------------------

_WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
_DESCRIPTORS = set(
    "fresh large small medium giant extra virgin raw ripe cold warm dry whole thick thin fine coarse "
    "boneless skinless lean clove cloves each heaping".split())
_GAP_ONLY = set(
    "of the a an your good quality ground hot heavy kosher can cans tin tins jar jars "
    "packet packets package packages bag bags bottle bottles".split())
_NOT_DESCRIPTORS = {"red", "seed", "bed", "jelly", "condensed", "evaporated", "fried", "baked",
                    "candied", "pickled", "bread", "shortbread", "flatbread", "aniseed", "linseed"}
# "garlic powder" is not garlic.
_OTHER_FOOD = set(
    "powder stock broth oil sauce paste vinegar juice zest flake milk cream seed salt butter "
    "bouillon sugar flour syrup cheese noodle extract water wine bread cracker chip dressing".split())


def _is_descriptor(word):
    if word in _NOT_DESCRIPTORS:
        return False
    return word in _DESCRIPTORS or "-" in word or word.endswith(("ed", "less", "ly"))


def _singular(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("oes"):
        return word[:-2]
    return word[:-1] if len(word) > 2 and word.endswith("s") and not word.endswith("ss") else word


def _core_name(name):
    """The words that identify an ingredient: "2 garlic cloves, minced" -> garlic."""
    norm = re.sub(r"\([^)]*\)", " ", _flat(_normalize(name)[0]))
    norm = re.sub(r"\b(bone|skin)[- ](in|on)\b", " ", norm)
    parts = [_WORD.findall(p) for p in norm.split(",")]
    # The first part that names a food: "boneless, skinless chicken thighs".
    words = next((p for p in parts if not all(map(_is_descriptor, p))), None) or _WORD.findall(norm)
    if len(words) > 2 and words[1] == "of" and _UNITS.get(words[0], ("", ""))[1] in ("count", "vague"):
        words = words[2:]  # "ears of corn"
    core = [w for w in words if not _is_descriptor(w)] or words
    return tuple(_singular(w) for w in core)


def _mentions(norm, core, others=()):
    """Where an ingredient is named, skipping longer names that contain it."""
    if not core:
        return []
    words = [(_singular(m[0]), m.start(), m.end()) for m in _WORD.finditer(norm)]

    def spans(names):
        n = len(names)
        return [(i, i + n) for i in range(len(words) - n + 1)
                if tuple(w for w, _, _ in words[i:i + n]) == names]

    longer = [s for o in others if len(o) > len(core) for s in spans(o)]
    result = []
    for i, j in spans(core):
        if any(a <= i and j <= b for a, b in longer):
            continue
        if j < len(words) and words[j][0] in _OTHER_FOOD and norm[words[j - 1][2]:words[j][1]] == " ":
            continue
        result.append((words[i][1], words[j - 1][2]))
    return result


def _gap_allowed(gap, group, norm):
    """Whether the text between an amount and a later name keeps them together."""
    if gap[:1] in "\n\f" and gap:
        # On-screen text often puts "2 tbsp" on a line of its own above "butter".
        line_start = max(norm.rfind("\n", 0, group[0].start), norm.rfind("\f", 0, group[0].start))
        alone = not norm[line_start + 1:group[0].start].strip()
        if not (alone and (line_start < 0 or norm[line_start] == "\f")):
            return False
        gap = gap[1:]
    if gap[:1] == "." and group[-1].unit:
        # "2 tbsp. butter" is an abbreviation. "Butter 2 tbsp. Salt" ends a sentence.
        if re.search(r"[^\W\d_]\s*$", re.sub(r"\band\s*$", "", norm[:group[0].start].rpartition("\n")[2])):
            return False
        gap = gap[1:]
    if re.search(r"[\n\f;:.!?+]", gap) or re.match(r"\s*,", gap):
        return False
    if group[0].dimension == "vague" or re.match(r"\s*each\b", gap):
        gap = re.sub(r"\b[^\W\d_]+(?: [^\W\d_]+)? (?:and|&) $", "", gap)
    return all(_is_descriptor(w) or w in _GAP_ONLY or w == "and" for w in _WORD.findall(gap)) \
        and not re.search(r"\band\s*$|&", gap)


_AFTER_NAME = re.compile(r"\s*[,:(\-=]?\s*(?:(?:about|around|roughly|approximately|i used|use|~)\s*)?")
_AMOUNT_ENDS = re.compile(r"\s*(?:[,;.)\]\n\f]|$|and\b|each\b)")


def _amounts_for(norm, core, others=()):
    """Yield (amounts, start, end) for each place the text gives this ingredient an amount."""
    groups = _groups(norm)
    for start, end in _mentions(norm, core, others):
        before = [g for g in groups if g[-1].end <= start]
        after = [g for g in groups if g[0].start >= end]
        amounts, lo, hi = [], start, end
        if before and _gap_allowed(norm[before[-1][-1].end:start], before[-1], norm):
            amounts, lo = list(before[-1]), before[-1][0].start
        if after:
            gap = norm[end:after[0][0].start]
            if (_AFTER_NAME.fullmatch(gap) and not re.search(r"[\n\f]", gap)
                    and _AMOUNT_ENDS.match(norm, after[0][-1].end)
                    and (not amounts or "(" in gap)):
                amounts, hi = amounts + after[0], after[0][-1].end
        if amounts:
            yield amounts, lo, hi


def _supports(given, claimed):
    if not all(any(_same(c, g) for g in given) for c in claimed):
        return False
    # "2 cans (15 oz each)" doesn't mean 15 oz.
    several = [g for g in given if g.dimension == "count" and g.high != 1]
    measured = any(c.dimension in _MEASURED for c in claimed)
    given_measured = any(g.dimension in _MEASURED for g in given)
    if several and measured and given_measured and several[0] is given[0] and several[0].unit != "clove":
        return any(_same(c, several[0]) for c in claimed)
    return True


def amount_supported(name, amount, passage, text, other_names=()):
    """Whether `passage` is really in `text` and gives `amount` for `name`."""
    norm, quoted = _normalize(text)[0], _flat(_normalize(passage)[0]).strip()
    claim = _normalize(amount)[0].strip()
    if not quoted or not claim:
        return False
    # The name as written also counts: "oil from the cooked garlic".
    whole = tuple(_singular(w) for w in _WORD.findall(_flat(_normalize(name)[0])))
    cores = {_core_name(name), whole}
    others = [_core_name(o) for o in other_names]
    claimed = [a for g in _groups(claim) for a in g]
    rest = claim
    for a in reversed(_find_amounts(claim)):
        rest = rest[:a.start] + " " + rest[a.end:]
    if not all(re.search(rf"\b{re.escape(w)}\b", quoted) for w in _WORD.findall(rest)):
        return False

    flat, at = _flat(norm), -1
    while (at := flat.find(quoted, at + 1)) >= 0:
        stop = at + len(quoted)
        if claimed:
            # Read the amount from the whole text, so a passage of "1/2 tsp salt"
            # can't hide that the source says "1 1/2 tsp salt".
            for core in cores:
                for given, lo, hi in _amounts_for(norm, core, others):
                    if at <= lo and hi <= stop and _supports(given, claimed):
                        return True
        else:  # "to taste"
            for lo, hi in (span for core in cores for span in _mentions(norm, core, others)):
                for m in re.finditer(re.escape(claim), norm[at:stop]):
                    a, b = at + m.start(), at + m.end()
                    between = norm[hi:a] if a >= hi else norm[b:lo]
                    if at <= lo and hi <= stop and len(between) < 30 and not re.search(r"[\d\n\f;.]", between):
                        return True
    return False


# --- Checking one source --------------------------------------------------

def _evidence(source, frame):
    if frame is None:
        return source.get("text") or ""
    return "\n\n".join(f["text"] for f in source.get("on_screen", []) if f["frame"] == frame)


def _check_amount(item, name, source, names, flags, where):
    if not item.get("amount"):
        item["amount"] = None
        return
    others = [n for n in names if n != name]
    if not amount_supported(name, item["amount"], item.get("passage") or "",
                            _evidence(source, item.get("frame")), others):
        flags.append({"where": where, "ingredient": name, "claimed": item["amount"],
                      "passage": item.get("passage"), "reason": "not found in the source"})
        item["amount"] = None


def _check_step_text(step, text, names, flags, where):
    """Replace any amount, time or temperature the source doesn't give."""
    original = step["text"]
    norm, index = _normalize(original)
    source, _ = _normalize(text)
    source_amounts = [a for g in _groups(source) for a in g]
    cores = [_core_name(n) for n in names]
    owner = {}
    for core in cores:
        for given, _, _ in _amounts_for(norm, core, cores):
            for a in given:
                owner[a.start] = core

    bad = []
    for group in _groups(norm):
        core = next((owner[a.start] for a in group if a.start in owner), None)
        kinds = {a.dimension for a in group}
        if core is None and kinds <= {"count"}:
            continue  # "cut into 4 pieces"
        if kinds & set(_ANYWHERE):
            ok = all(any(_same(a, s) for s in source_amounts) for a in group)
        else:
            if core:
                candidates = [core]
            else:  # an ingredient missing from the list, so try the words after the amount
                following = [w for w in _WORD.findall(re.split(r"[,.;\n\f]", norm[group[-1].end:])[0])
                             if not _is_descriptor(w) and w not in _GAP_ONLY]
                candidates = [tuple(_singular(w) for w in following[:n]) for n in (1, 2, 3) if len(following) >= n]
            if candidates:
                ok = any(_supports(given, group) for c in candidates
                         for given, _, _ in _amounts_for(source, c, cores))
            else:
                ok = all(any(_same(a, s) for s in source_amounts) for a in group)
        if not ok:
            bad.append((group[0].start, group[-1].end))

    for lo, hi in reversed(bad):
        a, b = index[lo], index[hi - 1] + 1
        flags.append({"where": where, "claimed": original[a:b], "reason": "not found in the source"})
        step["text"] = step["text"][:a] + NOT_STATED + step["text"][b:]


def _servings_supported(servings, text):
    claimed = _find_amounts(_normalize(str(servings))[0])
    for line in re.split(r"[\n\f]", _normalize(text)[0]):
        if re.search(r"\b(serv\w*|people|persons?|feeds|makes|portions?|yields?)\b", line):
            given = [a for a in _find_amounts(line) if a.dimension == "count"]
            if claimed and all(any((c.low, c.high) == (g.low, g.high) for g in given) for c in claimed):
                return True
    return False


def check_source(source):
    """Return the source's recipe with every unsupported amount removed.

    Adds "flags" to the returned recipe. The source itself is not changed.
    """
    recipe = copy.deepcopy(source["recipe"])
    flags = []
    names = {i["id"]: i["name"] for i in recipe["ingredients"]}
    everything = "\n\n".join([source.get("text") or ""] + [f["text"] for f in source.get("on_screen", [])])

    if recipe.get("servings") and not _servings_supported(recipe["servings"], everything):
        flags.append({"where": "servings", "claimed": recipe["servings"], "reason": "not found in the source"})
        recipe["servings"] = None
    for ingredient in recipe["ingredients"]:
        _check_amount(ingredient, ingredient["name"], source, names.values(), flags, "ingredients")
    for number, step in enumerate(recipe["steps"], 1):
        where = f"step {number}"
        _check_step_text(step, everything, list(names.values()), flags, where)
        known = []
        for use in step.get("uses", []):
            name = names.get(use["ingredient"])
            if name is None:
                flags.append({"where": where, "claimed": use.get("amount"), "reason": "unknown ingredient"})
            else:
                _check_amount(use, name, source, names.values(), flags, where)
                known.append(use)
        if "uses" in step:
            step["uses"] = known
    recipe["flags"] = flags
    return recipe


# --- Choosing the main recipe ---------------------------------------------

def _stated(recipe):
    return sum(1 for i in recipe["ingredients"] if i.get("amount"))


def is_complete(recipe):
    """Has steps, and amounts for at least half its ingredients."""
    ingredients = recipe["ingredients"]
    return bool(recipe["steps"] and ingredients) and _stated(recipe) * 2 >= len(ingredients)


def choose_main(checked, chosen=None):
    """Pick where the ingredients and the steps come from.

    `checked` maps source kind to a recipe from check_source, without web pages
    the owner hasn't confirmed. `chosen` is the owner's own pick, if any.
    """
    order = [k for k in SOURCE_ORDER if k in checked]
    if chosen in checked and checked[chosen]["ingredients"] and checked[chosen]["steps"]:
        ingredients = steps = chosen
    elif complete := next((k for k in order if is_complete(checked[k])), None):
        ingredients = steps = complete
    else:
        # max() keeps the first of equals, so ties follow SOURCE_ORDER.
        ingredients = max((k for k in order if checked[k]["ingredients"]), default=None,
                          key=lambda k: (_stated(checked[k]), len(checked[k]["ingredients"])))
        steps = max((k for k in order if checked[k]["steps"]), default=None,
                    key=lambda k: len(checked[k]["steps"]))
    missing = [label for label, k in (("ingredients", ingredients), ("steps", steps)) if k is None]
    return {
        "ingredients_from": ingredients,
        "steps_from": steps,
        "complete": ingredients is not None and ingredients == steps and is_complete(checked[ingredients]),
        "needs_attention": f"No {' or '.join(missing)} found in any source" if missing else None,
    }


def build_recipe(sources, chosen=None):
    """Check every usable source, choose the main recipe and put it together."""
    return assemble({s["kind"]: check_source(s) for s in sources
                     if s["kind"] != "web_page" or s.get("confirmed") is True}, chosen)


def assemble(checked, chosen=None):
    """Choose the main recipe from checked sources and put it together."""
    main = choose_main(checked, chosen)
    recipe = {"main": main, "checked": checked, "servings": None, "ingredients": [], "steps": [], "flags": []}
    if main["ingredients_from"]:
        listed = checked[main["ingredients_from"]]
        recipe["ingredients"] = copy.deepcopy(listed["ingredients"])
        recipe["servings"] = listed.get("servings")
        recipe["flags"] += [f for f in listed["flags"] if not f["where"].startswith("step")]
    if main["steps_from"]:
        method = checked[main["steps_from"]]
        recipe["steps"] = copy.deepcopy(method["steps"])
        recipe["flags"] += [f for f in method["flags"] if f["where"].startswith("step")]
        if main["steps_from"] != main["ingredients_from"]:
            _relink(recipe, method["ingredients"])
    recipe["flags"] += _conflicts(recipe)
    recipe["title"] = next((checked[k]["title"] for k in ("web_page", "caption", "video")
                            if k in checked and checked[k].get("title")), None)
    return recipe


def _relink(recipe, step_ingredients):
    """Point steps from one source at the ingredient list from another, by name.

    A use with no single match keeps its name and has no ingredient id.
    """
    names = {i["id"]: i["name"] for i in step_ingredients}
    for step in recipe["steps"]:
        for use in step.get("uses", []):
            use["name"] = names.get(use["ingredient"])
            core = _core_name(use["name"] or "")
            matches = [i["id"] for i in recipe["ingredients"] if core and _core_name(i["name"]) == core]
            use["ingredient"] = matches[0] if len(matches) == 1 else None


def _conflicts(recipe):
    """Flag ingredients whose step amounts add up to more than the total."""
    flags = []
    for ingredient in recipe["ingredients"]:
        used = [u["amount"] for s in recipe["steps"] for u in s.get("uses", [])
                if u["ingredient"] == ingredient["id"] and u.get("amount")]
        if not used or not ingredient.get("amount"):
            continue
        for total in _find_total(ingredient["amount"]):
            parts = [next((a for a in _find_total(u)
                           if a.dimension == total.dimension and _same(a, total) is not None), None)
                     for u in used]
            if None in parts:
                continue
            if sum(p.low * p.factor for p in parts) > total.high * total.factor * 1.05:
                flags.append({"where": "steps", "ingredient": ingredient["name"],
                              "claimed": " + ".join(used), "reason": f"more than the total of {ingredient['amount']}"})
            break
    return flags


def _find_total(amount):
    return [a for g in _groups(_normalize(amount)[0]) for a in g]


# --- Comparing sources ----------------------------------------------------

def compare(main, other, pairs):
    """Differences between two ingredient lists.

    `pairs` is the AI's matching: (main id or None, other id or None). Results
    have a kind: "different", "not comparable" (cups against grams), "only
    other states it", "missing from other" or "missing from main".
    """
    ours = {i["id"]: i for i in main}
    theirs = {i["id"]: i for i in other}
    result = []
    for a, b in pairs:
        mine, yours = ours.get(a), theirs.get(b)
        if mine is None and yours is None:
            continue
        kind = None
        if yours is None:
            kind = "missing from other"
        elif mine is None:
            kind = "missing from main"
        elif not yours.get("amount"):
            continue
        elif not mine.get("amount"):
            kind = "only other states it"
        else:
            kind = _compare_amounts(mine["amount"], yours["amount"])
        if kind:
            result.append({"kind": kind, "ingredient": (mine or yours)["name"], "id": a if mine else None,
                           "main_amount": mine and mine.get("amount"),
                           "other_amount": yours and yours.get("amount")})
    return result


def _compare_amounts(a, b):
    if _flat(_normalize(a)[0]).strip() == _flat(_normalize(b)[0]).strip():
        return None
    results = [_same(x, y, tolerance=0.05) for x in _find_total(a) for y in _find_total(b)]
    if True in results:
        return None
    return "different" if False in results else "not comparable"


# --- What a step shows ----------------------------------------------------

_PARTIAL = re.compile(r"\b(half|third|quarter|some|most|part|rest|remaining|remainder|reserved?|reserving|"
                      r"little|bit|more|extra|another|divided)\b(?! an? (?:hour|minute|inch))")


def _used_in_parts(ingredient, steps):
    if re.search(r"\bdivided\b", _normalize(f"{ingredient['name']} {ingredient.get('passage') or ''}")[0]):
        return True
    core = _core_name(ingredient["name"])
    for step in steps:
        norm = _normalize(step["text"])[0]
        # "extra-virgin" describes the oil. It isn't an extra helping.
        sentences = re.split(r"[.!?;\n\f](?!\d)", norm.replace("extra-virgin", "").replace("extra virgin", ""))
        named = [s for s in sentences if _mentions(s, core)]
        uses_it = any(u["ingredient"] == ingredient["id"] for u in step.get("uses", []))
        if any(_PARTIAL.search(s) for s in (named or (sentences if uses_it else []))):
            return True
    return False


def step_amounts(recipe):
    """For each step, what to show beside each ingredient.

    "amount" always means the amount for that step. When it is None, "total" is
    what the whole recipe uses, if known. "all" means the step uses everything.
    """
    ingredients = {i["id"]: i for i in recipe["ingredients"]}
    steps_using = {}
    for number, step in enumerate(recipe["steps"]):
        for use in step.get("uses", []):
            steps_using.setdefault(use["ingredient"], set()).add(number)
    shown = []
    for step in recipe["steps"]:
        rows = []
        for use in step.get("uses", []):
            ingredient = ingredients.get(use["ingredient"])
            total = ingredient.get("amount") if ingredient else None
            amount = use.get("amount")
            if (not amount and total and len(steps_using[use["ingredient"]]) == 1
                    and not _used_in_parts(ingredient, recipe["steps"])):
                amount = total
            rows.append({"name": ingredient["name"] if ingredient else use.get("name"),
                         "amount": amount, "total": None if amount else total,
                         "all": bool(amount) and amount == total})
        shown.append(rows)
    return shown


def find_times(text):
    """Stated times that can be timed: [{"start", "end", "seconds"}].

    `start` and `end` are places in the text. A range uses its shorter time,
    because that is when to check the food.
    """
    norm, where = _normalize(text)
    found = []
    for amount in _find_amounts(norm):
        if amount.dimension != "time":
            continue
        seconds = amount.low * amount.factor
        last = found[-1] if found else None
        between = norm[last["stop"]:amount.start] if last else None
        if last and amount.factor < last["factor"] and re.fullmatch(r",? (?:and )?", between):  # "1 hour 30 minutes"
            last.update(stop=amount.end, factor=amount.factor, seconds=last["seconds"] + (0 if last["range"] else seconds))
        elif last and not last["range"] and re.fullmatch(r" to | ?- ?", between):  # "45 min to 1 hour"
            last.update(stop=amount.end, factor=amount.factor, range=True)
        else:
            found.append({"begin": amount.start, "stop": amount.end, "seconds": seconds, "factor": amount.factor,
                          "range": amount.low != amount.high})
    return [{"start": where[f["begin"]], "end": where[f["stop"] - 1] + 1, "seconds": round(f["seconds"])}
            for f in found if f["seconds"] >= 10]  # "a second pan" isn't a time


# --- Clips and the owner's edits ------------------------------------------

def valid_clip(start, end, duration, confidence="high"):
    """A {"start", "end"} clip, or None if it shouldn't be shown."""
    times = (start, end, duration)
    if confidence not in ("high", "medium"):
        return None
    if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in times):
        return None
    if start < 0 or end > duration + 0.5:  # AI times are rounded
        return None
    end = min(end, duration)
    return {"start": start, "end": end} if start < end else None


def _place_edit(recipe, edit):
    """The step a clip edit belongs to and its clip, or None and the reason it no longer fits."""
    texts = [_flat(_normalize(s["text"])[0]).strip() for s in recipe["steps"]]
    wanted = _flat(_normalize(edit["step_text"])[0]).strip()
    same = [i for i, t in enumerate(texts) if t == wanted]
    clip = valid_clip(edit["start"], edit["end"], recipe.get("duration"))
    if edit["video"] != recipe.get("video"):
        return None, "the video was replaced"
    if not same or (len(same) > 1 and edit.get("step") not in same):
        return None, "the step changed"
    if clip is None:
        return None, "the times don't fit the video"
    return (edit["step"] if edit.get("step") in same else same[0]), clip


def apply_edits(recipe, edits):
    """Return the recipe with the owner's edits on top.

    `edits` is {"note": str, "main_source": kind, "clips": [{"step": int,
    "step_text": str, "video": fingerprint, "start": s, "end": s}]}. A clip edit
    made for different step text or a different video is listed in "set_aside",
    never applied or deleted. Neither argument is changed.
    """
    result = copy.deepcopy(recipe)
    result["note"] = edits.get("note") or ""
    result["set_aside"] = []
    for edit in edits.get("clips", []):
        step, found = _place_edit(recipe, edit)
        if step is None:
            result["set_aside"].append({**edit, "reason": found})
        else:
            result["steps"][step]["clip"] = {**found, "edited": True}
    return result


def edit_clip(recipe, edits, step, start, end):
    """Return `edits` with this step's clip changed, or None if the times don't fit.

    Going back to the matched times removes the edit. Edits for other steps, and
    those set aside, are kept.
    """
    clip = valid_clip(start, end, recipe.get("duration"))
    if clip is None:
        return None
    kept = [e for e in edits.get("clips", []) if _place_edit(recipe, e)[0] != step]
    if clip != recipe["steps"][step].get("clip"):
        kept.append({"step": step, "step_text": recipe["steps"][step]["text"], "video": recipe["video"], **clip})
    return {**edits, "clips": kept}
