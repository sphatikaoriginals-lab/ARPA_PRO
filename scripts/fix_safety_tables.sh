#!/usr/bin/env bash
# One command to repair the patient-safety tables (QT/serotonin, renal, pregnancy,
# organ toxicity), reload their data, and prove the checks fire.
#   bash scripts/fix_safety_tables.sh
source "$(dirname "$0")/_common.sh"

step "1/5 Backup current database"
mkdir -p backups
STAMP="$(date +%Y%m%d-%H%M%S)"
pg_dump "$DB" -Fc -f "backups/arpa_pro-$STAMP.dump"
ok "Saved backups/arpa_pro-$STAMP.dump  (restore: pg_restore -c -d arpa_pro backups/arpa_pro-$STAMP.dump)"

step "2/5 Apply schema files in order"
if psql "$DB" -qtAc "SELECT to_regclass('public.ingredient_organ_toxicity') IS NOT NULL" | grep -q t; then
  cols="$(psql "$DB" -qtAc "SELECT string_agg(column_name, ', ' ORDER BY ordinal_position) FROM information_schema.columns WHERE table_name='ingredient_organ_toxicity'")"
  rows="$(psql "$DB" -qtAc "SELECT COUNT(*) FROM ingredient_organ_toxicity")"
  ok "existing ingredient_organ_toxicity: $rows rows; columns: $cols"
fi
for f in "${SCHEMA_FILES[@]}"; do
  psql "$DB" -q -v ON_ERROR_STOP=1 -c "SET client_min_messages = warning" -f "$f" >/dev/null
  ok "$f"
done

step "3/5 Load Phase 6 safety data"
"$PY" importers/seed_phase6_clinical_registries.py | sed 's/^/  /'

step "4/5 Check row counts"
fail=0
for t in ingredient_organ_toxicity ingredient_renal_thresholds ingredient_qt_serotonin_registry ingredient_pregnancy_risks; do
  n="$(psql "$DB" -qtAc "SELECT COUNT(*) FROM $t")"
  if [[ "$n" -gt 0 ]]; then ok "$t: $n rows"; else warn "$t: 0 rows"; fail=1; fi
done
[[ $fail -eq 0 ]] || warn "Some tables are empty. Usually the ingredients are missing: run importers/seed_ingredients_from_atc.py first, then re-run this script."

step "5/5 Clinical regression tests"
"$PY" scripts/test_clinical_rules.py

echo; echo "${GRN}${BLD}Done.${RST}"
