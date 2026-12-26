"""Safety rules. Pure functions over structured fields only: free text from
restaurant data is never read here, so it cannot change a decision.
Unknown or missing data is treated as unsafe."""
from dataclasses import dataclass

DIETS = ("veg", "jain", "eggetarian", "nonveg")

# Spellings only. Peanut and tree nut are deliberately separate allergens.
ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "tree nuts": "tree_nut", "tree nut": "tree_nut", "treenut": "tree_nut", "tree_nuts": "tree_nut",
    "milk": "dairy", "lactose": "dairy", "wheat": "gluten",
    "soya": "soy", "eggs": "egg", "prawn": "shellfish", "shrimp": "shellfish",
}

KNOWN = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")

def norm_allergens(a: str) -> set:
    a = a.strip().lower()
    if a in ("nut", "nuts"):                      # ambiguous, so block both
        return {"peanut", "tree_nut"}
    return {ALIASES.get(a, a.replace(" ", "_"))} if a else set()

@dataclass(frozen=True)
class Profile:
    diet: str
    allergens: frozenset = frozenset()
    budget: int = 500

    def __post_init__(self):
        if self.diet not in DIETS:
            raise ValueError(f"unknown diet: {self.diet!r}")
        found = frozenset(x for a in self.allergens for x in norm_allergens(a))
        if found - set(KNOWN):
            # The dataset cannot prove a dish is free of an allergen it never records.
            raise ValueError(f"unsupported allergen(s): {sorted(found - set(KNOWN))}")
        object.__setattr__(self, "allergens", found)

@dataclass(frozen=True)
class Dish:
    id: str
    restaurant_id: str
    name: str
    price: int
    food_type: str | None          # "veg" | "egg" | "nonveg"
    jain: bool | None
    allergens: frozenset | None    # None = not declared

ALLOWED_TYPES = {"veg": {"veg"}, "jain": {"veg"},
                 "eggetarian": {"veg", "egg"}, "nonveg": {"veg", "egg", "nonveg"}}

def violations(dish: Dish, profile: Profile) -> list[str]:
    out = []
    if dish.food_type not in ALLOWED_TYPES[profile.diet]:
        out.append(f"not allowed on a {profile.diet} diet")
    elif profile.diet == "jain" and dish.jain is not True:
        out.append("not marked Jain-friendly")
    if profile.allergens:
        if dish.allergens is None:
            out.append("allergens not declared")
        else:
            hit = profile.allergens & {x for a in dish.allergens for x in norm_allergens(a)}
            if "egg" in profile.allergens and dish.food_type == "egg":
                hit |= {"egg"}
            if hit:
                out.append("contains " + ", ".join(sorted(hit)))
    return out
