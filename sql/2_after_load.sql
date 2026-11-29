-- run on the riga_routing database after load_osm.py has finished

ALTER TABLE walk_edges ADD COLUMN id bigserial PRIMARY KEY;

ALTER TABLE walk_edges ADD COLUMN length_m double precision;
UPDATE walk_edges SET length_m = ST_Length(ST_Transform(geometry, 3059));

CREATE INDEX ON walk_edges USING GIST (geometry);
CREATE INDEX ON walk_nodes USING GIST (geometry);

CREATE TABLE IF NOT EXISTS study_area (name text PRIMARY KEY, geom geometry(Polygon, 4326));
INSERT INTO study_area VALUES
  ('riga_centre', ST_MakeEnvelope(24.0992, 56.94465, 24.12061, 56.95932, 4326))
ON CONFLICT (name) DO UPDATE SET geom = EXCLUDED.geom;

-- checks
-- what kinds of paths did we get 
SELECT highway, count(*) FROM walk_edges GROUP BY highway ORDER BY 2 DESC;

-- how many traffic-light nodes?
SELECT count(*) AS traffic_signals FROM walk_nodes WHERE highway = 'traffic_signals';

-- underpasses / tunnels (errors if no edge in the area has a tunnel tag - then just skip it)
SELECT count(*) AS tunnel_edges FROM walk_edges WHERE tunnel IS NOT NULL AND tunnel <> 'no';
