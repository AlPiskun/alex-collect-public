#!/usr/bin/env python3
"""What a card's title says about it, in one place.

The pipeline works these facts out of a title when it builds a batch: the
maker, the year, the card number, the player, the grade, the printing, the
category, and the SKU that comes of them. The website's own products have the
same title - it is the product's name and its Rank Math title - so a field a
product is missing can be worked out from it with the *same* rules rather than
a second set that slowly disagrees.

Everything here is a reading of words, never a guess and never a default: a
title that does not say who made the card has no brand, and ``brand`` comes
back empty. ``card_pipeline`` imports these names and keeps its own behaviour
exactly; the shop tools in ``product_fields`` import them too.
"""
from __future__ import annotations

import re
import unicodedata

# ------------------------------------------------------------------ brands
#: The makers a title is read for, in the order they are looked for. A title
#: naming none of them has no brand - the pipeline's own default ("O-Pee-Chee"
#: when the AI said nothing) belongs to the batch, not to a product that is
#: already on a website, so it is passed in by the caller that wants it.
KNOWN_BRANDS = [
    ("O-Pee-Chee",  r"O-?Pee-?Chee"),
    ("O-Pee-Chee",  r"\bOPC\b"),
    ("Topps",       r"\bTopps\b"),
    ("Parkhurst",   r"\bParkhurst\b"),
    ("Upper Deck",  r"\bUpper\s+Deck\b"),
    ("Bowman",      r"\bBowman\b"),
    ("Fleer",       r"\bFleer\b"),
    ("Score",       r"\bScore\b"),
    ("Pro Set",     r"\bPro\s*Set\b"),
    ("Panini",      r"\bPanini\b"),
]

#: A grade as the pipeline's titles write it: "EX-MT 6", "VG-EX 4", "NM 7".
GRADE_RE = re.compile(
    r"\b("
    r"GEM[\s\-]?MT|GEM|"
    r"NM[\s\-]?MT|"
    r"EX[\s\-]?MT|"
    r"VG[\s\-]?EX|"
    r"NM|MINT|EX|VG|GOOD|FAIR|POOR|PR|FR"
    r")\b\s*(\d+(?:\.\d+)?)?",
    re.IGNORECASE,
)


def extract_brand(seo_title, default_brand=""):
    """The maker a title names, or ``default_brand`` when it names none.

    The default is the caller's: the batch passes "O-Pee-Chee" because a card
    the AI left blank is that shop's card, while a product already on a website
    passes "" - a brand invented for a product that has none is a wrong brand
    on a live listing rather than a useful default.
    """
    for canonical, pattern in KNOWN_BRANDS:
        if re.search(pattern, str(seo_title or ""), re.IGNORECASE):
            return canonical
    return default_brand


def extract_year(seo_title):
    m = re.search(r"(\d{4}-\d{2}|\d{4})", str(seo_title or ""))
    return m.group(1) if m else ""


def extract_card_number(seo_title):
    m = re.search(r"#(\w+)", str(seo_title or ""))
    return m.group(1) if m else ""


def extract_player_name(seo_title, brand):
    m = re.match(r"^\s*(?:\d{4}-\d{2}|\d{4})\s+(.+?)#", str(seo_title or "").strip())
    if not m:
        return ""
    middle = m.group(1).strip()
    for _, pattern in KNOWN_BRANDS:
        stripped = re.sub(
            r"^\s*" + pattern + r"\s*", "", middle, flags=re.IGNORECASE
        )
        if stripped != middle:
            middle = stripped.strip()
            break
    if brand:
        middle = re.sub(
            r"^\s*" + re.escape(brand) + r"\s*", "", middle,
            flags=re.IGNORECASE
        ).strip()
    return middle


def brand_code(brand):
    """The letters a SKU opens with: "O-Pee-Chee" is OPC, "Topps" is TOPPS."""
    parts = re.split(r"[\s\-]+", str(brand or "").strip())
    parts = [p for p in parts if p]
    if len(parts) == 1:
        return parts[0].upper()
    letters = "".join(p[0].upper() for p in parts)
    return letters or str(brand or "").upper()


# ------------------------------------------------------- the printing, by name
#  Some vintage sets printed one card more than one way, and a title that
#  names the printing - "Dark Back", "Light Back", "Corrected Bio" - is a
#  different card: a different printing, a different price, a different
#  product. The SKU is what the website, the CSV and the comparison use to
#  tell two products apart, so the printing goes into the SKU. Two cards that
#  are otherwise identical (same year, number, player and grade) then no
#  longer share one SKU - which is how the light back of a card came to be
#  skipped as "already on the website" the moment the dark back existed.
#
#  The order matters twice over: the phrases are matched as whole words, so
#  "uncorrected" never matches "corrected", and the tokens come out in this
#  order, so one title always produces one SKU. ``woo_create`` keeps the same
#  list of phrases to decide whether a product found by SKU is really the card
#  it is looking for - a check in the suite keeps the two from drifting.
VARIETY_TOKENS = (
    ("dark back", "DB"),
    ("light back", "LB"),
    ("white back", "WB"),
    ("grey back", "GB"),
    ("gray back", "GB"),
    ("uncorrected", "UNCORR"),
    ("corrected", "CORR"),
)


def _variety_hits(title):
    """The printings a title names: ``(words, [(phrase, token, end), ...])``.

    ``words`` is the title as plain lower-case words - so "Dark-Back", "dark
    back" and "Dark  Back" are all the two words ``dark back`` - and ``end`` is
    where the phrase stops in that list, so a caller can read the printing out
    of the title itself. The hits come in :data:`VARIETY_TOKENS` order, which is
    what makes one title always produce one SKU; a printing is found once, so a
    title naming "grey back" and "gray back" names the one printing twice.
    """
    words = re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).split()
    hits, seen = [], set()
    for phrase, token in VARIETY_TOKENS:
        if token in seen:
            continue
        bits = phrase.split()
        for index in range(len(words) - len(bits) + 1):
            if words[index:index + len(bits)] == bits:
                hits.append((phrase, token, index + len(bits)))
                seen.add(token)
                break
    return words, hits


def variety_tokens(title):
    """The SKU tokens a title's printing earns, in a stable order.

    Only the words decide, so "Dark Back", "Dark-Back" and "dark back" are one
    printing, and a title that names two ("Corrected Bio Light Back") gets both
    tokens. A title naming no printing returns an empty list and keeps the SKU
    a card has always had.
    """
    return [token for _phrase, token, _end in _variety_hits(title)[1]]


def variety_names(title):
    """The printing a title names, written the way a buyer reads it.

    A card choice is read by a person, so the printing is the words the title
    itself uses, capitalised - "Dark Back", never the SKU's own "DB" - and a
    printing the title names at the end of a longer phrase keeps it: "Corrected
    Bio" is a different card from a bare "Corrected", so the word after those
    two phrases comes with them.

    A title naming no printing returns an empty list, and nothing is invented
    for it: most cards were printed one way, and a printing guessed at is a
    different card at a different price. Two printings named together come back
    in the order the title reads them.
    """
    words, hits = _variety_hits(title)
    names = []
    for phrase, _token, end in sorted(hits, key=lambda hit: hit[2]):
        start = end - len(phrase.split())
        shown = [word.capitalize() for word in words[start:end]]
        #  "Corrected Bio", "Uncorrected Bio": the words say which printing
        #  *and* what was corrected, and half of that names no card.
        if phrase in ("corrected", "uncorrected") and end < len(words) \
                and words[end] == "bio":
            shown.append("Bio")
        names.append(" ".join(shown))
    return names


def sku_component(text):
    """One piece of a SKU: letters, digits and single dashes, nothing else.

    A SKU travels through a CSV, an Excel sheet, a URL and a shop's own
    search box, so an accent, a space, a slash or a full stop in one is a way
    for the same card to be written two different ways - or for an import to
    refuse the row. Accents are folded to their plain letters ("Jérôme" is
    "Jerome") rather than dropped, so two cards do not become one.
    """
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return text


#  Windows forbids these characters in filenames: \ / : * ? " < > |
#  Also strip trailing dots/spaces (Windows disallows them at the end of a name)
_WIN_ILLEGAL_RE = re.compile(r'[\\/:*?"<>|]')


def sanitize_filename_component(text):
    """Strip characters that are illegal in Windows filenames (e.g. the
    '?' in a title like 'Baseball or Music?'), so downstream renames
    never hit WinError 123."""
    if not text:
        return ""
    text = _WIN_ILLEGAL_RE.sub("", text)
    text = text.rstrip(" .")
    return text


def grade_slug(grade):
    """A cleaned grade ("EX 5", "VG-EX") as a SKU piece ("EX-5", "VG-EX")."""
    if not grade:
        return ""
    return re.sub(r"\s+", "-", sanitize_filename_component(str(grade).strip()))


def card_sku(card):
    """The SKU this card is given when the batch writes its CSV.

    One definition, used twice: by :func:`build_rows`, where it becomes the
    product's SKU, and by the eBay Quick List, where it is what a card marked
    to skip is recognized by on every later batch. Two spellings of the same
    SKU would mean a skip that stops working the moment the card is listed.
    """
    code = brand_code(card["brand"])
    grade_component = grade_slug(card["grade"])  # e.g. "EX-5", "VG-3"
    #  The printing is part of the SKU (see VARIETY_TOKENS): a dark back
    #  and a light back of one card are two products, and one SKU for both
    #  meant the second was skipped as already there.
    sku_bits = ([code + str(card["year"]), card["card_num"], card["last"],
                 grade_component] + variety_tokens(card["seo_title"]))
    return "-".join(bit for bit in (sku_component(piece)
                                    for piece in sku_bits) if bit)


# ------------------------------------------------------- the grade, in a title
def _grade_at_end(text):
    """The match for the grade a title ends with, or ``None``.

    Only a grade at the *end* counts. A title's own words are a player's name
    first ("Bob Good", "Fair Oaks"), so reading a grade out of the middle of
    one would turn a player into a condition - and the grade a batch uses comes
    from the AI's own estimate, never from the title.
    """
    text = str(text or "").strip().rstrip(".,;: ")
    found = None
    for match in GRADE_RE.finditer(text):
        #  Nothing may follow it but the end of the title: "Bob Good #7" is a
        #  player and a number, and a grade with words after it is not the
        #  grade the title ends with.
        if match.end() == len(text.rstrip()):
            found = match
    return found


def _grade_text(match):
    """One grade match as this app writes it: "EX-MT 6", "VG-EX 4", "NM 7"."""
    label = re.sub(r"\s+", "-", match.group(1).strip().upper())
    number = str(match.group(2) or "").strip()
    return ("%s %s" % (label, number)).strip() if number else label


def grade_from_title(title):
    """The grade a title states at its end, cleaned ("EX-MT 6"), or ""."""
    match = _grade_at_end(title)
    return _grade_text(match) if match else ""


#: The words that are a grade rather than a team: a graded card names its
#: grader and the number he gave it ("PSA 8", "BGS 9.5", "SGC 84") the way a
#: raw title states "EX-MT 6", and neither of them belongs in a team.
SLAB_RE = re.compile(r"\b(PSA|BGS|SGC|KSA|CGC|CSG|HGA|GMA)\s*(\d{1,2}(?:\.\d)?)\b",
                     re.IGNORECASE)


#: What a title puts in brackets - "(Miscut)", "(Trimmed)", "(see photos)" -
#: is the seller's own note about the card, not the card's name: a card choice
#: leaves it out, and only puts it back when two cards would read the same
#: without it.
PAREN_RE = re.compile(r"\(([^()]*)\)")


def notes_from_title(title):
    """The words a title puts in brackets, in order (``("Miscut",)``)."""
    return tuple(note for note in (_one_line(part) for part
                                   in PAREN_RE.findall(str(title or ""))) if note)


def without_notes(text):
    """The words a text says outside its brackets."""
    return _one_line(PAREN_RE.sub(" ", str(text or ""))).strip(" \t-–—,;:")


def _after_number(title, card_num):
    """The words a title puts after its card number, or "" when it has none.

    Every title this app writes has one shape - "1969-70 O-Pee-Chee Bobby
    Rousseau #9 Montreal Canadiens" - so what follows the number is the card's
    team, and sometimes its grade. A title with no number, or nothing after
    it, has no tail at all.
    """
    number = str(card_num or "").strip()
    if not number:
        return ""
    text = str(title or "")
    match = re.search(r"#\s*" + re.escape(number) + r"(?!\w)", text)
    if not match:
        return ""
    return text[match.end():].strip(" \t-–—,;:")


#: A year as a title writes it, at either end of one ("1969-70", "1991").
_YEAR_RE = re.compile(r"\b(?:\d{4}-\d{2}|\d{4})\b")


def team_from_title(title):
    """The club a title names, read from the words after its card number.

    The team is a card's own word, written where the batch's titles put it:
    ``1969-70 O-Pee-Chee Bobby Rousseau #9 Montreal Canadiens``. So the tail of
    the title is read once the number is passed, less what the whole set shares
    and what is stated elsewhere - the year and the maker ("... 1969-70
    O-Pee-Chee" at the end of a title is the same year and maker, written
    last), the grade ("EX-MT 6", or a slab's own "PSA 8") and the seller's
    bracketed note ("(Miscut)"). The printing a title names - "Dark Back",
    "Corrected Bio" - is taken out of it as well: that is the card, not the
    club, and a card choice carries it in a piece of its own. A title with
    nothing else after its number names no team, and none is made up for it: a
    guess at a club is a wrong club on a live listing.
    """
    tail = _after_number(title, extract_card_number(title))
    if not tail:
        return ""
    tail = without_notes(tail)
    tail = SLAB_RE.sub(" ", tail)
    tail = GRADE_RE.sub(" ", tail)
    tail = _YEAR_RE.sub(" ", tail)
    for _canonical, pattern in KNOWN_BRANDS:
        tail = re.sub(r"\b" + pattern + r"\b", " ", tail, flags=re.IGNORECASE)
    #  The printing, however the title spells it ("Dark-Back", "dark back"):
    #  it is the card's own word and the choice carries it by itself, so the
    #  team is what is left once it is gone.
    for name in variety_names(title):
        tail = re.sub(r"\b" + r"\W+".join(re.escape(word) for word in
                                           name.lower().split()) + r"\b",
                      " ", tail, flags=re.IGNORECASE)
    return _one_line(tail).strip(" \t-–—,;:")


def grade_stated(title, told=None):
    """The grade a title states, wherever in the title it states one.

    :func:`grade_from_title` reads only a grade at the *end* of a title, which
    is where a batch writes it. A card choice reads a little wider, because it
    says the grade only when the title really carries one: at the end, just
    after the card number ("#12 EX-MT 6 Chicago Black Hawks"), or as a slab's
    own ("PSA 8"). A title stating none of them has no grade.
    """
    told = told if told is not None else facts(title)
    if told.get("grade"):
        return told["grade"]
    slab = SLAB_RE.search(str(title or ""))
    if slab:
        return ("%s %s" % (slab.group(1).upper(), slab.group(2))).strip()
    tail = _after_number(title, told.get("card_num"))
    found = GRADE_RE.search(tail) if tail else None
    return _grade_text(found) if found else ""


def keyword_from_title(title):
    """The search phrase a title states: the year, the maker and the player.

    "1991 O-Pee-Chee Dallas Smith #12 EX-MT 6 Chicago Black Hawks" is a product
    name - a buyer does not type a condition, a card number or a team into a
    search box, and a keyword that does is the whole title again. The phrase is
    the three words that identify the card in a search: ``1991 O-Pee-Chee
    Dallas Smith``.

    This is the same thing the batch's own focus keyword says: the AI is asked
    for the "best high-volume search phrase, matching the title exactly", and
    for a card that is the year, the maker and the player. A product already on
    a website has no AI document, so the same phrase is read out of its title.

    A part the title does not state is left out rather than guessed, and a
    title that states none of the three has no keyword in it at all.
    """
    told = {"brand": extract_brand(title, ""), "year": extract_year(title),
            "player": ""}
    told["player"] = extract_player_name(title, told["brand"])
    return _keyword_words(told)


def _keyword_words(told):
    """The year, the maker and the player, each once, in that order."""
    words, seen = [], set()
    for word in ((told or {}).get("year"), (told or {}).get("brand"),
                 (told or {}).get("player")):
        word = " ".join(str(word or "").split())
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        words.append(word)
    return " ".join(words)


# ---------------------------------------------------- category / sub-category
SPORT_KEYWORDS = {
    "Hockey Card": [
        r"\bhockey\b", r"\bnhl\b", r"\bstanley cup\b", r"\bgoalie\b",
        r"\bgoaltender\b", r"\bcenterman\b", r"\bleft wing\b", r"\bright wing\b",
        r"\bdefenseman\b", r"\bmaple leafs\b", r"\bcanadiens\b", r"\bbruins\b",
        r"\bblackhawks\b", r"\bred wings\b", r"\boilers\b", r"\bflames\b",
        r"\bcanucks\b", r"\bsenators\b", r"\bpredators\b", r"\bavalanche\b",
        r"\bsharks\b", r"\bducks\b", r"\bpenguins\b", r"\bflyers\b",
        r"\bcapitals\b", r"\bislanders\b", r"\bdevils\b", r"\bsabres\b",
        r"\blightning\b", r"\bhurricanes\b", r"\bcoyotes\b", r"\bblue jackets\b",
        r"\bnordiques\b", r"\bwhalers\b", r"\bnorth stars\b", r"\bwild\b",
    ],
    "Baseball Card": [
        r"\bbaseball\b", r"\bmlb\b", r"\bpitcher\b", r"\boutfielder\b",
        r"\bshortstop\b", r"\bworld series\b", r"\byankees\b", r"\bred sox\b",
        r"\bdodgers\b", r"\bgiants\b", r"\bcubs\b", r"\bmets\b", r"\bbraves\b",
        r"\bastros\b", r"\bcardinals\b", r"\bphillies\b", r"\btigers\b",
        r"\bguardians\b", r"\bathletics\b", r"\bpirates\b", r"\bbrewers\b",
        r"\bmariners\b", r"\bpadres\b", r"\breds\b", r"\btwins\b", r"\bangels\b",
        r"\bblue jays\b", r"\brockies\b", r"\bmarlins\b", r"\bnationals\b",
        r"\brays\b", r"\bwhite sox\b", r"\broyals\b", r"\borioles\b",
    ],
    "Basketball Card": [
        r"\bbasketball\b", r"\bnba\b", r"\bpoint guard\b", r"\bshooting guard\b",
        r"\bsmall forward\b", r"\bpower forward\b", r"\bdunk\b", r"\brebound\b",
        r"\blakers\b", r"\bceltics\b", r"\bbulls\b", r"\bwarriors\b", r"\bnets\b",
        r"\bknicks\b", r"\bheat\b", r"\bspurs\b", r"\brockets\b",
        r"\bmavericks\b", r"\bsuns\b", r"\bclippers\b", r"\bnuggets\b",
        r"\btrail blazers\b", r"\bjazz\b", r"\bgrizzlies\b", r"\bpelicans\b",
        r"\btimberwolves\b", r"\bthunder\b", r"\bmagic\b", r"\bhawks\b",
        r"\bhornets\b", r"\bpistons\b", r"\bpacers\b", r"\bbucks\b",
        r"\bcavaliers\b", r"\b76ers\b", r"\bsixers\b", r"\braptors\b",
    ],
    "Football Card": [
        r"\bfootball\b", r"\bnfl\b", r"\bcfl\b", r"\bquarterback\b",
        r"\brunning back\b", r"\bwide receiver\b", r"\btouchdown\b",
        r"\btight end\b", r"\blinebacker\b", r"\bcowboys\b", r"\bpatriots\b",
        r"\bpackers\b", r"\bsteelers\b", r"\b49ers\b", r"\bniners\b",
        r"\beagles\b", r"\bbears\b", r"\bbroncos\b", r"\braiders\b",
        r"\bchargers\b", r"\bchiefs\b", r"\bbills\b", r"\bdolphins\b",
        r"\bbengals\b", r"\bbrowns\b", r"\bravens\b", r"\btitans\b",
        r"\bcolts\b", r"\bjaguars\b", r"\btexans\b", r"\bcommanders\b",
        r"\bredskins\b", r"\bvikings\b", r"\blions\b", r"\bfalcons\b",
        r"\bsaints\b", r"\bbuccaneers\b", r"\brams\b", r"\bseahawks\b",
    ],
}

NON_SPORTS_KEYWORDS = [
    r"\bnon-?sports?\b", r"\bstar wars\b", r"\bmarvel\b", r"\bdc comics\b",
    r"\bgarbage pail kids\b", r"\bpok[eé]mon\b", r"\bmagic:? the gathering\b",
    r"\byu-?gi-?oh\b", r"\bdisney\b", r"\btrading card game\b", r"\btcg\b",
    r"\bwacky packages\b", r"\bmars attacks\b", r"\bbatman\b", r"\bsuperman\b",
    r"\bspider-?man\b", r"\bx-?men\b",
]


def detect_sport_category(text):
    """``("Sports Card", "Hockey Card")`` for the sport a text is about.

    The sport is decided by the words a title, a description and its tags
    already use. A text that names no sport at all lands where this shop puts
    such cards - "Sports Card > Hockey Card" - which is the batch's own rule
    for every card it has ever written, so a product given a category this way
    is filed exactly as the batch files cards without sport words.
    """
    lower = str(text or "").lower()

    for pattern in NON_SPORTS_KEYWORDS:
        if re.search(pattern, lower, re.IGNORECASE):
            return "Non Sports Card", ""

    scores = {}
    for sub, patterns in SPORT_KEYWORDS.items():
        count = sum(1 for p in patterns if re.search(p, lower, re.IGNORECASE))
        if count:
            scores[sub] = count

    if not scores:
        return "Sports Card", "Hockey Card"

    best_sub = max(scores, key=scores.get)
    return "Sports Card", best_sub


def names_sport(text):
    """Whether a text names a sport (or a kind of card) this shop files."""
    lower = str(text or "").lower()
    if any(re.search(pattern, lower, re.IGNORECASE)
           for pattern in NON_SPORTS_KEYWORDS):
        return True
    return any(re.search(pattern, lower, re.IGNORECASE)
               for patterns in SPORT_KEYWORDS.values()
               for pattern in patterns)


def category_label(category, subcategory):
    return category if not subcategory else f"{category} > {subcategory}"


def category_names(text):
    """The category path a text names, parent first: ``["Sports Card", ...]``."""
    category, subcategory = detect_sport_category(text)
    return [name for name in (category, subcategory) if name]


# ---------------------------------------------------------- the words, once
def _tag_words(told):
    """The words a title states, in the order a card's tags are read."""
    words, seen = [], set()
    for word in (told["year"], told["brand"], told["player"],
                 ("#" + told["card_num"]) if told["card_num"] else ""):
        word = str(word or "").strip()
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        words.append(word)
    return words


def tags_from_title(title):
    """The tags a title already states: the year, the maker, the player, #no.

    Nothing is added to them: a tag that is not in the product's own name is a
    word the seller did not write, and the batch's tags come from the AI, not
    from here.
    """
    return _tag_words(facts(title))


def facts(title):
    """Everything one title says about its card, and nothing it does not.

    ``brand``, ``grade`` and ``team`` are empty when the title names none of
    them, ``sku`` is empty when the title does not say enough to build one, and
    ``keyword`` is the search phrase the title states - the year, the maker and
    the player.
    """
    title = str(title or "").strip()
    brand = extract_brand(title, "")
    year = extract_year(title)
    card_num = extract_card_number(title)
    player = extract_player_name(title, brand)
    grade = grade_from_title(title)
    told = {
        "title": title,
        "brand": brand,
        "year": year,
        "card_num": card_num,
        "player": player,
        "last": player.split()[-1] if player else "",
        "grade": grade,
        #  The printing a title names - "Dark Back", "Light Back" - read out in
        #  words: a dark back and a light back of one card are two cards, and
        #  the eBay choice has to say so (3.96).
        "printing": variety_names(title),
        "team": team_from_title(title),
        "notes": notes_from_title(title),
        "keyword": "",
        "categories": category_names(title),
        "tags": [],
        "sku": "",
    }
    told["keyword"] = _keyword_words(told)
    told["tags"] = _tag_words(told)
    if told["year"] and told["card_num"] and told["last"]:
        #  The same function the batch's CSV uses, given the facts the title
        #  states - so a SKU worked out here and a SKU worked out by a batch
        #  agree word for word when they are given the same card.
        told["sku"] = card_sku({"brand": told["brand"], "year": told["year"],
                                "card_num": told["card_num"],
                                "last": told["last"], "grade": told["grade"],
                                "seo_title": title})
    return told


# ------------------------------------------------- a card choice, for eBay
#: How many characters a variation's value - the "Card choice" a buyer picks
#: from - may hold. eBay's own variations editor does not refuse a longer one:
#: it cuts it, and the seller is left looking at "… Montreal Cana" with the
#: team it named gone. Two cards cut at the same place are then one value, so a
#: card choice is built to fit rather than left to be cut.
VARIATION_LIMIT = 50

#: How many characters eBay holds in a variation's own custom label - its
#: "Custom label (SKU)". Longer than this is cut where it is typed, so two
#: labels that differ only past the ceiling are one label by the time eBay
#: reads them - and eBay refuses a set whose variations share a label.
SKU_LIMIT = 80


def _one_line(text):
    """One line of text, whatever whitespace was handed in."""
    return re.sub(r"\s+", " ", str(text if text is not None else "")).strip()


def _fit(text, limit):
    """``text`` in at most ``limit`` characters, cut between words.

    Cutting between words is the whole point: a seller's own set showed eBay's
    cut through "Canadiens" ("... Montreal Cana"), so a card choice keeps whole
    words and drops the rest. A single word longer than the whole limit is the
    one case where there is no space to cut at.
    """
    text = _one_line(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.strip(" \t-–—,;:")


def variation_parts(title):
    """The pieces a card choice is made of: number, player, grade, printing, team.

    Only what the title states: a card with no grade in its title has no grade
    piece, one naming no team has no team piece, and one that says nothing
    about its printing has no printing piece. The year and the maker are never
    pieces - every card in one set shares them, so they spend the characters
    that tell two cards apart - and neither is a bracketed note, which is kept
    aside as ``note`` for the one job it has: telling two cards apart when
    their choices would otherwise read the same.

    The printing is a piece of its own because it is a card of its own: a dark
    back and a light back of one card are two products at two prices, and the
    words that say which one this is are the last words a menu should lose.
    """
    told = facts(title)
    number = str(told["card_num"] or "").strip()
    return {
        "number": ("#" + number) if number else "",
        "player": without_notes(told["player"]),
        "grade": grade_stated(title, told),
        "printing": _one_line(" ".join(told["printing"])),
        "team": _one_line(told["team"]),
        "note": _one_line(" ".join(told["notes"])),
    }


def _unique(label, taken, limit):
    """``label`` if nobody holds it, else the same words and " (2)", " (3)".

    eBay merges two variation values that share one name, and a variation a
    buyer cannot pick is a card the seller cannot sell, so a second card the
    same in every piece it names is given a number of its own.
    """
    if label.casefold() not in taken:
        return label
    for number in range(2, 1000):
        suffix = " (%d)" % number
        head = _fit(label, limit - len(suffix)).strip(" \t-–—,;:")
        candidate = head + suffix
        if candidate.casefold() not in taken:
            return candidate
    return label


def _reading(part, aside="", limit=VARIATION_LIMIT):
    """One card choice from a card's pieces, with a bracketed aside if asked.

    The pieces go in the order a buyer reads a card by - number, player, grade,
    printing, team - and are given up from the least telling to the most when
    the reading is too long: the team first, then the grade, then the printing,
    then the player's own words. So a cut always falls between words, and the
    card number, which is what tells two cards of one set apart, stays. The
    printing outlasts the grade because it is what makes a dark back a
    different card from the light back, while a grade is one card's condition:
    "#12 Jean-Claude Bergeron-Vaillancourt Dark Back" still names two cards a
    menu can tell apart, and the grade it gave up is on the card itself. A
    number on its own says almost nothing about a card, so when nothing but the
    number fits, as much of the whole reading as fits between words is used
    instead.

    ``aside`` is a title's bracketed words, put back only to tell two cards
    apart. The card keeps as much of itself as it can and the aside gives up
    its own words first - all of them, then only the first - so a long note
    never costs the player or the grade. Returns "" when nothing fits whole, so
    the caller can try shorter words rather than a cut one.
    """
    number, player, grade, printing, team = (part["number"], part["player"],
                                             part["grade"], part["printing"],
                                             part["team"])
    pieces = (number, player, grade, printing, team)
    #  Given up from the least telling to the most: no team, then no grade,
    #  then no printing, then only the number. Written out rather than sliced,
    #  because the printing sits inside the reading but is dropped after the
    #  grade, not before it.
    identities = (pieces, (number, player, grade, printing),
                  (number, player, printing), (number, player), (number,))
    words = str(aside or "").split()
    tags = []
    if words:
        tags.append("(%s)" % _one_line(aside))
        if len(words) > 1:
            tags.append("(%s)" % words[0])
    else:
        tags.append("")
    whole = _one_line(" ".join(words for words in
                               (pieces + (tags[0],)) if words))
    for identity in identities:
        for tag in tags:
            text = _one_line(" ".join(piece for piece in identity + (tag,)
                                      if piece))
            if not text or len(text) > limit:
                continue
            if text == pieces[0] and whole and whole != text:
                return _fit(whole, limit)
            return text
    return _fit(whole, limit) if whole else ""


def variation_label(title, taken=(), limit=VARIATION_LIMIT):
    """One card choice on its own: :func:`variation_labels` for one title.

    See :func:`variation_labels` for the pieces and for what happens when a
    second card would read the same.
    """
    return variation_labels([title], taken, limit)[0]


def variation_labels(titles, taken=(), limit=VARIATION_LIMIT):
    """One card choice per title, each unique among all of them, in order.

    A choice is built from the pieces a buyer reads a card by - its number, the
    player, the grade the title states and the team it names - so one set's
    choices sort by card number and a card can be found in the menu.

    Brackets are left out: "(Miscut)", "(Trimmed)" and "(see photos)" are the
    seller's notes about a card, not its name, and a menu full of them is a
    menu that says nothing. They come back in only when two cards would read
    the same without them, which is exactly when they are worth something: all
    of the words when they fit, and the first one when they do not. A card with
    no brackets - or two cards bracketed alike - falls back to " (2)", " (3)".

    ``taken`` is every choice already spoken for outside this set. A title that
    names none of the pieces is its own words, cut to fit: it is still the only
    thing there is to tell that card from the others.
    """
    limit = max(1, int(limit))
    spoken = {_one_line(value).casefold() for value in taken or ()
              if _one_line(value)}
    titles = list(titles or ())
    parts = [variation_parts(title) for title in titles]
    plain = [_reading(part, "", limit) or _fit(title, limit)
             for part, title in zip(parts, titles)]
    shared = {}
    for text in plain:
        shared[text.casefold()] = shared.get(text.casefold(), 0) + 1
    labels = ["" for _ in titles]

    def give(index, candidates):
        """The first of ``candidates`` nobody holds, given to that card."""
        for candidate in candidates:
            if candidate and candidate.casefold() not in spoken:
                spoken.add(candidate.casefold())
                labels[index] = candidate
                return True
        return False

    def bracketed(index):
        """The readings that put the title's bracketed words back in."""
        note = parts[index]["note"]
        if not note:
            return []
        words = note.split()
        asides = [note, words[0]] if len(words) > 1 else [note]
        return [_reading(parts[index], aside, limit) for aside in asides]

    #  A card whose own title says what makes it different gets those words
    #  first: otherwise which card was added before the other would decide it,
    #  and the seller reading the menu would learn nothing either way.
    for index, base in enumerate(plain):
        if not (parts[index]["note"] and shared[base.casefold()] > 1):
            continue
        if not give(index, bracketed(index)):
            #  Two cards bracketed alike: this one is told apart by a number,
            #  after the words that say what it is, never by the plain reading
            #  a card with no brackets is about to take.
            told = _reading(parts[index], parts[index]["note"], limit) or base
            give(index, [_unique(told, spoken, limit)])
    for index, base in enumerate(plain):
        if labels[index]:
            continue
        if not give(index, [base] + bracketed(index)):
            give(index, [_unique(base, spoken, limit)])
    return labels
