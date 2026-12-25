"""Conservative text checks; not a general data-loss prevention system."""
import re
import unicodedata

MATCH_MODES = ("word", "substring")

# Characters that continue a "word": letters, digits, marks and underscore.
_WORD = r"[^\W]|_"


def normalize(text):
    if not isinstance(text,str): raise TypeError("Expected text")
    text=unicodedata.normalize("NFKC",text).casefold()
    return "".join(c for c in text if unicodedata.category(c)!="Cf")

def _is_word_char(char):
    return char == "_" or unicodedata.category(char)[0] in "LNM"

def _term_pattern(term):
    """Match a normalized term, requiring a word boundary at each word-character edge."""
    prefix = "(?<!" + _WORD + ")" if _is_word_char(term[0]) else ""
    suffix = "(?!" + _WORD + ")" if _is_word_char(term[-1]) else ""
    return re.compile(prefix + re.escape(term) + suffix)

def content_check(field, forbidden, *, match="word"):
    """Reject arguments whose `field` contains a forbidden term.

    `match="word"` (default) matches whole words only, using Unicode-aware
    boundaries: the term may not be directly preceded or followed by a letter,
    digit, combining mark or underscore at an edge that is itself a word
    character. `match="substring"` restores the earlier behavior of matching
    anywhere inside the text.
    """
    if match not in MATCH_MODES: raise ValueError("match must be 'word' or 'substring'")
    terms=tuple(normalize(t) for t in forbidden)
    if not terms or any(not t for t in terms): raise ValueError("Nonempty forbidden terms required")
    patterns=tuple(_term_pattern(t) for t in terms) if match=="word" else None
    def check(args):
        try:
            text=normalize(args[field])
            if patterns is None:
                return all(term not in text for term in terms)
            return not any(pattern.search(text) for pattern in patterns)
        except (KeyError,TypeError,ValueError):
            return False
    return check
