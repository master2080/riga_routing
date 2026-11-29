r"""
Run from the repo root:
    .venv\Scripts\python.exe scripts\4_load_gtfs.py
By default it loads the newest data\marsrutusaraksti*.zip. To load a specific file:
    .venv\Scripts\python.exe scripts\4_load_gtfs.py data\marsrutusaraksti10_2026.zip
"""
import os
import sys
import zipfile
from pathlib import Path

import psycopg

REPO = Path(__file__).resolve().parent.parent

if len(sys.argv) > 1:
    GTFS_ZIP = Path(sys.argv[1])
else:
    feeds = sorted((REPO / "data").glob("marsrutusaraksti*.zip"), key=lambda p: p.stat().st_mtime)
    if not feeds:
        sys.exit(r"No data\marsrutusaraksti*.zip found. Download the GTFS feed into the data folder first.")
    GTFS_ZIP = feeds[-1]

DB_CONN = (f"host={os.environ.get('PGHOST', 'localhost')} port={os.environ.get('PGPORT', '5433')} "
           f"dbname=riga_routing user={os.environ.get('PGUSER', 'postgres')} "
           f"password={os.environ.get('PGPASSWORD', 'postgres')}")

FILES = ["agency", "stops", "routes", "trips", "stop_times",
         "calendar", "calendar_dates", "shapes", "feed_info", "transfers"]

EMPTY_DEFAULTS = {
    "calendar": ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday",
                 "saturday", "sunday", "start_date", "end_date"],
    "calendar_dates": ["service_id", "date", "exception_type"],
}
BOM = b"\xef\xbb\xbf"


def create_text_table(conn, table, cols):
    conn.execute(f"DROP TABLE IF EXISTS gtfs.{table} CASCADE")
    col_defs = ", ".join(f'"{c}" text' for c in cols)
    conn.execute(f"CREATE TABLE gtfs.{table} ({col_defs})")


print(f"Loading {GTFS_ZIP.name}")
with zipfile.ZipFile(GTFS_ZIP) as z, psycopg.connect(DB_CONN, autocommit=True) as conn:
    names = {Path(n).name: n for n in z.namelist()}   # works even if files are in a subfolder
    conn.execute("CREATE SCHEMA IF NOT EXISTS gtfs")
    for table in FILES:
        member = names.get(f"{table}.txt")
        if member is None:
            if table in EMPTY_DEFAULTS:
                create_text_table(conn, table, EMPTY_DEFAULTS[table])
                print(f"  (no {table}.txt in feed, created empty gtfs.{table})")
            else:
                print(f"  (no {table}.txt in feed, skipped)")
            continue

        with z.open(member) as f:
            header = f.readline().decode("utf-8-sig").strip()
        cols = [c.strip().strip('"') for c in header.split(",")]
        create_text_table(conn, table, cols)
        col_sql = ", ".join(f'"{c}"' for c in cols)

        with z.open(member) as f, conn.cursor() as cur:
            with cur.copy(f"COPY gtfs.{table} ({col_sql}) FROM STDIN WITH (FORMAT csv, HEADER true)") as copy:
                first = True
                while chunk := f.read(1 << 20):
                    if first:
                        chunk = chunk.removeprefix(BOM)
                        first = False
                    copy.write(chunk)
        n = conn.execute(f"SELECT count(*) FROM gtfs.{table}").fetchone()[0]
        print(f"  gtfs.{table}: {n} rows")

print(r"Done.")
