import os
from pathlib import Path
import psycopg

PROJECT_DIR = Path(__file__).resolve().parent
DB_DIR = PROJECT_DIR / "database"
SCHEMA_PATH = DB_DIR / "schema.sql"
# All schema files, in dependency order. Every file is safe to re-run.
SCHEMA_FILES = [
    DB_DIR / "schema.sql",
    DB_DIR / "atc_schema.sql",
    DB_DIR / "02_clinical_metadata.sql",
    DB_DIR / "03_ddi_evidence_and_mechanisms.sql",
    DB_DIR / "04_molecular_targets_and_pathways.sql",
    DB_DIR / "05_organ_toxicity_and_clinical_registries.sql",
    DB_DIR / "06_fuzzy_matching.sql",
]
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")


def initialize_database(
    conninfo: str = DEFAULT_DB_URL,
    schema_files: list[Path] = SCHEMA_FILES,
) -> list[str]:
    for path in schema_files:
        if not path.exists():
            raise FileNotFoundError(f"Schema file not found at {path}")

    with psycopg.connect(conninfo, autocommit=True) as conn:
        with conn.cursor() as cur:
            for path in schema_files:
                sql = path.read_text(encoding="utf-8")
                if not sql.strip():
                    raise ValueError(f"Schema file at {path} is empty.")
                # Full SQL script; files manage their own BEGIN/COMMIT where needed
                cur.execute(sql)
                print(f"applied {path.name}")

            cur.execute("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_type = 'BASE TABLE'
                ORDER BY table_name
            """)
            return [row[0] for row in cur.fetchall()]


if __name__ == "__main__":
    try:
        tables = initialize_database()
        print(f"ARPA PostgreSQL database initialized ({DEFAULT_DB_URL})")
        print("\nTables available:")
        for table in tables:
            print(f"- {table}")
    except psycopg.OperationalError as exc:
        print("Could not connect to PostgreSQL.")
        print("Make sure the service is running (`brew services start postgresql@17`)")
        print("and the database exists (`createdb arpa_pro`).")
        print(f"\nDetails: {exc}")