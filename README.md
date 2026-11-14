# Speed-Aware Multimodal Route Planning — setup guide

Prototype for central Riga: a walking network from OpenStreetMap in PostgreSQL/PostGIS,
routed with pgRouting, where travel time = distance ÷ walking speed + fixed delays
(traffic lights, stairs). Timetables (GTFS) and transit routing come next.

These instructions are for **Windows**. Every command is run from the **repo root**
(the `riga_routing` folder), not from `scripts\`.

---

## 1. Install the software

| What                          | Version                 | Where to get it                                                                                                                                                                                  | Notes                                                                                                                                                                             |
| ----------------------------- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **PostgreSQL**          | 18                      | https://www.postgresql.org/download/windows/ (EDB installer)                                                                                                                                     | Remember the password you set for the `postgres` user. Keep port **5432**. Leave **pgAdmin 4** and **Stack Builder** ticked — both come with this installer. |
| **PostGIS + pgRouting** | PostGIS 3.x for PG 18   | Stack Builder (starts after the PostgreSQL installer, or Start menu → *Application Stack Builder*) → choose *PostgreSQL 18 on port 5432* → **Spatial Extensions** → PostGIS bundle | The PostGIS bundle **includes pgRouting**. Say yes to the questions about setting environment variables.                                                                    |
| **pgAdmin 4**           | latest                  | Installed with PostgreSQL (or https://www.pgadmin.org/download/)                                                                                                                                 | Used to run the `.sql` files.                                                                                                                                                   |
| **Python**              | 3.11 – 3.13            | https://www.python.org/downloads/windows/                                                                                                                                                        | Tick **"Add python.exe to PATH"** during install.                                                                                                                           |
| **QGIS**                | LTR (long-term release) | https://qgis.org/download/                                                                                                                                                                       | For looking at the network and routes on a map.                                                                                                                                   |
| **Git**                 | latest                  | https://git-scm.com/download/win                                                                                                                                                                 | To clone the repo.                                                                                                                                                                |

Check in a new terminal (cmd):

```
python --version
git --version
```

---

## 2. Get the project

```
git clone <repo-url> riga_routing
cd riga_routing
```

Repo layout:

```
riga_routing/
├─ data/
│  └─ map.osm                         OSM export of the study area (committed, so everyone uses the same map)
├─ scripts/
│  └─ 1_load_osm.py                   loads map.osm into the database
├─ sql/
│  ├─ 2_after_load.sql                ids, lengths, indexes, study area
│  ├─ 3_walking_routes.sql            delays + walk_route() function
│  ├─ 3b_find_speed_sensitive_trips.sql
│  └─ 3c_compare_two_routes.sql
├─ requirements.txt
└─ README.md
```

---

## 3. Create the Python environment

A virtual environment (`.venv`) keeps this project's packages separate from anything
else installed on the computer. Skipping it can cause NumPy/SciPy version errors.

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` contains: `osmnx`, `geoalchemy2`, `psycopg[binary]`.

---

## 4. Create the database

In **pgAdmin**:

1. Left panel → *Servers* → *PostgreSQL 18* (enter your password) → right-click **Databases** → *Create* → *Database…* → name: `riga_routing` → *Save*.
2. Click on `riga_routing`, then **Tools → Query Tool**.
   ⚠ Make sure the Query Tool tab title says `riga_routing`, not `postgres` — otherwise everything gets created in the wrong database.
3. Run:

```sql
CREATE EXTENSION postgis;
CREATE EXTENSION pgrouting;
SELECT postgis_full_version(), pgr_version();
```

The last line should return two version strings. If `CREATE EXTENSION pgrouting` fails, pgRouting is not installed — rerun Stack Builder and install the PostGIS bundle.

---

## 5. Build the walking network

### 5.1 Load the OSM data (via Python)

The script reads the database password from the `PGPASSWORD` environment variable,
so no passwords are stored in the repo. Make changes to the "PG_" variables in the script to match your database connection(you can see this information by right clicking your postgres 18 connection in pgadmin->properties->connection tab)

```
.venv\Scripts\python.exe scripts\1_load_osm.py
```

Expected output: `Loaded N nodes and M edges`

Re-running the script is safe: it replaces the tables. After a re-run, run the SQL files again from 5.2.

### 5.2 Run the SQL files (via pgAdmin)

For each file, in a Query Tool on `riga_routing`: **folder icon (Open File)** → choose the file → **Execute script (F5)**.

Tip: pgAdmin only shows the result of the *last* query in a file. To see a particular
check, select its text and press F5(or black triangle) to run just that part.

| Order | File                                      | What it does                                                                                                                                     | What to check                                                                                                                              |
| ----- | ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ |
| 1     | `sql/2_after_load.sql`                  | Adds edge `id`, `length_m` (metres, EPSG:3059), spatial indexes, and the `study_area` box                                                  | Path types include `footway`, `steps`; traffic signal count > 0. The tunnel check may error if no tunnels are tagged — ignore it.     |
| 2     | `sql/3_walking_routes.sql`              | Creates `cost_params` (45 s per traffic light, 1.5 s per metre of stairs), `fixed_delay_s` per edge, `nearest_node()` and `walk_route()` | Check B returns a distance and minutes.                                                                                                    |
| 3     | `sql/3b_find_speed_sensitive_trips.sql` | Routes 300 random trips at 3.5 and 5.5 km/h and counts how often the **route** changes                                                     | Summary row, e.g. `291 trips, 50 changed, 17.2 %`. Uses a fixed random seed, so with the same `map.osm` everyone gets the same sample. |
| 4     | `sql/3c_compare_two_routes.sql`         | Saves one trip at both speeds as `route_slow` / `route_fast`, a `signals` layer, and a 3.0–6.0 km/h sweep                                 | Find the speed where `route_id` changes.                                                                                                 |

If `3_walking_routes.sql` errors with `column n.crossing does not exist`, delete the
`OR n.crossing = 'traffic_signals'` part in it (and in `3c`) and run it again. The sample dataset does not have this issue, however.

### 5.3 Example results (from our map.osm)

Output of `3b` (top of the list of trips whose route changes with speed):

```
lon1      lat1      lon2      lat2      min_at_3_5  min_at_5_5
24.10016  56.96139  24.11692  56.94743  39.7        26.3
24.11174  56.95493  24.11703  56.94320  37.0        24.0
24.11486  56.94593  24.09947  56.95784  33.8        22.3
...
```

To look at one of them, put its four coordinates into the three places marked `<<<`
in `sql/3c_compare_two_routes.sql`:

```sql
CREATE TABLE route_slow AS SELECT * FROM walk_route(24.10016, 56.96139, 24.11692, 56.94743, 3.5);
CREATE TABLE route_fast AS SELECT * FROM walk_route(24.10016, 56.96139, 24.11692, 56.94743, 5.5);
```

For this trip the sweep gives:

| Speed       | Route | Distance | Fixed delays                   |
| ----------- | ----- | -------- | ------------------------------ |
| ≤ 5.2 km/h | A     | 2139 m   | ≈ 180 s (≈ 4 traffic lights) |
| ≥ 5.3 km/h | B     | 2205 m   | ≈ 135 s (≈ 3 traffic lights) |

Switch point: 66 m extra ÷ 45 s saved = 1.47 m/s = **5.28 km/h**. Slower walkers take
the shorter route and wait at the extra light; faster walkers take a 66 m detour to skip it.

---

## 6. View the results in QGIS

1. **Browser panel** (View → Panels → Browser) → right-click **PostgreSQL** → *New Connection*:
   name `riga_routing`, host `localhost`, port `5432`, database `riga_routing`, user `postgres` + password → *Test Connection* → *OK*.
2. Basemap: Browser → **XYZ Tiles → OpenStreetMap**. If missing: right-click *XYZ Tiles* → *New Connection*, URL `https://tile.openstreetmap.org/{z}/{x}/{y}.png`.
3. Browser → PostgreSQL → riga_routing → **public** → double-click `walk_edges`, `route_slow`, `route_fast`, `signals`.
   New tables don't appear? Right-click the connection → **Refresh**.
4. In the **Layers** panel, drag the basemap to the bottom. Double-click a layer → *Symbology* to set colours
   (e.g. slow = red, fast = blue, width 1.5 mm; signals = large yellow dots).

---

## 7. Troubleshooting

| Problem                                                                   | Fix                                                                                                                                                                 |
| ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `A module that was compiled using NumPy 1.x cannot be run in NumPy 2.x` | You are not using the virtual environment. Run scripts with `.venv\Scripts\python.exe`, not `python`.                                                           |
| `FileNotFoundError: ... map.osm`                                        | Run from the repo root, and check the file is at `data\map.osm` (`dir data`). Windows may hide extensions — the file must be `map.osm`, not `map.osm.xml`. |
| `password authentication failed`                                        | `PGPASSWORD` not set in this terminal, or wrong password. Run `set PGPASSWORD=...` again.                                                                       |
| `relation "walk_edges" does not exist` in pgAdmin                       | The Query Tool is connected to the wrong database — open it on `riga_routing`.                                                                                   |
| `function pgr_dijkstra does not exist`                                  | `CREATE EXTENSION pgrouting;` was not run in `riga_routing`.                                                                                                    |
| `.venv\Scripts\activate` is blocked in PowerShell                       | Not needed — use the full `.venv\Scripts\python.exe` path, or run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.                                  |
| QGIS shows no new tables                                                  | Right-click the connection → Refresh.                                                                                                                              |

---

## Known limitations (for the report)

- A traffic-light wait is added whenever a route passes through a signal node, even when walking
  straight along the sidewalk without crossing. Some "avoided lights" are therefore not real waits.
- Delay values (45 s per light, 1.5 s/m for stairs) are assumptions, stored in the `cost_params` table.
- Study area: OSM export box 24.0992–24.1206 E, 56.94465–56.95932 N. Streets that cross the edge are
  included up to their end, so some nodes lie slightly outside the box.
