"""Conservative text checks; not a general data-loss prevention system."""
import re
import unicodedata

def normalize(text):
    if not isinstance(text,str): raise TypeError("Expected text")
    text=unicodedata.normalize("NFKC",text).casefold()
    return "".join(c for c in text if unicodedata.category(c)!="Cf")

def content_check(field, forbidden):
    terms=tuple(normalize(t) for t in forbidden)
    if not terms or any(not t for t in terms): raise ValueError("Nonempty forbidden terms required")
    def check(args):
        try:
            text=normalize(args[field])
            return all(term not in text for term in terms)
        except (KeyError,TypeError,ValueError):
            return False
    return check
