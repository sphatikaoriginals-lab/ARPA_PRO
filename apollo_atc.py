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
from salt_forms import moiety_key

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


def parse_ingredients(raw: str | None) -> list[tuple[str, float | None]]:
    """'LEVOCETIRIZINE+ MONTELUKAST-2.5+ 4MG+ MG' -> [('LEVOCETIRIZINE', 2.5), ('MONTELUKAST', 4.0)].

    The names end at the last '-' that is followed by a number or by nothing, so
    'N-ACETYLCYSTEINE-600MG' keeps its first hyphen.
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    names_part, strength_part = raw, ""
    for i in range(len(raw) - 1, -1, -1):
        if raw[i] != "-":
            continue
        rest = raw[i + 1:].lstrip()
        if not rest or rest[0].isdigit() or rest[0] == ".":
            names_part, strength_part = raw[:i], raw[i + 1:]
            break
    names = [n.strip() for n in names_part.split("+") if n.strip()]
    nums = [float(x) for x in _NUM.findall(strength_part)]
    if len(nums) != len(names):
        nums = [None] * len(names)  # cannot align strengths to names: do not guess
    return list(zip(names, nums))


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
              "liquid", "strip", "kid")),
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
)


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
    """Route from the Apollo dosage form, then from the brand name. None = unknown."""
    for text in (dosage_form, drug_name):
        t = f" {(text or '').lower()} "
        for route, words in _ROUTE_WORDS:
            if any(w in t for w in words):
                return route
    return None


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

    def __init__(self, apollo_csv: str, atc_xlsx: str):
        self.apollo_csv = apollo_csv
        self.atc_xlsx = atc_xlsx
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
        logger.info("apollo_atc loaded: %d Apollo products, %d WHO formulation rows",
                    len(self.products), len(self.who_rows))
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
                "atc": self.resolve(product_id)}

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
                    components.append({
                        "ingredient": s["key"], "apollo_names": [s["apollo_name"]],
                        "status": "NOT_IN_ATC_SHEET", "atc": None, "options": [],
                        "message": f'"{s["apollo_name"]}" is not in the ATC sheet. No code given.'})
                    continue
                rows = self.who_by_set.get(frozenset([s["key"]]), [])
                components.append(self._component(
                    label=s["key"], rows=rows, route=route, strength=s["strength"],
                    apollo_names=[s["apollo_name"]]))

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
        return {"status": status, "route": route, "components": components,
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
        """The doctor's choice. Every selected code must be one of that component's
        options; an unresolved component left without a choice is refused."""
        d = self.describe(product_id)
        sel = {int(k): str(v).strip().upper() for k, v in (selections or {}).items()}
        final: list[dict] = []
        problems: list[str] = []
        for i, c in enumerate(d["atc"]["components"]):
            allowed = [o["atc"] for o in c.get("options", [])]
            if c["status"] == "MATCHED":
                code = sel.get(i, c["atc"])
            elif c["status"] == "CHOOSE":
                code = sel.get(i)
                if not code:
                    problems.append(f"Select an ATC code for {c['ingredient']}.")
                    continue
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
                _catalogue = Catalogue(config.APOLLO_CSV, config.ATC_XLSX).load()
    return _catalogue


if __name__ == "__main__":
    import json

    cat = get_catalogue()
    for q in sys.argv[1:] or ["Telma 40"]:
        print(json.dumps(cat.search_brand(q, limit=5), indent=2, ensure_ascii=False))
