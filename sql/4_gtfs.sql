
-- timetable (GTFS) data
-- run in riga_routing AFTER scripts\4_load_gtfs.py. 

-- stops: coordinates -> geometry + spatial index 
ALTER TABLE gtfs.stops ADD COLUMN IF NOT EXISTS geom geometry(Point, 4326);
UPDATE gtfs.stops
SET geom = ST_SetSRID(ST_MakePoint(stop_lon::double precision, stop_lat::double precision), 4326);
CREATE INDEX IF NOT EXISTS stops_geom_idx ON gtfs.stops USING GIST (geom);
CREATE INDEX IF NOT EXISTS stops_id_idx   ON gtfs.stops (stop_id);

-- stop times: "HH:MM:SS" -> seconds after midnight 
-- GTFS allows hours >= 24 (e.g. 25:05:00 = 01:05 next morning), so we store seconds, not time
CREATE OR REPLACE FUNCTION gtfs_secs(t text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN nullif(trim(t), '') IS NULL THEN NULL
                ELSE split_part(trim(t), ':', 1)::int * 3600
                   + split_part(trim(t), ':', 2)::int * 60
                   + split_part(trim(t), ':', 3)::int END;
$$;

ALTER TABLE gtfs.stop_times ADD COLUMN IF NOT EXISTS arr_s int,
                            ADD COLUMN IF NOT EXISTS dep_s int,
                            ADD COLUMN IF NOT EXISTS seq   int;
UPDATE gtfs.stop_times
SET arr_s = gtfs_secs(arrival_time),
    dep_s = coalesce(gtfs_secs(departure_time), gtfs_secs(arrival_time)),
    seq   = stop_sequence::int;
CREATE INDEX IF NOT EXISTS st_trip_idx ON gtfs.stop_times (trip_id, seq);
CREATE INDEX IF NOT EXISTS st_stop_idx ON gtfs.stop_times (stop_id, dep_s);
CREATE INDEX IF NOT EXISTS trips_id_idx ON gtfs.trips (trip_id);

-- service calendar: text -> dates, plus a validity period 
ALTER TABLE gtfs.calendar ADD COLUMN IF NOT EXISTS valid daterange;
UPDATE gtfs.calendar
SET valid = daterange(to_date(start_date, 'YYYYMMDD'), to_date(end_date, 'YYYYMMDD'), '[]');

-- which service_ids run on a given date (weekday pattern + exceptions in calendar_dates)
CREATE OR REPLACE FUNCTION services_on(d date) RETURNS SETOF text
LANGUAGE sql STABLE AS $$
    SELECT c.service_id FROM gtfs.calendar c
    WHERE c.valid @> d
      AND CASE extract(isodow FROM d)
            WHEN 1 THEN c.monday   WHEN 2 THEN c.tuesday WHEN 3 THEN c.wednesday
            WHEN 4 THEN c.thursday WHEN 5 THEN c.friday  WHEN 6 THEN c.saturday
            ELSE c.sunday END = '1'
      AND NOT EXISTS (SELECT 1 FROM gtfs.calendar_dates x
                      WHERE x.service_id = c.service_id
                        AND x.date = to_char(d, 'YYYYMMDD') AND x.exception_type = '2')
    UNION
    SELECT x.service_id FROM gtfs.calendar_dates x
    WHERE x.date = to_char(d, 'YYYYMMDD') AND x.exception_type = '1';
$$;

-- link stops to the walking network 
-- stops inside the study area + 300 m margin, each snapped to its nearest walking node (KNN).
DROP TABLE IF EXISTS stop_access;
CREATE TABLE stop_access AS
SELECT s.stop_id, s.stop_name, n.osmid AS node_id,
       round(ST_Distance(s.geom::geography, n.geometry::geography)::numeric, 1) AS snap_dist_m,
       s.geom
FROM gtfs.stops s
JOIN study_area a ON a.name = 'riga_centre'
                 AND ST_DWithin(s.geom::geography, a.geom::geography, 300)
CROSS JOIN LATERAL (
    SELECT osmid, geometry FROM walk_nodes
    ORDER BY walk_nodes.geometry <-> s.geom
    LIMIT 1) n;
ALTER TABLE stop_access ADD PRIMARY KEY (stop_id);

-- drop stops that are too far from any walking node to be usable (usually stops in the
-- 300 m margin where the OSM export has no streets).
DELETE FROM stop_access WHERE snap_dist_m > 100;


-- various checks/tests


-- a. feed size
SELECT (SELECT count(*) FROM gtfs.stops)      AS stops,
       (SELECT count(*) FROM gtfs.routes)     AS routes,
       (SELECT count(*) FROM gtfs.trips)      AS trips,
       (SELECT count(*) FROM gtfs.stop_times) AS stop_times;

-- b. which dates does the feed cover?
SELECT least((SELECT min(lower(valid)) FROM gtfs.calendar),
             (SELECT min(to_date(date, 'YYYYMMDD')) FROM gtfs.calendar_dates))  AS feed_from,
       greatest((SELECT max(upper(valid) - 1) FROM gtfs.calendar),
                (SELECT max(to_date(date, 'YYYYMMDD')) FROM gtfs.calendar_dates)) AS feed_to;

-- c. stops in the area and how far they are from the walking network
SELECT count(*) AS stops_in_area,
       round(avg(snap_dist_m), 1) AS avg_snap_m,
       max(snap_dist_m)           AS max_snap_m
FROM stop_access;

-- d. lines serving your the, by type (0 = tram, 3 = bus, 11 or 800 = trolleybus)
SELECT r.route_type, count(DISTINCT r.route_id) AS lines,
       string_agg(DISTINCT r.route_short_name, ', ') AS line_numbers
FROM stop_access sa
JOIN gtfs.stop_times st ON st.stop_id = sa.stop_id
JOIN gtfs.trips t       ON t.trip_id = st.trip_id
JOIN gtfs.routes r      ON r.route_id = t.route_id
GROUP BY r.route_type ORDER BY r.route_type;

-- e. departures between 08:00 and 09:00 from stops in the area, on one test day
WITH d AS (
    SELECT CASE WHEN EXISTS (SELECT 1 FROM services_on(current_date))
                THEN current_date
                ELSE (SELECT min(lower(valid)) FROM gtfs.calendar) END AS day
)
SELECT d.day AS test_day, count(*) AS departures_08_09
FROM d
JOIN gtfs.trips t       ON t.service_id IN (SELECT services_on(d.day))
JOIN gtfs.stop_times st ON st.trip_id = t.trip_id
JOIN stop_access sa     ON sa.stop_id = st.stop_id
WHERE st.dep_s BETWEEN 8 * 3600 AND 9 * 3600
GROUP BY d.day;
