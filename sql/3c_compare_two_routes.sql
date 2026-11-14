-- =====================================================================
-- Step 3c: compare one trip at a slow and a fast walking speed
-- Paste the coordinates of a trip from the 3b output into the three places marked <<<
-- Example trip below: speed changes the route at ~5.28 km/h
-- =====================================================================

-- 1. Save the slow and fast route as tables (for QGIS)
DROP TABLE IF EXISTS route_slow, route_fast;
CREATE TABLE route_slow AS SELECT * FROM walk_route(24.10016, 56.96139, 24.11692, 56.94743, 3.5);  -- <<<
CREATE TABLE route_fast AS SELECT * FROM walk_route(24.10016, 56.96139, 24.11692, 56.94743, 5.5);  -- <<<

-- 2. Give QGIS a geometry type and an id column, so the layers load cleanly
ALTER TABLE route_slow ALTER COLUMN geom TYPE geometry(LineString, 4326) USING ST_SetSRID(geom, 4326);
ALTER TABLE route_fast ALTER COLUMN geom TYPE geometry(LineString, 4326) USING ST_SetSRID(geom, 4326);
ALTER TABLE route_slow ADD PRIMARY KEY (seq);
ALTER TABLE route_fast ADD PRIMARY KEY (seq);

-- 3. Traffic lights as their own layer
DROP VIEW IF EXISTS signals;
CREATE VIEW signals AS
SELECT osmid, geometry FROM walk_nodes
WHERE highway = 'traffic_signals' OR crossing = 'traffic_signals';

-- 4. Fine speed sweep: where route_id changes, the best route changes
SELECT s AS speed_kmh,
       round((sum(r.cost_s) / 60)::numeric, 1) AS minutes,
       round(sum(r.length_m)::numeric)        AS distance_m,
       left(md5(string_agg(r.edge::text, ',' ORDER BY r.seq)), 8) AS route_id
FROM generate_series(3.0, 6.0, 0.1) AS s,
     LATERAL walk_route(24.10016, 56.96139, 24.11692, 56.94743, s::double precision) AS r  -- <<<
GROUP BY s
ORDER BY s;
