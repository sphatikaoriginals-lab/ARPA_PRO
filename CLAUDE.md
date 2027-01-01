# ARPA_Pro — project guide for Claude

## What this is
A stylus prescription pad for Indian doctors (Android tablet for now). The doctor handwrites
medicines; ARPA resolves each to its active ingredients and instantly shows DDIs, ADRs, organ
toxicity, enzyme/transporter (PK) effects, protein targets/pathways (PD), QT and serotonin burden,
and patient-specific alerts (eGFR, liver, pregnancy, asthma/COPD, potassium).
It is decision SUPPORT. The doctor decides. Never auto-accept a medicine or hide an incomplete check.

## Stack
- FastAPI app in `app.py` (~2,100 lines). Run: `uvicorn app:app --host 0.0.0.0 --port 8000`
- PostgreSQL 17 via Homebrew, database `arpa_pro` (`ARPA_DATABASE_URL` in `.env`). psycopg 3.
- Python venv in `.venv` (Python 3.15).
- Gemini (`GEMINI_API_KEY`) for handwriting reading and the AI clinical brief.
- Eka Care API for live brand lookup (`importers/eka_client.py`).
- `database/arpa.db` is an old SQLite file and is NOT used.

## Scripts (run from the project folder)
- `bash scripts/fix_safety_tables.sh`: backup DB, apply all schema files, load Phase 6 safety data, smoke-test.
- `bash scripts/export_snapshot.sh`: plain-SQL copy of the DB (backups/arpa_pro_snapshot.sql.gz) for testing elsewhere.
- `bash scripts/restart_server.sh`: stop whatever is on the port, then start fresh.
- `bash scripts/start_scribe.sh`: start the server and print the tablet URL.
- `.venv/bin/python scripts/map_apollo_to_atc.py`: map every Apollo brand to WHO ATC codes
  (data_sources/apollo/apollo_atc_mapping.csv) and list the ingredients with no code.
- `.venv/bin/python importers/import_apollo_brands.py [--dry-run]`: load Apollo brands (product_id 'APL…')
  into drug_products/product_ingredients so the MAIN page and the audit use them. Strength from the xlsx
  when exact, else Apollo (basis column says which). A brand with any salt not in ARPA is NOT loaded
  (skip list: data_sources/apollo/apollo_import_skipped.csv). Re-runnable; take a pg_dump first.
  Loaded 172,671 brands on 2026-12-17 (backup: backups/arpa_pro-before-apollo-20261217-113330.dump).
- `.venv/bin/python importers/import_label_ddis.py`: DDI rules from FDA drug labels (15 rows, reviewed_by NULL,
  awaiting clinician review). Re-runnable.
- `.venv/bin/python migrate.py` then `importers/seed_allergy_classes.py`: allergy tables (done 2026-12-30).
- `.venv/bin/python scripts/apollo_missing_ingredients.py`: review worklist for Apollo products with no
  ingredients; loads nothing.
- `.venv/bin/python importers/import_duet_reference_data.py [--dry-run]`: load the three reference
  workbooks in `data_sources/reference/` (FDA CYP + transporter lists, NTI drugs, prodrugs, fe/fm/Fg,
  inhibition strength, observed AUC ratios, 8,604 measured ChEMBL constants, 1,219 ChEMBL target actions,
  and from 2026-12-30 the PK pathway workbook: 1,038 PK profiles, 7,463 source quotes, 178 conflicts,
  58 kinetic constants). Needs migrations 0005, 0006 and 0007. Loaded 2026-12-30 (backup: backups/arpa_pro-before-duet-20261230.dump).
  Names it could not resolve to ONE ARPA ingredient: data_sources/duet_import_skipped.csv.
- `.venv/bin/python importers/import_atc_pdf_references.py [--dry-run]`: load the six reference PDFs
  in `data_sources/reference/pdf/` (migrations 0008-0010). Loaded 2026-12-31
  (backup: backups/arpa_pro-before-pdfrefs-20261231.dump). Re-runnable; it fails loudly rather than
  letting a card fall into ON CONFLICT DO NOTHING.
- `.venv/bin/python scripts/test_risk_score.py`: run after changing risk_score.py.
- `.venv/bin/python scripts/test_pdf_references.py`: 37 checks on the PDF reference data and the
  excipient allergy path. Run after changing import_atc_pdf_references.py or evaluate_allergies.
- `.venv/bin/python scripts/test_reference_data.py`: 28 checks on the reference tables above.
- `.venv/bin/python scripts/test_apollo_atc.py`: 59 checks for the Apollo -> ATC mapper. Run after changing apollo_atc.py.
- `.venv/bin/python scripts/test_clinical_rules.py`: 46 clinical regression checks. Run after ANY change to
  app.py, salt_forms.py or the registries.

## Key files
- `app.py`: all API routes and clinical logic. Main route: `POST /api/audit-prescription`.
- `salt_forms.py`: merges a base molecule and its salt (Levothyroxine + Levothyroxine sodium) into one
  active moiety; never merges two different molecules. Applied in `get_product_composition`.
- `scribe_api.py`: stylus pad API. `POST /api/scribe/recognize` (PNG of one line -> Gemini readings
  -> DB candidates), `POST /api/scribe/match` (typed text), `GET /scribe` (UI).
- `static/index.html`: THE ONLY page. Screens: Dashboard, Patient, Medications, Safety Analysis, Reports,
  Ingredients (#ingredients, was apollo.html), Scribe Pad (#scribe, was scribe.html), Rx Pad (#rxpad, was
  pad.html + pad.js). Each folded-in screen keeps its CSS scoped under `#screen-<name> .<prefix>-root`, its
  ids prefixed (ing-, sc-, pad-) and its JS in its own function scope. /apollo, /scribe and /pad redirect.
- `apollo_atc.py` + `apollo_api.py` + the Ingredients screen (/#ingredients): the page shows each brand's
  exact ingredients with strength (mg, mcg, IU, % w/w, mg/5 ml). Values come from the xlsx when it has an
  exact formulation (same ingredients, same strength of each, same route; each value checked to sit next
  to ITS ingredient in the title; combination rows with an unrecognised ingredient are never used),
  otherwise from Apollo, labelled `source` "xlsx" / "apollo" / "none". ATC is not shown on the page.
  Older ATC notes: brand -> ingredients
  (data_sources/apollo/apollo_medicines.csv) -> WHO ATC (data_sources/apollo/Final_arpa_database.xlsx,
  sheet Details). Never auto-accepts: the doctor picks the brand, and picks the ATC code wherever more
  than one fits. Codes tied to another route (S01 eye code for a tablet) are never offered.
  Fallback: an ingredient the sheet lacks (or has only for another route) gets its code from the full
  WHO list in Postgres (who_atc_codes + who_atc_ddd routes), marked source "who_atc" in the API and UI.
  If the database cannot be read, `fallback_error` says so in every result; no code is invented.
- `database/*.sql`: schema. `create_database.py` applies all six files in order.
- `importers/`: data loaders (NRCeS CDCI, WHO ATC/DDD, ChEMBL, Scheife DDI, ICH M12, NICE NG5, Phase 6 registries).

- Quantitative PK reference tables (migrations 0005/0006, all `reviewed_by` NULL — NOT clinician reviewed):
  `ingredient_nti_status` (regulators' NTI lists; the audit now reads NTI from here as well as from
  ingredient_pk_mechanisms, so lithium, levothyroxine, digitoxin and vancomycin are flagged even with no
  CYP row), `ingredient_prodrug_activation`, `ingredient_excretion_fraction` (fe),
  `ingredient_metabolic_fraction` (fm; EVERY published estimate is kept, keyed by source — midazolam
  CYP3A4 IV has five, 0.536 to 0.802), `ingredient_gut_availability` (Fg), `perpetrator_effect_strength`
  (IR/IC), `ddi_observed_aucr` (observed clinical AUC ratios), `ingredient_target_constants` (IC50/Ki/%
  inhibition, 251 rows flagged needs_human_check). Nothing in these tables fires an alert on its own yet.

- Per-ingredient PK profiles (migration 0007, `reviewed_by` NULL): `ingredient_pk_profile` (1,038 drugs +
  106 biologics: F, Tmax, food effect, protein binding, Vd, metabolising enzymes, inhibition/induction,
  active metabolites, transporters, fe, elimination route, half-life, clearance, fm, kept as the source
  printed them), `ingredient_pk_provenance` (7,463 verbatim quotes, one per field+source),
  `ingredient_pk_conflicts` (178 fields where two labels disagree -- both readings kept),
  `ingredient_kinetic_constants` (58: induction Indmax/EC50, time-dependent inhibition KI/kinact,
  Ki read from papers -- the numbers ChEMBL does not hold).

- Mechanism engine (`find_pathway_crossings` in app.py, audit key `pathway_crossings`): crosses the
  prescribed drugs' enzyme/transporter rows -- one drug blocks or induces a pathway another one is
  cleared or carried by. This finds interactions with NO hand-written rule (carbamazepine +
  atorvastatin), which previously reported "no rule matched". Severity = FDA perpetrator strength +
  victim sensitivity, escalated one step for an NTI victim. Prodrugs run the other way (omeprazole
  blocking CYP2C19 gives LESS active clopidogrel, not more) via `ingredient_prodrug_activation`.
  Each finding is marked `mechanistic: true` (a mechanism, not a study of that pair) and
  `covered_by_rule` where a written rule already covers the pair, so it is not scored twice.
  `shared_pathway_load` is the same data seen per pathway, for the enzyme/protein category.

- Reference data from the six PDFs (migrations 0008/0009/0010, `reviewed_by` NULL):
  `atc_safety_cards` (479 cards over 380 ATC codes, A01-A07: ingredients, ADRs, DDI, PK/PD, organ
  toxicity, food allergy, food-drug interaction, each card's own Source line). REFERENCE TEXT ONLY --
  the PDFs say most rows are general pharmacology knowledge and were not checked line by line, so no
  card drives a severity and the table is deliberately NOT in CLINICAL_CHECK_TABLES. A drug can hold
  two cards under one code (oral and injection: fosaprepitant IV vs aprepitant oral), so the key is
  (atc_code, source_document, drug_name).
  `ingredient_candidates` (the 214 "missing" medicines). The PDF means missing from
  ARPA_Pro_India_allopathic.xlsx, NOT from this database: 164 already have products here, 41 are
  ingredients with no product, and only 9 are absent. `gap` says which. They are NOT written into
  `ingredients`: a name that resolves with no safety data behind it makes every check read
  "no rule matched", which looks like "safe". Strengths are unverified and must not be used for dosing.
  `hepatic_model_proteins` (39) and `hepatic_model_gates` (18, G0-G17): the liver model's own tables.
  The source calls itself an uncalibrated research framework and not validated clinical software;
  these describe an engine that does not exist yet and fire nothing.

- `atc_excipient_allergens` (137 code-allergen rows) is the ONE table from the PDFs that fires alerts,
  because it is read off product labels. Checked in `_excipient_allergen_alerts` for EVERY allergy term
  the patient gives, including ones no drug-allergy class knows ("sesame", "isabgol") -- before this
  ran they fell into unmatched_terms while a contraindicated excipient sat in the prescription.
  `action` 'contraindicated' -> Contraindicated (and raises overall risk to CRITICAL), 'monitor' ->
  Major, 'trace_possible'/'ask' -> Moderate, 'high_sensitivity_only' -> Minor. `action` 'not_a_reason'
  is NEVER an alert: one row says shellfish allergy is not iodine allergy, so it is returned in
  `allergy.reassurances` instead. Overlapping PDFs are deduped to one alert at the strongest action.
  Every alert says the allergen is usually an excipient, so the pack in hand must be checked.

- ADR as a ranked list (`extract_adverse_effects` / `get_adverse_effect_lists` in app.py, audit keys
  `adverse_effects_ranked` and `adverse_effects_no_list`): the label's ADR paragraph is split into
  separate reactions and ranked serious -> very common -> common -> frequency not stated -> uncommon
  -> rare. A serious reaction leads the list whatever its frequency, with the frequency printed on it.
  Reformatting only: every item keeps the sentence it came from in `verbatim` (shown on hover). The
  splitting rules exist because each one loses meaning if skipped -- a sentence opening with a
  qualifier ("Rare: low blood counts, anaphylaxis") passes it to EVERY item in that sentence; a comma
  inside brackets ("(3.5% at 1,600 mg/day vs 2.3% placebo)") never splits; a fragment opening with
  "mainly/especially/in patients" is re-attached to the reaction before it instead of becoming a
  reaction of its own; "and" never splits an item, only a leading Oxford "and" is dropped.
  Source: `atc_safety_cards.adrs`, which covers ATC A01-A07 ONLY, so most prescriptions will have
  drugs with no list -- those are named in `adverse_effects_no_list` and shown as a data gap, never
  left out. The AI brief does not overwrite the ADR summary when a serious reaction exists: it kept
  writing "no rule matched the ADR category" over a card listing anaphylaxis.

- Label prose is repaired and listed, never dumped (`repair_label_text` / `split_clinical_list` in
  app.py; audit keys `contraindication_items` / `toxicity_items` on each `nrces_safety_profiles` row).
  Some NRCeS rows were stored after UTF-8 bytes were read as cp1252, so an em dash reached the screen
  as mojibake and warfarin's contraindications printed three times over (the repeats differed only by
  that damage). `_best_repair` decodes per sentence -- one sentence needs a single pass and another
  three, and a shared loop stops at the first that cannot be decoded. `split_clinical_list` turns the
  prose into points: a colon introduces a list only when the words before it say so (never for
  "Oral LD50 (rat): 1 g/kg", where stripping the label leaves a dose with nothing to say what it
  measures), repeated points and run-together repeats are dropped, and a bare "Also" is not a
  contraindication. The full label wording is kept and shown under "Label wording in full".
  The breakdown modal's ADR view (`adrModalHtml` in index.html) renders the ranked reactions, then
  these points, per drug.

- Organ toxicity: a label paragraph is not an organ mechanism. The CDSCO and NRCeS loaders pasted one
  label blob into every organ system a keyword touched -- 1,498 of the 1,772 `ingredient_organ_toxicity`
  rows repeat a mechanism across systems (warfarin's CONTRAINDICATIONS list was printing as its
  hepatotoxicity mechanism). The audit marks these `mechanism_is_label_text` (same ingredient + same
  mechanism under more than one organ_system) and the UI shows them as label text, folded away, never
  as a mechanism. Only the 274 organ-specific rows (FDA DILIrank/LiverTox, KDIGO, PneumoTox, PLLR,
  CredibleMeds) read as findings. The organ modal (`organModalHtml` in index.html) now follows
  `split_organ_findings`: actionable systems first with `why_flagged`, reference profiles folded,
  systems with no entry named last. Aceclofenac + warfarin went from 7 of 8 systems flagged to 2.
  A short mechanism stays one sentence -- bullets are only for text that is actually a list.

- `risk_score.py`: dashboard category scores (`risk_scores` in the audit). Label = worst finding's severity and
  the % stays inside that label's band; ungraded records get no %. Weights are NOT clinically reviewed.

## Coverage scope (from ARPA_Pro_Coverage_Scope.pdf, 22 Dec 2026 -- a decision, not data)
Which enzymes, transporters and PD axes the prototype covers. Kept here because it is a scope call,
not something to put in a table.
- Tier 1 CYPs, non-negotiable: CYP3A4, CYP2D6, CYP2C9, CYP2C19, CYP1A2. All five are defined in the
  FDA index substrate/inhibitor/inducer tables, so strong/moderate/weak data actually exists.
- Tier 2, in the prototype for India-specific reasons: CYP2E1 (paracetamol -> NAPQI; isoniazid and
  alcohol both induce it -- TB programme + paracetamol is the real hepatotoxicity overlap),
  CYP2B6 (efavirenz, bupropion, methadone -- NACO ART regimens), CYP2C8 (repaglinide + gemfibrozil,
  AUC ~8x). CYP3A5 *3 matters mainly for tacrolimus dosing: phase 2, not an OPD pad.
- Out of scope: CYP2A6, 2J2, 1B1, 2C18, 4A11 (DDI yield too low), CYP4F2 (warfarin dosing is a
  separate feature). Net 8 CYPs; more than that is scope creep.
- Non-CYP enzymes carry more deaths than the CYPs: NAT2 (~60% slow acetylators in India, INH
  hepatotoxicity), XO (allopurinol + azathioprine, AUC 4-5x, fatal myelosuppression), TPMT, UGT1A4/2B7
  (valproate + lamotrigine, AUC 2x, SJS/TEN), DPYD, and G6PD (2-10% prevalence; primaquine,
  nitrofurantoin, cotrimoxazole, dapsone -- malaria, UTI and leprosy programmes all collide with it).
  G6PD alone is worth more to an Indian OPD tool than half the CYPs.
- Transporters: P-gp (digoxin + amiodarone/verapamil/clarithromycin is the top transporter DDI
  globally), OATP1B1 and the rest per the PDF.

## Safety rules for any change
- Every medicine must be confirmed by the doctor before analysis. `confirmed_items` in the audit
  request carries the exact `product_id`; never fuzzy re-match a confirmed item.
- Never report "LOW" risk. The tables list known dangers only, so when nothing fires the tier is
  `NO_RULE_MATCHED` and `coverage` names every drug pair that has no rule.
- Never accept a medicine on similarity alone (`resolve_typed_medicine`): look-alikes are returned as
  `unresolved_suggestions`, not analysed.
- Read registries through `fetch_registry_rows` so a rule stored on one salt reaches the other salts.
- If any medicine is unresolved or any check could not run, say so loudly in the response and UI.
- Never swallow exceptions silently in clinical paths. Log them and surface them.
- Escape all DB/API text before putting it into HTML (`esc()` in index.html).
- Keep `app.py.bak-2026-12-14` until the scribe changes are verified.

## Known open issues (fix in this order)
1. Phase 6 tables were missing in the DB (QT/serotonin, renal, pregnancy), so those checks silently
   skipped. `database/05_...sql` was rewritten on 2026-12-14 to match app.py and the seeder (old file in
   `database/archive/`). Run `scripts/fix_safety_tables.sh` and confirm the smoke test passes.
   Still open: `table_exists` makes a missing table skip silently; it should raise a visible warning.
   FIXED 2026-12-14, verified against a copy of the real DB: salt/base duplicates (salt_forms.py),
   scribe recall for misread names (confusion variants + near-miss fallback + strength ranking),
   and alert fatigue (organ findings split into organ_actionable_by_system / organ_reference_by_system;
   a routine 5-drug Rx went from 7 flagged organ systems to 1).
2. Scribe pad not yet tested end-to-end against the real DB, Gemini, and a stylus.
3. FIXED: AI brief now drops whole list items (never cuts the JSON) and returns `omitted_items`/`partial`;
   the prompt forbids "no alerts" when anything was omitted.
4. FIXED: `live_sync` failures are logged and returned as `sync_errors`; an audit where nothing resolved
   reports `overall_risk: "NOT_ASSESSED"`. The audit also returns `checks_skipped`,
   listing any clinical table that is missing or empty, so a silently-skipped check is visible.
5. No auth on any endpoint; demo on a private Wi-Fi only.
6. FIXED (data): 3,481 of 4,840 ingredients now carry an ATC code; ATC-triggered NICE rules work.
7. requirements.txt exists (pinned). No git yet (`.gitignore` exists). Only test: scripts/smoke_test_safety.py.
8. Pediatrics needs a weight (kg) field; the engine does not use weight yet.
9. Source-data error: 'Cefoprox CV 200' and similar cefpodoxime products also list Cefuroxime as an
   ingredient. Not fixable by rule; needs a data correction or an NRCeS report.
10. OPEN, clinical data: many well-known interactions have no rule (e.g. allopurinol+azathioprine,
   verapamil+metoprolol, simvastatin+gemfibrozil, valproate+meropenem). On 2026-12-14, 33 of 55 textbook
   pairs had no DDI rule. 2026-12-30: golden set 17/20 after label rules; the rest of the 55 still unchecked. They are now shown as NO_RULE_MATCHED, not LOW, but the rules still need adding
   from a cited source and a clinician's review.

## UI
`static/index.html` is THE user interface and the only page (decided 2026-12-17: everything in one place).
Keep its existing screens' layout as it is; new tools are added as new screens in the sidebar.

## Conventions
- Talk to the user in Hinglish, plain words.
- Before editing `app.py`, make a dated backup or use git once it is set up.
