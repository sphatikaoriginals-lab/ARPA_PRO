import os
import sys
from dotenv import load_dotenv
import psycopg
from importers.eka_client import sync_eka_search_to_db

load_dotenv()

DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")


def fmt_strength(val) -> str:
    return f"{float(val):g}"


def find_brands_by_query(cur: psycopg.Cursor, query: str, limit: int = 10):
    cur.execute(
        """
        WITH matches AS (
            SELECT
                p.product_id,
                GREATEST(
                    similarity(LOWER(p.brand_name::text), LOWER(%s)),
                    CASE WHEN LOWER(p.brand_name::text) LIKE LOWER(%s) THEN 0.85 ELSE 0 END
                ) AS score
            FROM drug_products p
            WHERE LOWER(p.brand_name::text) %% LOWER(%s)
               OR LOWER(p.brand_name::text) LIKE LOWER(%s)

            UNION ALL

            SELECT
                s.entity_id AS product_id,
                GREATEST(
                    similarity(LOWER(s.synonym::text), LOWER(%s)),
                    CASE WHEN LOWER(s.synonym::text) LIKE LOWER(%s) THEN 0.85 ELSE 0 END
                ) AS score
            FROM drug_synonyms s
            WHERE s.entity_type = 'product'
              AND (LOWER(s.synonym::text) %% LOWER(%s)
                   OR LOWER(s.synonym::text) LIKE LOWER(%s))
        ),
        ranked AS (
            SELECT product_id, MAX(score) AS best_score
            FROM matches
            GROUP BY product_id
            ORDER BY best_score DESC
            LIMIT %s
        )
        SELECT
            p.product_id,
            p.brand_name::text,
            COALESCE(p.manufacturer, 'Unknown'),
            COALESCE(p.dosage_form, p.product_type, 'Unknown'),
            COALESCE(f.release_type, 'Standard'),
            ROUND(r.best_score::numeric, 2) AS match_score
        FROM ranked r
        JOIN drug_products p ON p.product_id = r.product_id
        LEFT JOIN drug_formulations f ON f.product_id = p.product_id
        ORDER BY r.best_score DESC, p.brand_name;
        """,
        (query, f"%{query}%", query, f"%{query}%", query, f"%{query}%", query, f"%{query}%", limit),
    )
    return cur.fetchall()


def get_product_composition(cur: psycopg.Cursor, product_id: str, dosage_form: str = ""):
    dform = (dosage_form or "").lower()
    is_topical = any(k in dform for k in ("gel", "cream", "ointment", "lotion", "shampoo", "powder", "paste", "foam"))
    is_sensory = any(k in dform for k in ("eye", "ear", "ophthalmic", "otic", "nasal"))

    if is_topical:
        route_rank = "CASE WHEN LEFT(di.identifier_value::text, 1) = 'D' OR LEFT(di.identifier_value::text, 3) = 'M02' THEN 0 ELSE 1 END"
    elif is_sensory:
        route_rank = "CASE WHEN LEFT(di.identifier_value::text, 1) IN ('S', 'R') THEN 0 ELSE 1 END"
    else:
        # Systemic dosage forms (tablet, capsule, injection, syrup) deprioritize topical/sensory ATC codes
        route_rank = "CASE WHEN LEFT(di.identifier_value::text, 1) IN ('D', 'S') OR LEFT(di.identifier_value::text, 3) = 'M02' THEN 1 ELSE 0 END"

    cur.execute(
        f"""
        SELECT
            i.ingredient_id,
            i.generic_name::text,
            pi.strength_value,
            pi.strength_unit,
            pi.basis,
            COALESCE(i.atc_code, (
                SELECT di.identifier_value::text
                FROM drug_identifiers di
                WHERE di.entity_type = 'ingredient'
                  AND di.entity_id = i.ingredient_id
                  AND di.identifier_type = 'ATC'
                ORDER BY {route_rank}, di.identifier_value
                LIMIT 1
            )) AS primary_atc
        FROM product_ingredients pi
        JOIN ingredients i ON i.ingredient_id = pi.ingredient_id
        WHERE pi.product_id = %s
          AND pi.is_active = TRUE
        ORDER BY pi.strength_value DESC, i.generic_name;
        """,
        (product_id,),
    )
    rows = cur.fetchall()

    enriched = []
    for ing_id, generic, val, unit, basis, atc_code in rows:
        atc_class = None
        if atc_code:
            cur.execute(
                "SELECT atc_name::text FROM who_atc_codes WHERE atc_code = LEFT(%s, 5)",
                (atc_code,),
            )
            res = cur.fetchone()
            atc_class = res[0] if res else None
        enriched.append((ing_id, generic, val, unit, basis, atc_code, atc_class))
    return enriched


def find_brands_by_ingredient(cur: psycopg.Cursor, query: str, limit: int = 25):
    # 1. Exact generic name or exact ATC code match first (prevents -prazole cross-bleed)
    cur.execute(
        """
        SELECT
            p.product_id,
            p.brand_name::text,
            COALESCE(p.manufacturer, 'Unknown'),
            i.generic_name::text,
            pi.strength_value,
            pi.strength_unit,
            pi.basis,
            (SELECT COUNT(*) FROM product_ingredients pi2 WHERE pi2.product_id = p.product_id) AS ing_count
        FROM ingredients i
        JOIN product_ingredients pi ON pi.ingredient_id = i.ingredient_id
        JOIN drug_products p ON p.product_id = pi.product_id
        WHERE LOWER(i.generic_name::text) = LOWER(%s)
           OR UPPER(COALESCE(i.atc_code, '')) = UPPER(%s)
           OR EXISTS (
               SELECT 1 FROM drug_identifiers di
               WHERE di.entity_type = 'ingredient'
                 AND di.entity_id = i.ingredient_id
                 AND di.identifier_type = 'ATC'
                 AND UPPER(di.identifier_value::text) = UPPER(%s)
           )
        ORDER BY ing_count ASC, p.brand_name
        LIMIT %s;
        """,
        (query, query, query, limit),
    )
    exact = cur.fetchall()
    if exact:
        return exact

    # 2. Fallback to strict fuzzy/substring match only when no exact ingredient matched
    cur.execute(
        """
        SELECT
            p.product_id,
            p.brand_name::text,
            COALESCE(p.manufacturer, 'Unknown'),
            i.generic_name::text,
            pi.strength_value,
            pi.strength_unit,
            pi.basis,
            (SELECT COUNT(*) FROM product_ingredients pi2 WHERE pi2.product_id = p.product_id) AS ing_count
        FROM ingredients i
        JOIN product_ingredients pi ON pi.ingredient_id = i.ingredient_id
        JOIN drug_products p ON p.product_id = pi.product_id
        WHERE LOWER(i.generic_name::text) LIKE LOWER(%s)
           OR similarity(LOWER(i.generic_name::text), LOWER(%s)) >= 0.55
        ORDER BY
            similarity(LOWER(i.generic_name::text), LOWER(%s)) DESC,
            ing_count ASC,
            p.brand_name
        LIMIT %s;
        """,
        (f"%{query}%", query, query, limit),
    )
    return cur.fetchall()


def lookup(query: str, allow_live_sync: bool = True) -> None:
    query = query.strip()
    if not query:
        print("Enter a medicine brand name or chemical composition.")
        return

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            brands = find_brands_by_query(cur, query)
            rev = find_brands_by_ingredient(cur, query)

    if not brands and not rev and allow_live_sync:
        try:
            synced, _ = sync_eka_search_to_db(query, verbose=False)
            if synced > 0:
                print(f"[Live Sync] Cached {synced} new brand(s) from Eka Care API into PostgreSQL.")
                lookup(query, allow_live_sync=False)
                return
        except Exception as exc:
            print(f"[Live Sync skipped] {exc}")

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            brands = find_brands_by_query(cur, query)
            rev = find_brands_by_ingredient(cur, query)

            if brands:
                print(f"\n=== BRAND -> COMPOSITION MATCHES FOR '{query}' ===")
                for pid, bname, mfr, dform, rel, score in brands:
                    print(f"\n[{pid}] {bname}  (Match: {score})")
                    print(f"  Manufacturer : {mfr} | Form: {dform} | Release: {rel}")
                    comps = get_product_composition(cur, pid, dform)
                    if comps:
                        print("  Composition  :")
                        for ing_id, generic, val, unit, basis, atc, cls in comps:
                            atc_info = f" | ATC: {atc} ({cls})" if atc else ""
                            print(f"    - {generic} ({ing_id}): {fmt_strength(val)} {unit} {basis}{atc_info}")
                    else:
                        print("  Composition  : Not linked")

            if rev:
                print(f"\n=== COMPOSITION -> INDIAN BRANDS CONTAINING '{query}' ===")
                for pid, bname, mfr, generic, val, unit, basis, ing_cnt in rev:
                    tag = "Single API" if ing_cnt == 1 else f"Combo ({ing_cnt} APIs)"
                    print(f"  - [{pid}] {bname} ({mfr}) -> {generic} {fmt_strength(val)} {unit} {basis} [{tag}]")

            if not brands and not rev:
                print(f"\nNo matches found for '{query}'.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        lookup(" ".join(sys.argv[1:]))
    else:
        print("ARPA_Pro Medicine Lookup (type 'exit' to quit)")
        while True:
            user_input = input("\nEnter medicine brand or composition: ").strip()
            if user_input.lower() in {"exit", "quit", "q"}:
                break
            lookup(user_input)