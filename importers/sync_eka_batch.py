import argparse
import json
import os
import time
from pathlib import Path
from dotenv import load_dotenv
import psycopg
from importers.eka_client import EkaCareClient, sync_eka_search_to_db

load_dotenv()

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
PROGRESS_FILE = PROJECT_DIR / "logs" / "eka_sync_progress.json"

TOP_INDIAN_MOLECULES = [
    "Pantoprazole", "Rabeprazole", "Omeprazole", "Esomeprazole", "Domperidone",
    "Paracetamol", "Ibuprofen", "Diclofenac", "Aceclofenac", "Nimesulide",
    "Amoxicillin", "Azithromycin", "Cefixime", "Ciprofloxacin", "Ofloxacin",
    "Metronidazole", "Doxycycline", "Levofloxacin", "Clindamycin", "Linezolid",
    "Metformin", "Glimepiride", "Sitagliptin", "Vildagliptin", "Dapagliflozin",
    "Atorvastatin", "Rosuvastatin", "Amlodipine", "Telmisartan", "Losartan",
    "Metoprolol", "Bisoprolol", "Clopidogrel", "Aspirin", "Furosemide",
    "Cetirizine", "Levocetirizine", "Montelukast", "Fexofenadine", "Salbutamol",
    "Budesonide", "Ondansetron", "Ranitidine", "Pregabalin", "Gabapentin",
    "Alprazolam", "Clonazepam", "Escitalopram", "Sertraline", "Levothyroxine",
]


def load_done() -> set[str]:
    if PROGRESS_FILE.exists():
        try:
            return set(json.loads(PROGRESS_FILE.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            return set()
    return set()


def save_done(done: set[str]) -> None:
    PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS_FILE.write_text(json.dumps(sorted(done), indent=2), encoding="utf-8")


def get_atc_molecules(limit: int, offset: int) -> list[str]:
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT generic_name::text
                FROM ingredients
                WHERE atc_code IS NOT NULL
                ORDER BY ingredient_id
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            return [row[0] for row in cur.fetchall()]


def run_batch(mode: str, limit: int, offset: int, per_query: int, delay: float) -> None:
    client = EkaCareClient()
    if not client.is_configured():
        raise RuntimeError("Eka Care credentials missing in .env")

    done = load_done()
    molecules = TOP_INDIAN_MOLECULES if mode == "top" else get_atc_molecules(limit, offset)
    pending = [m for m in molecules if m.lower() not in done]

    print(f"Batch mode: {mode} | Pending queries: {len(pending)} (already completed: {len(done)})")

    total_brands = 0
    total_links = 0

    try:
        for idx, mol in enumerate(pending, start=1):
            try:
                brands, links = sync_eka_search_to_db(mol, limit=per_query, client=client, verbose=False)
                total_brands += brands
                total_links += links
                done.add(mol.lower())
                print(f"[{idx}/{len(pending)}] {mol:22s} -> +{brands:3d} brands, +{links:3d} links")
            except Exception as exc:
                print(f"[{idx}/{len(pending)}] {mol:22s} -> ERROR: {exc}")
            time.sleep(delay)
    finally:
        save_done(done)
        print(f"\nCheckpoint saved. Session total: +{total_brands:,} brands, +{total_links:,} composition links.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Batch-sync Indian drug brands from Eka Care into PostgreSQL")
    parser.add_argument("--mode", choices=["top", "atc"], default="top", help="'top' = 50 common Indian molecules; 'atc' = loop through WHO ATC ingredients table")
    parser.add_argument("--limit", type=int, default=100, help="Number of ATC ingredients to process (atc mode)")
    parser.add_argument("--offset", type=int, default=0, help="Starting offset in ingredients table (atc mode)")
    parser.add_argument("--per-query", type=int, default=25, help="Max brands fetched per molecule")
    parser.add_argument("--delay", type=float, default=0.4, help="Delay in seconds between API calls")
    args = parser.parse_args()

    run_batch(args.mode, args.limit, args.offset, args.per_query, args.delay)