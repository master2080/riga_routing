-- =====================================================================
-- Step 3b: find trips where walking speed changes the ROUTE (not just the time)
-- Run in riga_routing after step3_walking_routes.sql.
-- Runs everything in ONE session (pgAdmin Query Tool is fine), because of the temp table.
-- =====================================================================

-- Fixed random seed, so everyone with the same map.osm gets the same pairs.
-- Change the number (between -1 and 1) to draw a different sample.
SELECT setseed(0.42);

-- 1. 300 random start/end pairs of network nodes (change 300 to test more or fewer)
DROP TABLE IF EXISTS pairs;
CREATE TEMP TABLE pairs AS
SELECT a.osmid AS source, b.osmid AS target
FROM (SELECT osmid, row_number() OVER () AS rn
      FROM (SELECT osmid FROM walk_nodes ORDER BY random() LIMIT 300) x) a
JOIN (SELECT osmid, row_number() OVER () AS rn
      FROM (SELECT osmid FROM walk_nodes ORDER BY random() LIMIT 300) y) b USING (rn)
WHERE a.osmid <> b.osmid;

-- 2. Route every pair at a slow and a fast speed (one pgRouting call per speed)
DROP TABLE IF EXISTS sweep;
CREATE TEMP TABLE sweep AS
SELECT s.speed,
       d.start_vid AS source,
       d.end_vid   AS target,
       max(d.agg_cost) AS total_s,
       md5(string_agg(d.edge::text, ',' ORDER BY d.path_seq)) AS route_id
FROM (VALUES (3.5::float8), (5.5::float8)) AS s(speed),
     LATERAL pgr_dijkstra(
        format('SELECT id, u AS source, v AS target,
                       length_m / (%s / 3.6) + fixed_delay_s AS cost
                FROM walk_edges', s.speed),
        'SELECT source, target FROM pairs',
        directed := true) AS d
GROUP BY s.speed, d.start_vid, d.end_vid;

-- 3. Summary: in what share of trips does the route change?
SELECT count(*)                                              AS trips,
       count(*) FILTER (WHERE slow.route_id <> fast.route_id) AS route_changed,
       round(100.0 * count(*) FILTER (WHERE slow.route_id <> fast.route_id)
             / NULLIF(count(*), 0), 1)                        AS pct_changed
FROM sweep slow
JOIN sweep fast USING (source, target)
WHERE slow.speed = 3.5 AND fast.speed = 5.5;

-- 4. The changed trips, with coordinates you can paste into walk_route(...)
SELECT round(ns.x::numeric, 5) AS lon1, round(ns.y::numeric, 5) AS lat1,
       round(nt.x::numeric, 5) AS lon2, round(nt.y::numeric, 5) AS lat2,
       round((slow.total_s / 60)::numeric, 1) AS min_at_3_5,
       round((fast.total_s / 60)::numeric, 1) AS min_at_5_5
FROM sweep slow
JOIN sweep fast USING (source, target)
JOIN walk_nodes ns ON ns.osmid = slow.source
JOIN walk_nodes nt ON nt.osmid = slow.target
WHERE slow.speed = 3.5 AND fast.speed = 5.5
  AND slow.route_id <> fast.route_id
ORDER BY slow.total_s DESC
LIMIT 10;
