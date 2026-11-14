r"""
Step 1: load the OpenStreetMap export (data/map.osm) into PostGIS as a walking network.
Creates tables walk_nodes and walk_edges in the riga_routing database.

Run from the repo root:
    .venv\Scripts\python.exe scripts\1_load_osm.py
The database password is read from the PGPASSWORD environment variable.
"""
import os
from pathlib import Path

import osmnx as ox
from sqlalchemy import create_engine, text

REPO = Path(__file__).resolve().parent.parent
OSM_FILE = REPO / "data" / "map.osm"

PG_USER = os.environ.get("PGUSER", "postgres")
PG_PASSWORD = os.environ.get("PGPASSWORD", "postgres")
PG_HOST = os.environ.get("PGHOST", "localhost")
PG_PORT = os.environ.get("PGPORT", "5432")
DB_URL = f"postgresql+psycopg://{PG_USER}:{PG_PASSWORD}@{PG_HOST}:{PG_PORT}/riga_routing"

# Keep the tags we need for stairs, crossings, signals
ox.settings.useful_tags_way += ["footway", "foot", "crossing", "layer", "indoor", "incline"]
ox.settings.useful_tags_node += ["crossing", "crossing:signals", "barrier"]

# bidirectional=True: pedestrians ignore one-way streets
# simplify=False: keep every node, so traffic-signal nodes are not merged away
G = ox.graph_from_xml(OSM_FILE, bidirectional=True, simplify=False, retain_all=True)
nodes, edges = ox.graph_to_gdfs(G)

# The file also contains buildings, rail, etc. -- keep only walkable highways
NOT_WALKABLE = {"motorway", "motorway_link", "trunk", "trunk_link",
                "construction", "proposed", "raceway", "bus_guideway"}
edges = edges[edges["highway"].notna() & ~edges["highway"].isin(NOT_WALKABLE)]
if "foot" in edges.columns:
    edges = edges[edges["foot"] != "no"]

# Keep only nodes that are still used by some edge
edges = edges.reset_index()                          # u, v, key become columns
used = set(edges["u"]) | set(edges["v"])
nodes = nodes[nodes.index.isin(used)].reset_index()  # osmid becomes a column

engine = create_engine(DB_URL)
# Re-running is safe: drop the old tables and anything built on them (e.g. the signals view)
with engine.begin() as conn:
    conn.execute(text("DROP TABLE IF EXISTS walk_edges, walk_nodes CASCADE"))
nodes.to_postgis("walk_nodes", engine, if_exists="replace", index=False)
edges.to_postgis("walk_edges", engine, if_exists="replace", index=False)
print(f"Loaded {len(nodes)} nodes and {len(edges)} edges")
