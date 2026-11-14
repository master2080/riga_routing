-- Run in the riga_routing database AFTER load_osm.py has finished.

-- 1. Give every edge an integer id (pgRouting needs one)
ALTER TABLE walk_edges ADD COLUMN id bigserial PRIMARY KEY;

-- 2. Edge length in metres, using the Latvian metric projection (EPSG:3059)
ALTER TABLE walk_edges ADD COLUMN length_m double precision;
UPDATE walk_edges SET length_m = ST_Length(ST_Transform(geometry, 3059));

-- 3. Spatial indexes (for "nearest node" / "nearest stop" queries later)
CREATE INDEX ON walk_edges USING GIST (geometry);
CREATE INDEX ON walk_nodes USING GIST (geometry);

-- 4. Store the study area once, so every later script uses the same box
CREATE TABLE IF NOT EXISTS study_area (name text PRIMARY KEY, geom geometry(Polygon, 4326));
INSERT INTO study_area VALUES
  ('riga_centre', ST_MakeEnvelope(24.0992, 56.94465, 24.12061, 56.95932, 4326))
ON CONFLICT (name) DO UPDATE SET geom = EXCLUDED.geom;

-- ===== Checks =====
-- What kinds of paths did we get? Look for 'steps' (stairs) in the list.
SELECT highway, count(*) FROM walk_edges GROUP BY highway ORDER BY 2 DESC;

-- How many traffic-light nodes?
SELECT count(*) AS traffic_signals FROM walk_nodes WHERE highway = 'traffic_signals';

-- Underpasses / tunnels (errors if no edge in the area has a tunnel tag -- then just skip it)
SELECT count(*) AS tunnel_edges FROM walk_edges WHERE tunnel IS NOT NULL AND tunnel <> 'no';
