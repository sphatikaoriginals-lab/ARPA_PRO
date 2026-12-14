"""
Salt-form normalisation for ARPA_Pro.

Indian drug catalogues often list the base molecule AND its salt as two separate
ingredients of the same product, e.g. Thyronorm shows "Levothyroxine" plus
"Levothyroxine sodium", and valproate products show "Valproic acid" plus
"Valproate sodium". They are one active moiety. Left alone they inflate the
total strength, raise a false duplicate-therapy flag, and double every DDI,
organ and target entry for that drug.

This module merges such rows back into one, keeping the row the rest of the
clinical database is keyed on (the one with an ATC code) and recording which
salt names were merged, so nothing is hidden from the clinician.

It never merges two genuinely different molecules: a pair must either be
"<base> <salt token>" by name, or appear in EXPLICIT_SALT_PAIRS below.
"""
from __future__ import annotations

import re

# Salt / hydrate / ester / particle-size qualifiers that follow a base name.
SALT_TOKENS: frozenset[str] = frozenset({
    "sodium", "potassium", "calcium", "magnesium", "zinc", "aluminium", "aluminum",
    "hydrochloride", "hcl", "dihydrochloride", "hydrobromide", "hydroiodide",
    "sulfate", "sulphate", "bisulfate", "phosphate", "diphosphate", "nitrate",
    "maleate", "fumarate", "tartrate", "bitartrate", "succinate", "citrate",
    "acetate", "benzoate", "gluconate", "lactate", "malate", "oxalate", "orotate",
    "besylate", "mesylate", "tosylate", "esylate", "napadisylate", "xinafoate",
    "pamoate", "embonate", "stearate", "palmitate", "valerate", "propionate",
    "dipropionate", "furoate", "butyrate", "caproate", "decanoate", "enanthate",
    "undecanoate", "aspartate", "glycinate", "arginine", "lysine", "meglumine",
    "trometamol", "tromethamine", "choline", "diolamine", "olamine", "erbumine",
    "bromide", "chloride", "iodide", "fluoride",
    "hydrate", "monohydrate", "dihydrate", "trihydrate", "hemihydrate", "anhydrous",
    "micronized", "micronised", "nanocrystals", "base",
    "proxetil", "axetil", "hyclate", "disoproxil", "alafenamide", "etexilate",
    "mofetil", "pivoxil", "medoxomil", "cilexetil", "clathrate", "betadex clathrate",
    "dipivoxil", "fosamil", "nafate", "estolate", "stinoprate", "betadex",
})

# Names that are nothing but a salt/counter-ion: "sodium chloride" and "sodium
# citrate" must never collapse to a shared "sodium" and be merged with each other.
_COUNTER_IONS: frozenset[str] = frozenset({
    "sodium", "potassium", "calcium", "magnesium", "zinc", "aluminium", "aluminum",
    "chloride", "bromide", "iodide", "fluoride", "citrate", "acetate", "phosphate",
    "sulfate", "sulphate", "carbonate", "bicarbonate", "gluconate", "lactate",
    "hydroxide", "oxide", "nitrate", "hydrate", "base",
})

# Pairs where the salt is not spelled "<base> <token>". Written base-first.
# Both names are lowercase and compared exactly.
EXPLICIT_SALT_PAIRS: tuple[tuple[str, str], ...] = (
    ("valproic acid", "valproate sodium"),
    ("valproic acid", "sodium valproate"),
    ("valproic acid", "divalproex sodium"),
    ("valproic acid", "magnesium valproate"),
    ("clavulanic acid", "clavulanate potassium"),
    ("clavulanic acid", "potassium clavulanate"),
    ("mycophenolic acid", "mycophenolate sodium"),
    ("folic acid", "folate sodium"),
    ("levothyroxine", "thyroxine sodium"),
    ("diclofenac", "diclofenac diethylamine"),
    ("fusidic acid", "sodium fusidate"),
    ("levocarnitine", "carnitine tartrate"),
    ("tranexamic acid", "tranexamate sodium"),
    ("zoledronic acid", "zoledronate sodium"),
    ("alendronic acid", "alendronate sodium"),
    ("risedronic acid", "risedronate sodium"),
    ("ibandronic acid", "ibandronate sodium"),
    ("pantoprazole", "pantoprazole sodium sesquihydrate"),
    ("esomeprazole", "esomeprazole magnesium trihydrate"),
)

_SALT_MAP: dict[str, str] = {}
for _base, _salt in EXPLICIT_SALT_PAIRS:
    _SALT_MAP[_salt] = _base

_WS = re.compile(r"\s+")


def _clean(name: str | None) -> str:
    return _WS.sub(" ", (name or "").strip().lower())


def base_moiety(name: str | None) -> str:
    """Return the base molecule name for an ingredient name.

    >>> base_moiety("Levothyroxine Sodium")
    'levothyroxine'
    >>> base_moiety("Valproate sodium")
    'valproic acid'
    >>> base_moiety("Amoxicillin")
    'amoxicillin'
    """
    n = _clean(name)
    if not n:
        return ""
    if n in _SALT_MAP:
        return _SALT_MAP[n]
    # Strip trailing salt tokens: "cefpodoxime proxetil" -> "cefpodoxime",
    # "tenofovir disoproxil fumarate" -> "tenofovir".
    words = n.split(" ")
    while len(words) > 1:
        # Two-word qualifiers first ("betadex clathrate"), then single words.
        if len(words) > 2 and " ".join(words[-2:]) in SALT_TOKENS:
            words = words[:-2]
            continue
        if words[-1] in SALT_TOKENS:
            words.pop()
            continue
        break
    stripped = " ".join(words)
    # Stripping must never leave a bare counter-ion or nothing: in that case the
    # name was a salt compound in its own right (sodium chloride), not a salt form.
    if not stripped or stripped in _COUNTER_IONS:
        return n
    return _SALT_MAP.get(stripped, stripped)


# The same molecule under its Indian/British name and its INN/US name.
NAME_SYNONYMS: dict[str, str] = {
    "ciclosporin": "cyclosporine", "cyclosporin": "cyclosporine",
    "glyceryl trinitrate": "nitroglycerin", "gtn": "nitroglycerin",
    "adrenaline": "epinephrine", "noradrenaline": "norepinephrine",
    "thyroxine": "levothyroxine", "l-thyroxine": "levothyroxine",
    "lignocaine": "lidocaine", "frusemide": "furosemide",
    "rifampin": "rifampicin", "acetaminophen": "paracetamol",
    "albuterol": "salbutamol", "acetylsalicylic acid": "aspirin",
    "ethinyl estradiol": "ethinylestradiol", "sodium phenytoin": "phenytoin",
}

# Same parent drug, but the safety thresholds genuinely differ, so a rule written
# for one form must never be applied to the other (TAF vs TDF in kidney disease).
_NOT_INTERCHANGEABLE: frozenset[str] = frozenset({"tenofovir alafenamide", "tenofovir alafenamide fumarate"})


def moiety_key(name: str | None) -> str:
    """Key shared by every name of one active molecule: salts, spellings, synonyms.

    Used to find safety rules stored under another salt of the same drug and to
    recognise a typed generic name. It is stricter than a fuzzy match: two names
    share a key only through the explicit tables in this module.
    """
    n = _clean(name).replace("sulphate", "sulfate")
    if n in _NOT_INTERCHANGEABLE:
        return n
    n = NAME_SYNONYMS.get(n, n)
    base = base_moiety(n)
    return NAME_SYNONYMS.get(base, base)


def _score(row: dict) -> tuple:
    """Rank rows of one moiety: prefer an ATC code, then clinical data, then the
    plainest (shortest) name — that is the row the rest of the DB is keyed on."""
    return (
        0 if row.get("atc_code") else 1,
        0 if row.get("clinical") else 1,
        0 if row.get("pk_mechanisms") else 1,
        len(_clean(row.get("generic_name"))),
    )


def merge_salt_duplicates(composition: list[dict]) -> list[dict]:
    """Collapse base/salt rows of one product into a single row per active moiety.

    Rows are merged only when they share a base moiety AND their strengths agree
    (same unit and value, or one of them has no numeric strength). Differing
    strengths mean the catalogue is describing something we do not understand,
    so both rows are kept and the clinician sees them.

    The surviving row gains `merged_salt_forms`: the names folded into it.
    """
    if len(composition) < 2:
        return composition

    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for row in composition:
        key = base_moiety(row.get("generic_name")) or f"__{id(row)}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)

    merged: list[dict] = []
    for key in order:
        rows = groups[key]
        if len(rows) == 1:
            merged.append(rows[0])
            continue

        strengths = {
            (r.get("strength_numeric"), (r.get("strength_unit") or "").lower())
            for r in rows
            if r.get("strength_numeric") is not None
        }
        if len(strengths) > 1:
            merged.extend(rows)  # genuinely different amounts: do not touch
            continue

        rows_sorted = sorted(rows, key=_score)
        keep, dropped = rows_sorted[0], rows_sorted[1:]
        names = [r.get("generic_name") for r in dropped if r.get("generic_name")]
        keep = dict(keep)
        keep["merged_salt_forms"] = sorted(
            {*(keep.get("merged_salt_forms") or []), *names},
            key=str.lower,
        )
        if keep.get("strength_numeric") is None:
            for r in rows_sorted[1:]:
                if r.get("strength_numeric") is not None:
                    for f in ("strength_numeric", "strength_value", "strength_unit", "strength_display"):
                        keep[f] = r.get(f)
                    break
        merged.append(keep)

    return merged
