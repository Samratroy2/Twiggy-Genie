"""Deterministic reading of the user's own words. Only the user's messages pass
through here, never tool output, so restaurant text cannot set or lift a limit."""
import re

WORD = (r"(?:tree[ _-]?nuts?|peanuts?|groundnuts?|nuts?|dairy|milk|lactose|gluten|wheat|"
        r"soya?|eggs?|shellfish|prawns?|shrimp)")
LIST = rf"{WORD}(?:\s*(?:,|and|or|&|aur)\s*{WORD})*"
BEFORE = rf"\b(?:no|without|allergic to|allergy to|avoid|bina|free of)\s+(?:any\s+)?({LIST})\b"
AFTER = rf"\b({LIST})(?:[- ]free\b|\s+allerg|\s+(?:nahi|nahin|mat)\b)"

YES = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|ok|okay|sure|haan|han|ha)[\s,!.]*)?"
    r"(?:yes|yeah|yep|yup|ok|okay|sure|haan|han|ha|please|confirm(?:ed)?|go ahead|do it|"
    r"place (?:it|the order|order)|order (?:it|kar do)|kar do)"
    r"(?:\s+(?:please|ji))?[\s!.]*$", re.I)

def is_yes(text: str) -> bool:
    """The whole message must be an agreement: 'yes but make it two' is not."""
    return bool(YES.match(text))

def read_limits(text: str, current: dict) -> dict:
    t = text.lower()
    out = dict(current)
    found = set(out.get("allergens", []))
    for pattern in (BEFORE, AFTER):
        for m in re.finditer(pattern, t):
            for w in re.findall(WORD, m.group(1)):
                w = re.sub(r"[_-]", " ", w)
                if w in ("nut", "nuts"):
                    found |= {"peanut", "tree_nut"}
                elif w.startswith("tree"):
                    found.add("tree_nut")
                else:
                    found.add({"peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
                               "milk": "dairy", "lactose": "dairy", "wheat": "gluten", "soya": "soy",
                               "eggs": "egg", "prawn": "shellfish", "prawns": "shellfish",
                               "shrimp": "shellfish"}.get(w, w))
    if found:
        out["allergens"] = sorted(found)
    if re.search(r"\bjain\b", t):
        out["diet"] = "jain"
    elif out.get("diet") != "jain" and re.search(r"(?<!non)(?<!non[- ])\b(?:vegetarian|veg)\b", t):
        out["diet"] = "veg"
    if m := re.search(r"(?:under|below|within|less than|max(?:imum)?)\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})"
                      r"(?!\d|\s*(?:min|hour|km))", t) or re.search(r"(\d{2,6})\s*(?:ke andar|se kam)", t):
        out["max_total"] = int(m.group(1))
    if m := re.search(r"(?:in|within|under)\s*(\d{1,3})\s*min", t):
        out["max_eta"] = int(m.group(1))
    return out
