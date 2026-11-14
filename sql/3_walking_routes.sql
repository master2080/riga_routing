-- =====================================================================
-- Step 3: speed-aware walking routes
-- Run in the riga_routing database (after load_osm.py + after_load.sql).
-- Safe to re-run: it recomputes everything.
-- =====================================================================

-- ---------- 3.1 Tunable parameters (change values here, then re-run 3.2) ----------
CREATE TABLE IF NOT EXISTS cost_params (
    name  text PRIMARY KEY,
    value double precision NOT NULL,
    note  text
);
INSERT INTO cost_params VALUES
  ('signal_wait_s',     45,  'average wait at a pedestrian traffic light (half of a ~90 s cycle)'),
  ('stairs_s_per_m',    1.5, 'extra seconds per metre of stairs, independent of walking speed')
ON CONFLICT (name) DO NOTHING;   -- keeps your edited values on re-run

-- ---------- 3.2 Fixed delay per edge (does NOT scale with walking speed) ----------
ALTER TABLE walk_edges ADD COLUMN IF NOT EXISTS fixed_delay_s double precision DEFAULT 0;

UPDATE walk_edges SET fixed_delay_s = 0;

-- Stairs: extra time proportional to the stair length
UPDATE walk_edges
SET fixed_delay_s = fixed_delay_s
                    + length_m * (SELECT value FROM cost_params WHERE name = 'stairs_s_per_m')
WHERE highway = 'steps';

-- Traffic lights: wait when you ARRIVE at a signal node (edge u -> v, v is the signal).
-- If this errors with "column n.crossing does not exist", delete the "OR n.crossing ..." part.
UPDATE walk_edges e
SET fixed_delay_s = e.fixed_delay_s
                    + (SELECT value FROM cost_params WHERE name = 'signal_wait_s')
FROM walk_nodes n
WHERE n.osmid = e.v
  AND (n.highway = 'traffic_signals' OR n.crossing = 'traffic_signals');

-- ---------- 3.3 Snap a coordinate to the nearest network node (KNN, uses the GiST index) ----------
CREATE OR REPLACE FUNCTION nearest_node(lon double precision, lat double precision)
RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT osmid
    FROM walk_nodes
    ORDER BY geometry <-> ST_SetSRID(ST_MakePoint(lon, lat), 4326)
    LIMIT 1;
$$;

-- ---------- 3.4 The route function: travel time = distance / speed + fixed delays ----------
CREATE OR REPLACE FUNCTION walk_route(
    lon1 double precision, lat1 double precision,
    lon2 double precision, lat2 double precision,
    speed_kmh double precision)
RETURNS TABLE (seq int, node bigint, edge bigint, highway text,
               length_m double precision, cost_s double precision,
               agg_cost_s double precision, geom geometry)
LANGUAGE sql STABLE AS $$
    SELECT d.seq, d.node, d.edge, e.highway, e.length_m, d.cost, d.agg_cost, e.geometry
    FROM pgr_dijkstra(
           format('SELECT id, u AS source, v AS target,
                          length_m / (%s / 3.6) + fixed_delay_s AS cost
                   FROM walk_edges', speed_kmh),
           nearest_node(lon1, lat1),
           nearest_node(lon2, lat2),
           directed := true) AS d
    LEFT JOIN walk_edges e ON e.id = d.edge
    ORDER BY d.seq;
$$;

-- =====================================================================
-- Checks
-- =====================================================================

-- A. How many edges got a delay?
SELECT count(*) FILTER (WHERE highway = 'steps')        AS stair_edges,
       count(*) FILTER (WHERE fixed_delay_s > 0)        AS edges_with_delay
FROM walk_edges;

-- B. One route at 4 km/h: Dome Square -> Freedom Monument
SELECT round(sum(length_m)::numeric)        AS distance_m,
       round((sum(cost_s) / 60)::numeric, 1) AS minutes
FROM walk_route(24.1047, 56.9490, 24.1133, 56.9515, 4.0);

-- C. Speed sweep: does the ROUTE change with speed, or only the time?
--    route_id is a fingerprint of the edges used; when it changes, the route changed.
SELECT s                                          AS speed_kmh,
       round((sum(r.cost_s) / 60)::numeric, 1)     AS minutes,
       round(sum(r.length_m)::numeric)             AS distance_m,
       left(md5(string_agg(r.edge::text, ',' ORDER BY r.seq)), 8) AS route_id
FROM generate_series(3.0, 6.0, 0.5) AS s,
     LATERAL walk_route(24.1047, 56.9490, 24.1133, 56.9515, s::double precision) AS r
GROUP BY s
ORDER BY s;

-- D. Save two routes as tables so you can look at them in QGIS
DROP TABLE IF EXISTS route_slow, route_fast;
CREATE TABLE route_slow AS SELECT * FROM walk_route(24.1047, 56.9490, 24.1133, 56.9515, 3.5);
CREATE TABLE route_fast AS SELECT * FROM walk_route(24.1047, 56.9490, 24.1133, 56.9515, 5.5);
