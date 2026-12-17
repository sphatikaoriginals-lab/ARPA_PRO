"""
Apollo brand -> ingredients -> WHO ATC code, for ARPA_Pro.

Flow (the doctor's note of 15 Dec 2026):
  1. The doctor writes a brand name ("Telma 40").
  2. apollo_medicines.csv gives that brand's active ingredients ("TELMISARTAN-40MG").
  3. Final_arpa_database.xlsx (sheet "Details") gives each ingredient's WHO ATC code.

Safety rules, same as the rest of ARPA:
  * Nothing is auto-accepted. search_brand() always returns choices with
    needs_confirmation=True; the doctor picks the medicine.
  * A look-alike name is never silently swapped in. Every choice says how it
    matched (exact, all words, spelling corrected, strength not found).
  * When more than one ATC code fits (aspirin 75 mg vs 325 mg, an eye drop vs a
    tablet, a substance with two uses), the code is NOT guessed: the component is
    returned with status "choose" and its options, and the doctor picks one.
  * An ingredient with no ATC code, or a brand with no ingredients listed, is
    reported by name. Nothing is dropped quietly.

Command line:
    .venv/bin/python apollo_atc.py "Telma 40"
"""
from __future__ import annotations

import csv
import difflib
import hashlib
import logging
import re
import sys
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import config
from salt_forms import SALT_TOKENS, moiety_key

logger = logging.getLogger("arpa.apollo_atc")

# ---------------------------------------------------------------------------
# Name normalisation
# ---------------------------------------------------------------------------

# Indian / British spellings in the Apollo list -> the name used in the WHO sheet.
# Both sides then go through salt_forms.moiety_key, so salts and the synonyms
# there are handled once, in one place.
INGREDIENT_SYNONYMS: dict[str, str] = {
    "amoxycillin": "amoxicillin",
    "cephalexin": "cefalexin",
    "cephadroxil": "cefadroxil",
    "cephazolin": "cefazolin",
    "chlorpheniramine": "chlorphenamine",
    "chlorpheniramine maleate": "chlorphenamine",
    "dicyclomine": "dicycloverine",
    "beclomethasone": "beclometasone",
    "methylcobalamin": "mecobalamin",
    "vitamin c": "ascorbic acid",
    "vitamin d3": "colecalciferol",
    "cholecalciferol": "colecalciferol",
    "vitamin b12": "cyanocobalamin",
    "oxethazaine": "oxetacaine",
    "oestradiol": "estradiol",
    "cholestyramine": "colestyramine",
    "clomiphene": "clomifene",
    "dothiepin": "dosulepin",
    "flupenthixol": "flupentixol",
    "divalproex": "valproic acid",
    "sodium valproate": "valproic acid",
    "valproate": "valproic acid",
    "esomeprazole magnesium": "esomeprazole",
    "levosalbutamol": "levosalbutamol",
    "salmeterol xinafoate": "salmeterol",
    "glibenclamide": "glibenclamide",
    "pioglitazone hydrochloride": "pioglitazone",
    "ursodeoxycholic acid": "ursodeoxycholic acid",
    "ursodiol": "ursodeoxycholic acid",
    "framycetin sulphate": "framycetin",
    "liquid paraffin": "paraffin",
    "metformin hcl": "metformin",
    "trypsin chymotrypsin": "chymotrypsin",
    "hydroxypropyl methylcellulose": "hypromellose",
    "carboxymethylcellulose": "carmellose",
    "carboxymethylcellulose sodium": "carmellose",
    "elemental iron": "iron",
    "elemental zinc": "zinc",
    "isabgol": "ispaghula",
    "ispaghula husk": "ispaghula",
    "tazobactum": "tazobactam",
    "guaiphenesin": "guaifenesin",
    "vitamin b6": "pyridoxine",
    "vitamin b1": "thiamine",
    "vitamin e": "tocopherol",
    "milk of magnesia": "magnesium hydroxide",
    "pyridoxal 5 phosphate": "pyridoxal phosphate",
    "n acetylcysteine": "acetylcysteine",
    "chlorthalidone": "chlortalidone",
    "simethicone": "silicones",
    "simeticone": "silicones",
    "n acetyl cysteine": "acetylcysteine",
}

_PAREN = re.compile(r"\(([^)]*)\)")
_NON_ALNUM = re.compile(r"[^a-z0-9.%]+")
_WS = re.compile(r"\s+")


def plain_name(name: str | None) -> str:
    """Lowercase, one space, British 'sulph' -> 'sulf', Indian spelling -> WHO name.
    Salts are NOT stripped here, so 'l arginine' stays 'l arginine'."""
    n = _WS.sub(" ", (name or "").replace("-", " ").strip().lower())
    n = n.replace("sulph", "sulf").strip(" .,")
    n = INGREDIENT_SYNONYMS.get(n, n)
    if n.startswith("elemental "):
        n = n[len("elemental "):]
    return INGREDIENT_SYNONYMS.get(n, n)


def ingredient_key(name: str | None) -> str:
    """Key shared by every salt of one molecule ('mometasone furoate' -> 'mometasone')."""
    k = moiety_key(plain_name(name))
    return INGREDIENT_SYNONYMS.get(k, k)


def _name_variants(name: str) -> list[str]:
    """The name, then the part in brackets, then the name without the brackets
    ("VITAMIN D3 (CHOLECALCIFEROL)")."""
    out = [name]
    inner = _PAREN.findall(name)
    if inner:
        out += inner + [_PAREN.sub(" ", name)]
    return out


_NUM = re.compile(r"\d+(?:\.\d+)?")


def fmt_num(v: float) -> str:
    """1000000.0 -> '1000000', 0.005 -> '0.005', 2.5 -> '2.5'. Never exponent form."""
    if float(v).is_integer():
        return str(int(v))
    return format(v, "f").rstrip("0").rstrip(".")


def parse_ingredients(raw: str | None) -> list[tuple[str, float | None]]:
    """'LEVOCETIRIZINE+ MONTELUKAST-2.5+ 4MG+ MG' -> [('LEVOCETIRIZINE', 2.5), ('MONTELUKAST', 4.0)].
    Same reading as apollo_strengths, so per-volume strengths ('5MG/5ML') count too."""
    return [(a["name"], a["amount"]) for a in apollo_strengths(raw)]


def _split_names_strengths(raw: str) -> tuple[str, str]:
    names_part, strength_part = raw, ""
    for i in range(len(raw) - 1, -1, -1):
        if raw[i] != "-":
            continue
        rest = raw[i + 1:].lstrip()
        if not rest or rest[0].isdigit() or rest[0] == ".":
            return raw[:i], raw[i + 1:]
    return names_part, strength_part


_SEG = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(.*?)\s*$")


def _tidy_unit(u: str) -> str:
    """'MG/5ML' -> 'mg/5 ml', '%W/W' -> '% w/w', 'GM' -> 'g'."""
    u = _WS.sub(" ", (u or "").strip().lower())
    u = re.sub(r"\bgm\b", "g", u)
    u = re.sub(r"(\d)(ml)\b", r"\1 \2", u)
    u = re.sub(r"%\s*", "% ", u).strip()
    return u


def apollo_strengths(raw: str | None) -> list[dict]:
    """Every Apollo ingredient with its amount and unit, as Apollo writes them.

    'AMOXYCILLIN+ CLAVULANIC ACID-500+ 125MG+ MG' ->
        [{'name': 'AMOXYCILLIN', 'amount': 500.0, 'unit': 'mg'},
         {'name': 'CLAVULANIC ACID', 'amount': 125.0, 'unit': 'mg'}]

    The numbers come first ('500+ 125MG'), then one unit per remaining
    ingredient ('+ MG'). When the counts do not line up, amount/unit are None:
    a value is never assigned to the wrong ingredient.
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    names_part, strength_part = _split_names_strengths(raw)
    names = [n.strip() for n in names_part.split("+") if n.strip()]
    nums: list[float] = []
    units: list[str] = []
    for seg in (x for x in strength_part.split("+") if x.strip()):
        m = _SEG.match(seg)
        if m:
            nums.append(float(m.group(1)))
            if m.group(2):
                units.append(_tidy_unit(m.group(2)))
        else:
            units.append(_tidy_unit(seg))
    if len(units) == 1 and len(nums) > 1:
        units = units * len(nums)       # '10+ 20 MG': one unit for all
    aligned = len(nums) == len(names)
    out = []
    for i, n in enumerate(names):
        amt = nums[i] if aligned else None
        unit = units[i] if aligned and len(units) == len(names) else None
        out.append({"name": n, "amount": amt, "unit": unit})
    return out


_UNIT_RX = (r"(?:mg|mcg|µg|microgram|g|gm|gram|iu|i\.u\.|units?|lakh\s*iu|meq|mmol|ml|"
            r"%\s*w\s*/\s*[wv]|%\s*v\s*/\s*v|%)")


_UNIT_CLASS = {
    "mg": "mg", "mcg": "mcg", "µg": "mcg", "microgram": "mcg", "g": "g", "gm": "g", "gram": "g",
    "iu": "iu", "i.u.": "iu", "i.u": "iu", "unit": "iu", "units": "iu", "meq": "meq", "mmol": "mmol",
    "ml": "ml",
}


def unit_class(unit_text: str | None) -> str | None:
    """The amount's own unit, without the per-volume part:
    'mg/5 ml' -> 'mg', '% w/v' -> '%', 'I.U' -> 'iu', '/5 ml' -> '' (mass unit left out).
    None when unknown."""
    if unit_text is None:
        return None
    u = _WS.sub(" ", unit_text.strip().lower())
    if u.startswith("/"):
        return ""
    if u.startswith("%"):
        return "%"
    head = re.split(r"\s*(?:/|per\b)", u)[0].strip()
    head = re.sub(r"^lakh\s*", "", head)
    return _UNIT_CLASS.get(head)


def xlsx_amount_text(formulation: str, value: float, want_unit: str | None = None) -> str | None:
    """The amount as the xlsx formulation name writes it, e.g. for 0.5 in
    'Moxifloxacin Eye Drops IP 0.5% w/v' -> '0.5% w/v'; for 125 in
    'Amoxicillin + Clavulanic acid Dry Syrup 125 mg + 31.25 /5 ml' -> '125 mg'.
    Handles '(20/25 Mg)' and '100, 200, 400 mg' by reading ahead to the unit.
    None when the value is not written there."""
    num = fmt_num(value)
    pat = re.compile(
        r"(?<![\d.])" + re.escape(num) + r"(?:\.0+)?(?![\d.])"
        r"(?P<gap>(?:\s*[/,]\s*\d+(?:\.\d+)?)*)\s*(?P<unit>" + _UNIT_RX + r"(?![a-z]))?"
        r"(?P<per>\s*(?:/|per)\s*\d*(?:\.\d+)?\s*ml)?", re.I)
    for m in pat.finditer(formulation):
        unit = m.group("unit")
        if not unit:
            continue
        gap = (m.group("gap") or "").strip()
        if gap.startswith("/") and _tidy_unit(unit) == "ml":
            # '31.25 /5 ml': a per-volume amount whose mass unit the sheet left out.
            # Written as the sheet has it, never turned into '31.25 ml'.
            text = f"{num}/{gap.lstrip('/').strip()} ml"
        else:
            text = f"{num} {_tidy_unit(unit)}".replace(" %", "%")
            per = (m.group("per") or "").strip()
            if per:
                vol = re.sub(r"(?i)^(/|per)\s*", "", per)
                text += "/" + _tidy_unit(vol)
        if want_unit is not None and not units_agree(want_unit, text[len(num):]):
            continue  # same number, other unit ('5 mg' tablet for a '5% w/v' solution)
        return text
    return None


def units_agree(apollo_unit: str | None, xlsx_unit_text: str) -> bool:
    """True when the xlsx amount is in the same unit as Apollo's.
    The sheet sometimes leaves the mass unit out of a per-volume amount
    ('31.25 /5 ml'); that is accepted only for a per-volume Apollo unit."""
    a, x = unit_class(apollo_unit), unit_class(xlsx_unit_text)
    if a is None:
        return False
    if x == "":
        return "/" in (apollo_unit or "")
    return a == x


def _name_pos(text: str, names: list[str]) -> int | None:
    """Where an ingredient is named in a formulation title (first match of any of
    its names, by its first word of 4+ letters, 'sulph' read as 'sulf')."""
    def norm(x: str) -> str:
        # Spelling variants of one name: amoxycillin/amoxicillin, sulphate/sulfate.
        # Same length as the input, so a position found here is a position in the title.
        return x.lower().replace("ph", "ff").replace("y", "i").replace("ae", "ee")

    t = norm(text)
    best = None
    for n in names:
        words = [w for w in re.split(r"[^a-z]+", norm(n or "")) if len(w) >= 4
                 and w not in {"acid", "sodium", "potassium", "calcium", "hidrochloride"}]
        for w in words[:2]:
            i = t.find(w[:6])     # stem: 'clavul' finds 'clavulanate' and 'clavulanic'
            if i >= 0:
                if best is None or i < best:
                    best = i
                break
    return best


_FORM_WORDS = {
    "tablet", "tablets", "tab", "capsule", "capsules", "cap", "injection", "infusion", "syrup",
    "suspension", "oral", "drops", "drop", "eye", "ear", "nasal", "spray", "cream", "ointment",
    "gel", "lotion", "solution", "powder", "dry", "dispersible", "chewable", "film", "coated",
    "film-coated", "gastro-resistant", "enteric", "sustained", "extended", "prolonged", "modified",
    "controlled", "release", "release)", "sr", "er", "xl", "mr", "dr", "cr", "ip", "bp", "usp", "i.p.",
    "for", "and", "with", "per", "of", "in", "inhaler", "rotacap", "respules", "sachet", "granules",
    "softgel", "elixir", "lozenges", "mouth", "wash", "vial", "plastic", "container", "iv", "fluid",
}


def xlsx_name_text(formulation: str, name_at: int, value_at: int, stem_names: list[str]) -> str | None:
    """The ingredient name as the xlsx title writes it, salt included:
    'Metoprolol Succinate 50mg (Extended Release) and ...' -> 'Metoprolol Succinate',
    'Amoxycillin 500mg and Potassium Clavulanate 125mg' -> 'Potassium Clavulanate'.
    None when it cannot be read cleanly (then the Apollo name is used)."""
    if value_at <= name_at:
        return None
    start = name_at
    while start > 0 and formulation[start - 1] not in "+,()":
        if formulation[max(0, start - 5):start].lower() == " and ":
            break
        start -= 1
    seg = formulation[start:value_at]
    seg = re.sub(r"\([^)]*\)", " ", seg)
    words = [w for w in re.split(r"\s+", seg.strip(" ,+-")) if w]
    while words and words[-1].lower().strip(",.") in _FORM_WORDS:
        words.pop()
    while words and words[0].lower().strip(",.") in {"and", "with", "+"}:
        words.pop(0)
    text = " ".join(words).strip(" ,+-")
    if not text or len(words) > 5 or any(ch.isdigit() for ch in text):
        return None
    t = text.lower().replace("ph", "ff").replace("y", "i")
    stems = [w[:6] for n in stem_names for w in re.split(r"[^a-z]+", (n or "").lower()
             .replace("ph", "ff").replace("y", "i")) if len(w) >= 4]
    if not any(st in t for st in stems):
        return None
    return text


_AMOUNT = re.compile(r"(?<![\w./])(?<!per )(\d+(?:\.\d+)?)\s*" + _UNIT_RX + r"(?![a-z])", re.I)
_RELEASE_RX = re.compile(r"\b(?:er|sr|xl|xr|cr|mr|pr|cd|la)\b|extended|sustained|prolonged|"
                         r"modified|controlled|retard", re.I)


def is_modified_release(text: str) -> bool:
    """'Metozox 50 ER Tablet' -> True; 'Precovin 75 mg' -> False ('Pr' starts a brand
    name, it is not a release marker: the markers must be whole words)."""
    return bool(_RELEASE_RX.search(text or ""))


def amount_count(title: str) -> int:
    """How many ingredient amounts a formulation title states. A per-volume
    figure ('/5 ml', 'per 5ml') is not an ingredient amount."""
    return len(_AMOUNT.findall(title))


def _value_pos(text: str, value: float, start: int = 0) -> int | None:
    m = re.compile(r"(?<![\d.])" + re.escape(fmt_num(value)) + r"(?:\.0+)?(?![\d.])").search(text, start)
    return m.start() if m else None


def amounts_belong(formulation: str, names: list[list[str]], values: list[float]) -> bool:
    """True when every value is written for ITS ingredient in the formulation title.

    Accepted layouts:
      'A 150mg and B 50mg Tablets'          each value after its own name, before the next name
      'A + B Tablet 300 mg + 600 mg'        names first, values after them in the same order
    Anything else (an ingredient not found, values in another order) is False, so
    the values are then taken from Apollo instead of being pinned on the wrong salt.
    """
    if len(values) <= 1 or len(set(values)) == 1:
        return True
    pos = [_name_pos(formulation, n) for n in names]
    if None in pos:
        return False
    order = sorted(range(len(pos)), key=lambda i: pos[i])
    # Layout 1: each value between its name and the next name.
    ok = True
    for k, i in enumerate(order):
        end = pos[order[k + 1]] if k + 1 < len(order) else len(formulation)
        v = _value_pos(formulation, values[i], pos[i])
        if v is None or v >= end:
            ok = False
            break
    if ok:
        return True
    # Layout 2: all names, then the values in the same order.
    cursor = max(pos)
    for i in order:
        v = _value_pos(formulation, values[i], cursor)
        if v is None:
            return False
        cursor = v + 1
    return True


_BOUNDARY = re.compile(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)")


def name_tokens(text: str | None) -> list[str]:
    """'Telma 40mg Tab 10'S' -> ['telma', '40', 'mg', 'tab', '10']."""
    t = (text or "").lower().replace("'s", " ")
    t = _NON_ALNUM.sub(" ", t)
    t = _BOUNDARY.sub(" ", t)
    return [w.strip(".") for w in t.split() if w.strip(".")]


# ---------------------------------------------------------------------------
# Routes: which ATC code fits depends on how the medicine is given
# ---------------------------------------------------------------------------

_ROUTE_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("eye", ("eye", "ophthalmic", "opthalmic")),
    ("ear", ("ear", "otic")),
    ("nasal", ("nasal", "nose")),
    ("inhalation", ("inhal", "rotacap", "respule", "nebul", "transcap", "redicap", "autohaler")),
    ("injection", ("injection", "infusion", "inj ", "vial", "prefilled", "ampoule")),
    ("rectal", ("suppositor", "enema", "rectal")),
    ("vaginal", ("vaginal", "pessar")),
    ("transdermal", ("transdermal", "patch")),
    ("mouth", ("mouth", "gargle", "lozenge", "gum paint", "oral gel", "toothpaste")),
    ("topical", ("cream", "ointment", "gel", "lotion", "soap", "shampoo", "dusting",
                 "face wash", "topical", "serum", "scalp", "body wash", "liniment")),
    ("oral", ("tablet", "tab ", "capsule", "cap ", "syrup", "suspension", "softgel",
              "sachet", "granule", "oral", "elixir", "dry syrup", "chewable",
              "liquid", "strip", "kid", "expectorant", "linctus")),
)
# Not routes on their own: "powder" (dusting or oral), "drops" (eye, ear, nasal or
# oral), "solution", "spray". These leave the route unknown, so every code stays
# a choice rather than one being guessed.

# ATC prefixes that are tied to one route. A code here is never offered for a
# product given by another route (no eye code S01 for a tablet, no skin code
# D01AC for a fluconazole tablet). Codes not listed are not route-specific.
_CODE_ROUTES: tuple[tuple[str, frozenset[str]], ...] = (
    ("S01", frozenset({"eye"})), ("S02", frozenset({"ear"})), ("S03", frozenset({"eye", "ear"})),
    ("R01A", frozenset({"nasal"})), ("R01B", frozenset({"oral"})),
    ("A01A", frozenset({"mouth"})), ("G01A", frozenset({"vaginal"})),
    ("D01A", frozenset({"topical"})), ("D02", frozenset({"topical"})), ("D03", frozenset({"topical"})),
    ("D04", frozenset({"topical"})), ("D05A", frozenset({"topical"})), ("D06", frozenset({"topical"})),
    ("D07", frozenset({"topical"})), ("D08", frozenset({"topical", "mouth"})), ("D09", frozenset({"topical"})),
    ("D10A", frozenset({"topical"})), ("D11AC", frozenset({"topical"})),
    ("R03A", frozenset({"inhalation"})), ("R03B", frozenset({"inhalation"})),
    ("R02A", frozenset({"mouth"})), ("C05A", frozenset({"rectal", "topical"})),
    ("M02A", frozenset({"topical"})), ("A06AG", frozenset({"rectal"})),
    ("A07E", frozenset({"oral", "rectal"})), ("B05C", frozenset({"irrigation"})),
)

# WHO DDD administration route -> ARPA route.
_DDD_ROUTES: dict[str, frozenset[str]] = {
    "o": frozenset({"oral"}), "sl": frozenset({"oral"}), "oral aerosol": frozenset({"oral", "mouth"}),
    "p": frozenset({"injection"}), "implant": frozenset({"injection"}), "s.c. implant": frozenset({"injection"}),
    "r": frozenset({"rectal"}), "n": frozenset({"nasal"}), "v": frozenset({"vaginal"}),
    "td": frozenset({"transdermal"}), "ointment": frozenset({"topical", "eye"}),
    "inhal": frozenset({"inhalation"}), "inhal.solution": frozenset({"inhalation"}),
    "inhal.powder": frozenset({"inhalation"}), "inhal.aerosol": frozenset({"inhalation"}),
}


def code_fits_route(code: str, route: str | None) -> bool:
    if route is None:
        return True
    for prefix, routes in _CODE_ROUTES:
        if code.startswith(prefix):
            return route in routes
    return True

_WHO_FORM_ROUTE = {
    "injection": "injection", "topical": "topical", "eye drops": "eye",
    "eye ointment": "eye", "ear drops": "ear", "inhalation": "inhalation",
    "nasal": "nasal", "mouth/throat": "mouth", "rectal": "rectal",
    "vaginal": "vaginal", "transdermal": "transdermal",
}


def apollo_route(dosage_form: str, drug_name: str) -> str | None:
    """Route from the Apollo dosage form and the brand name. None = unknown.
    A specific route in the name wins over a generic form: 'Oradin Mouth Wash'
    with form 'LIQUID' is a mouth product, not an oral one."""
    def find(text: str) -> str | None:
        t = f" {(text or '').lower()} "
        for route, words in _ROUTE_WORDS:
            if any(w in t for w in words):
                return route
        return None

    from_form, from_name = find(dosage_form), find(drug_name)
    if from_name and from_name != "oral" and from_form in (None, "oral"):
        return from_name
    return from_form or from_name


def who_routes(form_group: str | None) -> set[str]:
    """'injection / tablet' -> {'injection', 'oral'}. 'other' or blank -> empty (fits any route)."""
    out: set[str] = set()
    for part in (form_group or "").lower().split(" / "):
        p = part.strip()
        if p == "eye/ear drops":
            out |= {"eye", "ear"}
        elif p in _WHO_FORM_ROUTE:
            out.add(_WHO_FORM_ROUTE[p])
        elif p.startswith(("tablet", "capsule", "oral")):
            out.add("oral")
    return out


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass
class WhoRow:
    formulation: str
    atc: str                 # "" when the sheet left it blank
    match_type: str
    ingredients: list[str]   # WHO names as written in the sheet
    form_group: str
    note: str
    routes: set[str]
    strengths: list[tuple[float, float]]  # (low, high); a single strength has low == high
    also: list[str]          # alternative codes the note says also fit


@dataclass
class ApolloProduct:
    product_id: str
    drug_name: str
    active_ingredient: str
    dosage_form: str
    tokens: list[str] = field(default_factory=list)


_ATC_CODE = re.compile(r"\b[A-Z]\d{2}[A-Z]{2}\d{2}\b")
_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:mg|mcg|g|ml|%|iu)?\s*(?:to|-)\s*(\d+(?:\.\d+)?)", re.I)


def _strengths(formulation: str) -> list[tuple[float, float]]:
    out = [(float(a), float(b)) for a, b in _RANGE.findall(formulation)]
    out += [(float(x), float(x)) for x in _NUM.findall(formulation)]
    return out


def _also_codes(note: str) -> list[str]:
    """'more than one code fits, first taken; also G04BX01' -> ['G04BX01'].
    Only notes that say the choice was uncertain count; 'analgesic dose code'
    and the like are deliberate and are not reopened."""
    n = note or ""
    if "also" not in n or not ("more than one code fits" in n or "usual use assumed" in n
                               or "use assumed" in n):
        return []
    out: list[str] = []
    for seg in n.split("also")[1:]:
        out += _ATC_CODE.findall(seg.split(";")[0])
    return out


class Catalogue:
    """Both files, loaded once and indexed. Thread-safe to read after load()."""

    def __init__(self, apollo_csv: str, atc_xlsx: str, db_url: str | None = None):
        self.apollo_csv = apollo_csv
        self.atc_xlsx = atc_xlsx
        self.db_url = db_url
        # Full WHO ATC list (Postgres who_atc_codes + who_atc_ddd): the fallback
        # for ingredients the ARPA sheet does not have.
        self.atc_index: dict[str, list[dict]] = defaultdict(list)   # key -> [{atc, name, routes}]
        self.atc_plain: dict[str, str] = {}
        self.fallback_error: str | None = None
        self.products: dict[str, ApolloProduct] = {}
        self.token_index: dict[str, set[str]] = defaultdict(set)
        self.tokens_by_initial: dict[str, list[str]] = defaultdict(list)
        self.who_rows: list[WhoRow] = []
        self.who_by_set: dict[frozenset[str], list[WhoRow]] = defaultdict(list)
        self.who_vocab: set[str] = set()
        self.who_plain: dict[str, str] = {}   # plain WHO name -> its key
        self._resolved: dict[str, dict] = {}
        self._lock = threading.Lock()

    # -- loading ------------------------------------------------------------
    def load(self) -> "Catalogue":
        self._load_who()
        self._load_apollo()
        self._load_who_atc_index()
        logger.info("apollo_atc loaded: %d Apollo products, %d sheet rows, %d WHO fallback substances",
                    len(self.products), len(self.who_rows), len(self.atc_index))
        return self

    def _load_who(self) -> None:
        import openpyxl  # only needed here

        path = Path(self.atc_xlsx)
        if not path.exists():
            raise FileNotFoundError(f"ATC sheet not found: {path} (set ARPA_ATC_XLSX)")
        wb = openpyxl.load_workbook(path, read_only=True)
        if "Details" not in wb.sheetnames:
            raise ValueError(f"{path} has no 'Details' sheet")
        ws = wb["Details"]
        header = [str(h or "").strip() for h in next(ws.iter_rows(max_row=1, values_only=True))]
        need = ["Formulation name", "ATC code", "Match type",
                "Ingredients recognised (WHO names)", "Dosage form group", "Note on the code"]
        missing = [h for h in need if h not in header]
        if missing:
            raise ValueError(f"{path} 'Details' is missing columns: {missing}")
        col = {h: header.index(h) for h in need}
        for r in ws.iter_rows(min_row=2, values_only=True):
            name = str(r[col["Formulation name"]] or "").strip()
            ings = [i.strip() for i in str(r[col["Ingredients recognised (WHO names)"]] or "").split(",") if i.strip()]
            if not name or not ings:
                continue
            note = str(r[col["Note on the code"]] or "").strip()
            fg = str(r[col["Dosage form group"]] or "").strip()
            row = WhoRow(
                formulation=name,
                atc=str(r[col["ATC code"]] or "").strip().upper(),
                match_type=str(r[col["Match type"]] or "").strip(),
                ingredients=ings, form_group=fg, note=note,
                routes=who_routes(fg), strengths=_strengths(name), also=_also_codes(note),
            )
            keys = frozenset(ingredient_key(i) for i in ings)
            self.who_rows.append(row)
            self.who_by_set[keys].append(row)
            self.who_vocab |= keys
            for i in ings:
                self.who_plain[plain_name(i)] = ingredient_key(i)
        wb.close()

    def _load_who_atc_index(self) -> None:
        """Single-substance level-5 WHO ATC codes, with the routes WHO gives them a
        DDD for. A failure here is recorded and shown in every answer that needed
        the fallback; it is never skipped quietly."""
        if not self.db_url:
            self.fallback_error = "no database configured for the WHO ATC fallback"
            logger.error("apollo_atc: %s", self.fallback_error)
            return
        try:
            import psycopg

            with psycopg.connect(self.db_url, connect_timeout=5) as conn, conn.cursor() as cur:
                cur.execute("""
                    SELECT c.atc_code, c.atc_name::text,
                           array_remove(array_agg(DISTINCT lower(d.adm_route)), NULL)
                    FROM who_atc_codes c
                    LEFT JOIN who_atc_ddd d USING (atc_code)
                    WHERE c.atc_level = 5
                    GROUP BY c.atc_code, c.atc_name
                """)
                rows = cur.fetchall()
        except Exception as exc:
            self.fallback_error = f"WHO ATC list could not be read: {type(exc).__name__}: {exc}"
            logger.error("apollo_atc: %s", self.fallback_error, exc_info=True)
            return
        if not rows:
            self.fallback_error = "WHO ATC list (who_atc_codes) is empty"
            logger.error("apollo_atc: %s", self.fallback_error)
            return
        for code, name, ddd_routes in rows:
            n = (name or "").strip()
            low = n.lower()
            # Combinations, isotopes and diagnostic agents are not one substance.
            if (not n or code.startswith(("V09", "V10", "V04")) or "," in n
                    or " and " in low or " with " in low or "combination" in low):
                continue
            base = _PAREN.sub(" ", n)
            routes: set[str] = set()
            for r in ddd_routes or []:
                routes |= _DDD_ROUTES.get(r.strip(), frozenset())
            entry = {"atc": code, "name": n, "routes": routes or None}
            key = ingredient_key(base)
            if key and all(e["atc"] != code for e in self.atc_index[key]):
                self.atc_index[key].append(entry)
            self.atc_plain.setdefault(plain_name(base), key)

    def match_who_atc(self, name: str) -> str | None:
        for v in _name_variants(name):
            p = plain_name(v)
            if p in self.atc_plain:
                return self.atc_plain[p]
            k = ingredient_key(v)
            if k in self.atc_index:
                return k
        return None

    def _who_fallback(self, apollo_name: str, route: str | None, sheet_comp: dict | None) -> dict:
        """Code for one ingredient from the full WHO ATC list. Used only when the
        ARPA sheet has no code that fits. Marked source='who_atc' everywhere."""
        label = (sheet_comp or {}).get("ingredient") or plain_name(apollo_name)
        why_sheet = (sheet_comp or {}).get("message") or f'"{apollo_name}" is not in the ARPA ATC sheet.'
        base = {"ingredient": label, "apollo_names": [apollo_name], "source": "who_atc",
                "atc": None, "options": []}
        if self.fallback_error:
            return {**base, "source": "none", "status": "NOT_IN_ATC_SHEET" if sheet_comp is None else "NO_ATC",
                    "message": f"{why_sheet} WHO fallback unavailable: {self.fallback_error}."}
        key = self.match_who_atc(apollo_name)
        if key is None:
            return {**base, "source": "none", "status": "NOT_IN_ATC_SHEET" if sheet_comp is None else "NO_ATC",
                    "message": f"{why_sheet} Not in the WHO ATC list either. No code given."}
        entries = self.atc_index[key]

        def fits(e: dict) -> bool:
            if route is None:
                return True
            if e["routes"] is not None:          # WHO gives this code a DDD route
                return route in e["routes"]
            return code_fits_route(e["atc"], route)

        fit = [e for e in entries if fits(e)]
        if not fit:
            other = ", ".join(e["atc"] for e in entries)
            return {**base, "status": "NO_ATC", "other_route_codes": [e["atc"] for e in entries],
                    "message": f"WHO ATC codes for {key} ({other}) are for other routes, not {route}. No code given."}
        options = [{"atc": e["atc"], "example": f'WHO ATC: {e["name"]}',
                    "form_group": ", ".join(sorted(e["routes"])) if e["routes"] else "route not stated by WHO",
                    "why": "From the full WHO ATC list (ingredient missing from the ARPA sheet)"} for e in fit]
        base["ingredient"] = key
        if len(fit) == 1:
            return {**base, "status": "MATCHED", "atc": fit[0]["atc"], "options": options,
                    "basis": "who route" if route else "who ingredient",
                    "message": f"{key} -> {fit[0]['atc']} from the WHO ATC list (not in the ARPA sheet)."}
        return {**base, "status": "CHOOSE", "options": options, "basis": "who ingredient",
                "message": f"{key}: not in the ARPA sheet; the WHO ATC list has more than one code. Select one."}

    def _load_apollo(self) -> None:
        path = Path(self.apollo_csv)
        if not path.exists():
            raise FileNotFoundError(f"Apollo list not found: {path} (set ARPA_APOLLO_CSV)")
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            header = None
            for row in reader:
                # The file starts with a title line ("apollo_medicine_details");
                # the real header is the first line that names drug_name.
                if header is None:
                    if row and row[0].strip().lower() == "drug_name":
                        header = [h.strip().lower() for h in row]
                    continue
                if not row or not row[0].strip():
                    continue
                rec = dict(zip(header, row))
                name = _WS.sub(" ", rec.get("drug_name", "")).strip()
                ing = _WS.sub(" ", rec.get("active_ingredient", "")).strip()
                form = _WS.sub(" ", rec.get("dosage_form", "")).strip()
                key = f"{name.lower()}|{ing.lower()}|{form.lower()}"
                pid = "ap_" + hashlib.sha1(key.encode()).hexdigest()[:12]
                if pid in self.products:
                    continue  # exact duplicate row
                toks = name_tokens(name)
                self.products[pid] = ApolloProduct(pid, name, ing, form, toks)
                for t in set(toks):
                    self.token_index[t].add(pid)
            if header is None:
                raise ValueError(f"{path}: no 'drug_name' header line found")
        for t in self.token_index:
            self.tokens_by_initial[t[0]].append(t)

    # -- brand search -------------------------------------------------------
    def _with_all_tokens(self, toks: list[str]) -> set[str]:
        sets = [self.token_index.get(t) for t in toks]
        if not toks or any(not s for s in sets):
            return set()
        sets.sort(key=len)
        out = set(sets[0])
        for s in sets[1:]:
            out &= s
            if not out:
                break
        return out

    def _correct_token(self, tok: str) -> list[str]:
        if tok in self.token_index or tok.replace(".", "").isdigit() or len(tok) < 3:
            return [tok]
        pool = [t for t in self.tokens_by_initial.get(tok[0], []) if abs(len(t) - len(tok)) <= 2]
        return difflib.get_close_matches(tok, pool, n=3, cutoff=0.75)

    def search_brand(self, query: str, limit: int = 8) -> dict:
        """Brand name -> choices for the doctor. Never picks one on its own."""
        q = _WS.sub(" ", (query or "").strip())
        toks = name_tokens(q)
        if not toks:
            return {"query": q, "status": "empty_query", "choices": [], "needs_confirmation": True,
                    "message": "Type or write a medicine name."}
        qnorm = " ".join(toks)
        hits: dict[str, str] = {}

        for pid in self._with_all_tokens(toks):
            pn = " ".join(self.products[pid].tokens)
            hits[pid] = "exact" if pn == qnorm else "all_words"

        if not hits:  # spelling: try close spellings of the words that are not in the list
            options = [self._correct_token(t) for t in toks]
            if all(options):
                combos = [[]]
                for opt in options:
                    combos = [c + [o] for c in combos for o in opt][:9]
                for combo in combos:
                    for pid in self._with_all_tokens(combo):
                        hits.setdefault(pid, "spelling_corrected")

        if not hits:  # strength not in the list: show the brand family, clearly marked
            words = [t for t in toks if not t.replace(".", "").isdigit()]
            if words and len(words) < len(toks):
                for pid in self._with_all_tokens(words):
                    hits[pid] = "strength_not_found"
                if not hits:
                    options = [self._correct_token(t) for t in words]
                    if all(options):
                        for pid in self._with_all_tokens([o[0] for o in options]):
                            hits[pid] = "strength_not_found"

        rank = {"exact": 0, "all_words": 1, "spelling_corrected": 2, "strength_not_found": 3}

        def sort_key(pid: str):
            p = self.products[pid]
            pn = " ".join(p.tokens)
            return (rank[hits[pid]], 0 if pn.startswith(qnorm) else 1,
                    0 if p.active_ingredient else 1, len(p.tokens), pn)

        ordered = sorted(hits, key=sort_key)
        choices = []
        for pid in ordered[:limit]:
            c = self.describe(pid)
            c["match"] = hits[pid]
            choices.append(c)

        if not choices:
            status, msg = "not_found", f'"{q}" is not in the Apollo list. Check the spelling or type the generic name.'
        elif len(choices) == 1:
            status, msg = "one_match", "One medicine found. Confirm it is the one you prescribed."
        else:
            status, msg = "choose", "More than one medicine fits. Select the one you prescribed."
        if choices and all(c["match"] == "strength_not_found" for c in choices):
            msg = f'No "{q}" in the Apollo list. These share the brand name but NOT the strength.'
        elif choices and all(c["match"] == "spelling_corrected" for c in choices):
            msg = f'No exact "{q}". These are close spellings: check the name carefully.'
        return {"query": q, "status": status, "message": msg, "total_hits": len(hits),
                "choices": choices, "needs_confirmation": True}

    # -- ingredient -> ATC --------------------------------------------------
    def match_ingredient(self, name: str) -> str | None:
        """Apollo ingredient name -> the WHO sheet's key for it, or None.
        The exact name is tried before the salt-stripped one, so 'L ARGININE'
        can never shrink to a bare 'l' and match something else."""
        for v in _name_variants(name):
            p = plain_name(v)
            if p in self.who_plain:
                return self.who_plain[p]
            k = ingredient_key(v)
            if k in self.who_vocab:
                return k
        return None

    def describe(self, product_id: str) -> dict:
        p = self.products.get(product_id)
        if p is None:
            raise KeyError(product_id)
        return {"product_id": p.product_id, "drug_name": p.drug_name,
                "active_ingredient": p.active_ingredient, "dosage_form": p.dosage_form,
                "ingredients": self.ingredients(product_id),
                "atc": self.resolve(product_id)}

    # -- precise ingredients and strengths ---------------------------------
    _FORM_FAMILY = (("tablet", ("tablet", "tab ")), ("capsule", ("capsule", "cap ", "softgel")),
                    ("oral liquid", ("syrup", "suspension", "liquid", "elixir", "drops", "solution")),
                    ("injection", ("injection", "infusion", "vial")))

    def ingredients(self, product_id: str) -> dict:
        """The medicine's ingredients with amount and unit.

        source 'xlsx':   an exact formulation in Final_arpa_database.xlsx has the same
                         ingredients, the same strength of every ingredient and a
                         matching route; values are read from that formulation's name.
        source 'apollo': no exact formulation in the xlsx (it is much smaller than the
                         Apollo list), so Apollo's own values are given, labelled so.
        source 'none':   Apollo lists no ingredients for this brand.
        """
        p = self.products[product_id]
        apollo = apollo_strengths(p.active_ingredient)
        if not apollo:
            return {"source": "none", "items": [], "formulation": None,
                    "message": "Apollo lists no ingredients for this brand, and without them the "
                               "xlsx cannot be searched. Enter the generic name."}

        def apollo_item(a: dict) -> dict:
            text = (f"{fmt_num(a['amount'])} {a['unit'] or ''}".strip().replace(" %", "%")
                    if a["amount"] is not None else None)
            return {"name": a["name"].title(), "name_source": "apollo", "unit_from_xlsx_only": False, "apollo_name": a["name"], "standard_name": None,
                    "amount": a["amount"], "unit": a["unit"], "text": text}

        keys = [self.match_ingredient(a["name"]) for a in apollo]
        best = None
        unit_conflicts = []
        if None not in keys and all(a["amount"] is not None for a in apollo):
            route = apollo_route(p.dosage_form, p.drug_name)
            form_text = f" {p.dosage_form} {p.drug_name} ".lower()
            family = next((f for f, words in self._FORM_FAMILY if any(w in form_text for w in words)), None)
            hits = []
            unit_conflicts: list[str] = []
            for r in self.who_by_set.get(frozenset(keys), []):
                if route and r.routes and route not in r.routes:
                    continue
                # A row whose title has more ingredients than the sheet recognised
                # ('Azelnidipine 16mg + Metoprolol Succinate 50mg', only metoprolol
                # recognised) is a different medicine, never an exact match.
                if "not found in who atc sheet" in r.note.lower() or amount_count(r.formulation) > len(r.ingredients):
                    continue
                plain_texts = [xlsx_amount_text(r.formulation, a["amount"]) for a in apollo]
                texts = [xlsx_amount_text(r.formulation, a["amount"], a["unit"]) for a in apollo]
                if None in texts:
                    if None not in plain_texts:
                        unit_conflicts.append(r.formulation)  # same numbers, other units
                    continue
                who_names = {ingredient_key(n): n for n in r.ingredients}
                if not amounts_belong(r.formulation,
                                      [[who_names.get(k, ""), a["name"]] for a, k in zip(apollo, keys)],
                                      [a["amount"] for a in apollo]):
                    continue
                same_family = bool(family) and r.form_group.lower().startswith(family)
                title = r.formulation.lower().replace("sulph", "sulf")
                salt_words = {w for a in apollo for w in re.split(r"[^a-z]+", a["name"].lower().replace("sulph", "sulf"))
                              if w in SALT_TOKENS}
                salt_ok = all(w in title for w in salt_words)
                release_ok = (is_modified_release(form_text)
                              == (r.form_group.lower().endswith("-mr") or is_modified_release(r.formulation)))
                hits.append(((0 if same_family else 1, 0 if salt_ok else 1, 0 if release_ok else 1,
                              len(r.formulation)), r, texts))
            if hits:
                hits.sort(key=lambda h: h[0])
                # A release note only when the xlsx has this formulation in BOTH release
                # types and the one with the other type was taken. When the xlsx has
                # only an SR version, Indian brand names often just leave 'SR' out.
                both_types = len({h[0][2] for h in hits}) > 1
                best = (hits[0][0][2] == 0 or not both_types, None, hits[0][1], hits[0][2])
                others = sorted({h[1].formulation for h in hits[1:]})

        if best is None:
            items = [apollo_item(a) for a in apollo]
            why = ("an ingredient is not in the xlsx" if None in keys
                   else "Apollo's strengths could not be read" if any(a["amount"] is None for a in apollo)
                   else "no xlsx formulation has these ingredients at this strength, unit and form")
            msg = f"No exact formulation in the xlsx ({why}). Values below are from the Apollo list."
            if unit_conflicts:
                msg += (f" CHECK THE UNIT: the xlsx has the same numbers in another unit"
                        f" ({unit_conflicts[0]}). One of the two lists may be wrong.")
            return {"source": "apollo", "items": items, "formulation": None,
                    "unit_conflict": unit_conflicts[:3], "message": msg}

        release_ok, _, row, texts = best
        who_name = {ingredient_key(n): n for n in row.ingredients}
        items = []
        for a, k, text in zip(apollo, keys, texts):
            item = apollo_item(a)
            # name: as the xlsx formulation writes it, salt included (Metoprolol
            # Succinate), else as Apollo writes it; standard_name: the WHO name.
            names = [who_name.get(k, ""), a["name"]]
            at = _name_pos(row.formulation, names)
            vat = _value_pos(row.formulation, a["amount"], at or 0) if at is not None else None
            xname = xlsx_name_text(row.formulation, at, vat, names) if vat is not None else None
            # The more specific name wins: Apollo 'Metoprolol Succinate' over xlsx 'Metoprolol'.
            if xname and set(xname.lower().split()) < set(a["name"].lower().split()):
                xname = None
            item.update(standard_name=who_name.get(k, a["name"]).capitalize(), text=text,
                        name=xname or item["name"], name_source="xlsx" if xname else "apollo",
                        # Apollo gave the number with no unit ('PANTOPRAZOLE-40'); the unit
                        # shown is the xlsx's, and the page says so.
                        unit_from_xlsx_only=a["unit"] is None)
            m = re.match(r"([\d.]+)\s*(.*)", text)
            if m:
                item["unit"] = m.group(2) or item["unit"]
            items.append(item)
        msg = f"Exact formulation found in the xlsx: {row.formulation}."
        if not release_ok:
            r_mr = row.form_group.lower().endswith("-mr") or is_modified_release(row.formulation)
            msg += (" Note: the xlsx formulation is modified-release but the brand name does not say so"
                    if r_mr else " Note: the brand name says modified-release but the xlsx formulation does not")
            msg += "; the ingredients and strengths match. Check the release type on the pack."
        return {"source": "xlsx", "items": items, "formulation": row.formulation,
                "form_group": row.form_group, "also_listed_as": others[:5],
                "release_mismatch": not release_ok, "message": msg}

    def resolve(self, product_id: str) -> dict:
        with self._lock:
            cached = self._resolved.get(product_id)
        if cached is not None:
            return cached
        p = self.products[product_id]
        out = self._resolve(p)
        with self._lock:
            if len(self._resolved) > 50_000:
                self._resolved.clear()
            self._resolved[product_id] = out
        return out

    def _resolve(self, p: ApolloProduct) -> dict:
        route = apollo_route(p.dosage_form, p.drug_name)
        parsed = parse_ingredients(p.active_ingredient)
        if not parsed:
            return {"status": "NO_INGREDIENTS", "route": route, "components": [], "atc_codes": [],
                    "message": "Apollo lists no ingredients for this brand. ATC cannot be found; "
                               "enter the generic name."}

        # Each Apollo ingredient -> the key the WHO sheet knows it by.
        salts = []
        for name, strength in parsed:
            known = self.match_ingredient(name)
            salts.append({"apollo_name": name, "key": known or plain_name(name),
                          "known": known is not None, "strength": strength})

        components: list[dict] = []
        all_keys = frozenset(s["key"] for s in salts)
        combo_rows = [r for r in self.who_by_set.get(all_keys, [])
                      if r.atc and "+" not in r.atc] if len(salts) > 1 else []
        if combo_rows:
            # A true WHO combination code (J01CR02 for amoxicillin + clavulanic acid).
            components.append(self._component(
                label=" + ".join(s["key"] for s in salts), rows=combo_rows,
                route=route, strength=None, apollo_names=[s["apollo_name"] for s in salts]))
        else:
            # Otherwise one code per ingredient, the way the sheet joins derived codes.
            for s in salts:
                if not s["known"]:
                    components.append(self._who_fallback(s["apollo_name"], route, None))
                    continue
                rows = self.who_by_set.get(frozenset([s["key"]]), [])
                comp = self._component(
                    label=s["key"], rows=rows, route=route, strength=s["strength"],
                    apollo_names=[s["apollo_name"]])
                if comp["status"] == "NO_ATC":
                    # The sheet has the ingredient only inside combinations, left it
                    # blank, or has it only for another route (phenylephrine eye
                    # drops for a tablet): ask the full WHO list.
                    comp = self._who_fallback(s["apollo_name"], route, comp)
                components.append(comp)
        for c in components:
            c.setdefault("source", "arpa_sheet")

        statuses = {c["status"] for c in components}
        if statuses <= {"MATCHED"}:
            status = "MATCHED"
            msg = "Every ingredient has one ATC code. The doctor still confirms the medicine."
        elif statuses & {"NOT_IN_ATC_SHEET", "NO_ATC"}:
            status = "PARTIAL"
            missing = [c["ingredient"] for c in components if c["status"] in ("NOT_IN_ATC_SHEET", "NO_ATC")]
            msg = "No ATC code for: " + ", ".join(missing) + ". Checks for these will not run."
        else:
            status = "NEEDS_SELECTION"
            msg = "More than one ATC code fits. Select the right one for each ingredient marked 'choose'."
        who = [c["ingredient"] for c in components if c.get("source") == "who_atc" and c["status"] in ("MATCHED", "CHOOSE")]
        if who:
            msg += " From the WHO ATC list, not the ARPA sheet: " + ", ".join(who) + "."
        return {"status": status, "route": route, "components": components,
                "uses_who_fallback": bool(who), "fallback_error": self.fallback_error,
                "atc_codes": [c["atc"] for c in components if c["atc"]],
                "atc_joined": "+".join(c["atc"] for c in components if c["atc"]) if status == "MATCHED" else None,
                "message": msg}

    def _component(self, label: str, rows: list[WhoRow], route: str | None,
                   strength: float | None, apollo_names: list[str]) -> dict:
        coded = [r for r in rows if r.atc]
        if not coded:
            note = next((r.note for r in rows if r.note), "")
            return {"ingredient": label, "apollo_names": apollo_names, "status": "NO_ATC",
                    "atc": None, "options": [],
                    "message": f"The ATC sheet has {label} but no code for it" + (f" ({note})" if note else "") + "."}

        fit = [r for r in coded if route is None or not r.routes or route in r.routes]
        if not fit:
            # The sheet has codes for this ingredient, but only for other routes
            # (phenylephrine: eye drops only, the brand is a tablet). Offering an
            # eye code for a tablet would be wrong, so none is offered.
            other = sorted({r.atc for r in coded})
            return {"ingredient": label, "apollo_names": apollo_names, "status": "NO_ATC",
                    "atc": None, "options": [], "other_route_codes": other,
                    "message": f"The ATC sheet has {label} only for other routes "
                               f"({', '.join(sorted({g for r in coded for g in r.routes}) or ['?'])}: "
                               f"{', '.join(other)}), not for {route}. No code given."}
        basis = "route" if route else "ingredient"

        def codes_of(rs: list[WhoRow]) -> list[str]:
            seen: list[str] = []
            for r in rs:
                for c in [r.atc] + r.also:
                    if c and c not in seen and code_fits_route(c, route):
                        seen.append(c)
            return seen

        codes = codes_of(fit)
        if not codes:
            other = sorted({c for r in fit for c in [r.atc] + r.also if c})
            return {"ingredient": label, "apollo_names": apollo_names, "status": "NO_ATC",
                    "atc": None, "options": [], "other_route_codes": other,
                    "message": f"The ATC sheet's codes for {label} ({', '.join(other)}) are for "
                               f"another route, not {route}. No code given."}
        if len(codes) > 1 and strength is not None:
            same = [r for r in fit if any(lo <= strength <= hi for lo, hi in r.strengths)]
            if same and len(codes_of(same)) == 1:
                fit, codes, basis = same, codes_of(same), "strength"

        def example(code: str) -> dict:
            r = next((r for r in fit if r.atc == code), None)
            if r is None:
                r = next(r for r in fit if code in r.also)
                return {"atc": code, "example": r.formulation, "form_group": r.form_group,
                        "why": f"Alternative named in the sheet: {r.note}"}
            return {"atc": code, "example": r.formulation, "form_group": r.form_group,
                    "why": r.note or r.match_type}

        options = [example(c) for c in codes]
        comp = {"ingredient": label, "apollo_names": apollo_names, "options": options, "basis": basis}
        if len(codes) == 1:
            comp.update(status="MATCHED", atc=codes[0], message=f"{label} -> {codes[0]} (by {basis})")
        else:
            comp.update(status="CHOOSE", atc=None,
                        message=f"{label}: more than one code fits. Select the one that matches the use.")
        return comp

    def confirm(self, product_id: str, selections: dict[int, str] | None = None) -> dict:
        """The doctor's choice of medicine. ATC is not asked for on the page any more:
        a code the doctor does select must be one of that component's options, and
        a component with more than one fitting code is left unresolved (atc None,
        listed in atc_unresolved), never guessed."""
        d = self.describe(product_id)
        sel = {int(k): str(v).strip().upper() for k, v in (selections or {}).items()}
        final: list[dict] = []
        problems: list[str] = []
        for i, c in enumerate(d["atc"]["components"]):
            allowed = [o["atc"] for o in c.get("options", [])]
            if c["status"] == "MATCHED":
                code = sel.get(i, c["atc"])
            elif c["status"] == "CHOOSE":
                code = sel.get(i)  # may be None: left unresolved, not guessed
            else:
                code = None  # no code exists: reported, not invented
            if code and code not in allowed:
                problems.append(f"{code} is not an option for {c['ingredient']}.")
                continue
            final.append({"ingredient": c["ingredient"], "atc": code, "status": c["status"]})
        if problems:
            return {"ok": False, "problems": problems, "product": d}
        return {"ok": True, "product_id": product_id, "drug_name": d["drug_name"],
                "active_ingredient": d["active_ingredient"], "dosage_form": d["dosage_form"],
                "ingredients": d["ingredients"],
                "atc_unresolved": [f["ingredient"] for f in final if f["status"] == "CHOOSE" and not f["atc"]],
                "components": final,
                "atc_codes": [f["atc"] for f in final if f["atc"]],
                "missing": [f["ingredient"] for f in final if not f["atc"]]}


_catalogue: Catalogue | None = None
_load_lock = threading.Lock()


def get_catalogue() -> Catalogue:
    """Loaded on first use (about 10 s), then kept in memory."""
    global _catalogue
    if _catalogue is None:
        with _load_lock:
            if _catalogue is None:
                _catalogue = Catalogue(config.APOLLO_CSV, config.ATC_XLSX, config.DATABASE_URL).load()
    return _catalogue


if __name__ == "__main__":
    import json

    cat = get_catalogue()
    for q in sys.argv[1:] or ["Telma 40"]:
        print(json.dumps(cat.search_brand(q, limit=5), indent=2, ensure_ascii=False))
