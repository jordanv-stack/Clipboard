"""Turn messy names, addresses and care types into comparable forms.

Example: "1250 Northwest Franklin Street" and "1250 NW Franklin St" both become
"1250 nw franklin st", so they compare as equal.
"""
import re
from difflib import SequenceMatcher

from . import config

STREET_WORDS = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "drive": "dr", "lane": "ln",
    "boulevard": "blvd", "court": "ct", "place": "pl", "parkway": "pkwy", "highway": "hwy",
    "pike": "pike", "pk": "pike", "terrace": "ter", "circle": "cir", "square": "sq",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
    "saint": "st",
}

# Words that don't help tell two facility names apart.
NAME_STOPWORDS = {"the", "of", "at", "and", "&", "a"}
NAME_WORDS = {"rehab": "rehabilitation", "centre": "center", "healthcare": "health care"}


def _words(text):
    return re.sub(r"[^a-z0-9& ]+", " ", (text or "").lower()).split()


def street(text):
    return " ".join(STREET_WORDS.get(w, w) for w in _words(text))


def is_po_box(text):
    return bool(re.match(r"^\s*p\.?\s*o\.?\s*box\b", text or "", re.I))


def zip5(text):
    return (text or "").strip()[:5]


def address_key(street_text, city, state):
    """Key for 'same physical address'. Zip is left out on purpose: a wrong zip in the CRM
    should show up as a field fix, not stop the match."""
    return (street(street_text), " ".join(_words(city)), (state or "").strip().upper())


def name(text):
    words = []
    for w in _words(text):
        w = NAME_WORDS.get(w, w)
        words += [x for x in w.split() if x not in NAME_STOPWORDS]
    return " ".join(words)


def name_similarity(a, b):
    return SequenceMatcher(None, name(a), name(b)).ratio()


def phone_digits(text):
    return re.sub(r"\D", "", text or "")[-10:]


def care_types(offerings):
    """Website badges -> CRM care_type string, e.g. ['Assisted Living', 'Memory Support']
    -> 'Assisted Living; Memory Care'. Unknown wording is passed through unchanged."""
    mapped = []
    for o in offerings:
        value = config.CARE_TYPE_MAP.get(o.strip().lower(), o.strip())
        if value not in mapped:
            mapped.append(value)
    return config.CARE_TYPE_SEPARATOR.join(mapped)


def unknown_care_types(offerings):
    return [o for o in offerings if o.strip().lower() not in config.CARE_TYPE_MAP]


def same_care_types(a, b):
    split = lambda s: {x.strip().lower() for x in (s or "").split(";") if x.strip()}
    return split(a) == split(b)
