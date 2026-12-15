r"""
RAPTOR transit routing + walking at the user's speed.
round 1 = 1 tram/bus, round 2 = 1 change, round 3 = 2 changes ...
walking uses our walk graph: length / speed + delays (lights, stairs)

test (from repo root, PGPORT / PGPASSWORD set):
    .venv\Scripts\python.exe raptor.py
"""
import datetime as dt
import math
from collections import defaultdict
from dataclasses import dataclass, field

INF = math.inf
ROUTE_TYPES = {0: "Tram", 3: "Bus", 11: "Trolleybus", 800: "Trolleybus"}


# timetable
@dataclass
class Pattern:
    """trips of one line with the same stops in the same order"""
    line: str                                   # "Tram 6"
    stops: list                                 # stop ids in order
    trips: list = field(default_factory=list)   # per trip: [(arr_s, dep_s), ...] one per stop


@dataclass
class Timetable:
    patterns: list            # list of Pattern
    stop_patterns: dict       # stop_id -> [(pattern idx, position), ...]
    stops: dict               # stop_id -> (name, lat, lon, node)


def load_timetable(conn, day, t_from, t_to):
    """trips running on `day` between t_from and t_to (seconds)"""
    stops = {sid: (name, lat, lon, node) for sid, name, lat, lon, node in conn.execute(
        "SELECT stop_id, stop_name, ST_Y(geom), ST_X(geom), node_id FROM stop_access").fetchall()}

    rows = conn.execute("""
        SELECT st.trip_id, st.stop_id, st.arr_s, st.dep_s, r.route_type, r.route_short_name
        FROM gtfs.stop_times st
        JOIN gtfs.trips t  ON t.trip_id = st.trip_id
        JOIN gtfs.routes r ON r.route_id = t.route_id
        JOIN stop_access sa ON sa.stop_id = st.stop_id          -- stops in our area
        WHERE t.service_id IN (SELECT services_on(%s))          -- trips running that day
          AND st.dep_s BETWEEN %s AND %s
        ORDER BY st.trip_id, st.seq""", (day, t_from, t_to)).fetchall()

    # trip -> stops + times
    trips = defaultdict(lambda: {"line": None, "stops": [], "times": []})
    for trip_id, stop_id, arr, dep, rtype, name in rows:
        t = trips[trip_id]
        t["line"] = f"{ROUTE_TYPES.get(int(rtype), 'Line')} {name}"
        t["stops"].append(stop_id)
        t["times"].append((arr if arr is not None else dep, dep))

    # same line + same stops = one pattern
    patterns, index = [], {}
    for t in trips.values():
        if len(t["stops"]) < 2:                 # only 1 stop in the area, useless
            continue
        key = (t["line"], tuple(t["stops"]))
        if key not in index:
            index[key] = len(patterns)
            patterns.append(Pattern(t["line"], t["stops"]))
        patterns[index[key]].trips.append(t["times"])

    stop_patterns = defaultdict(list)
    for p_idx, p in enumerate(patterns):
        p.trips.sort(key=lambda times: times[0][1])          # earliest first
        for pos, stop_id in enumerate(p.stops):
            stop_patterns[stop_id].append((p_idx, pos))
    return Timetable(patterns, dict(stop_patterns), stops)


# walking times (from the db)
def _walk_cost_sql(speed_kmh):
    """same cost as walk_route()"""
    return (f"SELECT id, u AS source, v AS target, "
            f"length_m / ({float(speed_kmh)} / 3.6) + fixed_delay_s AS cost FROM walk_edges")


def _nodes_to_stops(tt):
    """node -> stops on it (can be more than 1)"""
    out = defaultdict(list)
    for sid, (_, _, _, node) in tt.stops.items():
        out[node].append(sid)
    return out


def walk_from_point(conn, tt, lat, lon, speed_kmh, max_s):
    """seconds from a point to each stop (max max_s)"""
    node_stops = _nodes_to_stops(tt)
    rows = conn.execute("SELECT end_vid, agg_cost FROM pgr_dijkstraCost(%s, nearest_node(%s, %s), %s::bigint[], true)",
                        (_walk_cost_sql(speed_kmh), lon, lat, list(node_stops))).fetchall()
    start = conn.execute("SELECT nearest_node(%s, %s)", (lon, lat)).fetchone()[0]
    costs = {node: c for node, c in rows}
    costs.setdefault(start, 0.0)                 # stop on the start node = 0 s
    return {sid: c for node, c in costs.items() if c <= max_s for sid in node_stops.get(node, [])}


def walk_to_point(conn, tt, lat, lon, speed_kmh, max_s):
    """seconds from each stop to a point (graph is directed so separate query)"""
    node_stops = _nodes_to_stops(tt)
    rows = conn.execute("SELECT start_vid, agg_cost FROM pgr_dijkstraCost(%s, %s::bigint[], nearest_node(%s, %s), true)",
                        (_walk_cost_sql(speed_kmh), list(node_stops), lon, lat)).fetchall()
    end = conn.execute("SELECT nearest_node(%s, %s)", (lon, lat)).fetchone()[0]
    costs = {node: c for node, c in rows}
    costs.setdefault(end, 0.0)
    return {sid: c for node, c in costs.items() if c <= max_s for sid in node_stops.get(node, [])}


def transfer_walks(conn, tt, speed_kmh, max_dist_m=400):
    """walk times between stops < max_dist_m apart, for changing lines"""
    rows = conn.execute("""
        SELECT start_vid, end_vid, agg_cost FROM pgr_dijkstraCost(%s,
            format('SELECT DISTINCT a.node_id AS source, b.node_id AS target
                    FROM stop_access a JOIN stop_access b
                      ON a.node_id <> b.node_id
                     AND ST_DWithin(a.geom::geography, b.geom::geography, %%s)', %s::float8),
            true)""", (_walk_cost_sql(speed_kmh), max_dist_m)).fetchall()
    node_stops = _nodes_to_stops(tt)
    out = defaultdict(list)
    for a, b, cost in rows:
        for sa in node_stops.get(a, []):
            for sb in node_stops.get(b, []):
                out[sa].append((sb, cost))
    for stops in node_stops.values():        # same node (e.g. both sides of the street) = 0 s
        for sa in stops:
            out[sa] += [(sb, 0.0) for sb in stops if sb != sa]
    return dict(out)


# raptor
def raptor(tt, access, egress, transfers, t0, direct_walk_s=INF, max_rounds=4):
    """
    access    {stop: walk s from start}
    egress    {stop: walk s to destination}
    transfers {stop: [(other stop, walk s)]}
    t0        departure, seconds after midnight
    returns journeys sorted by arrival (more vehicles only kept if it's faster)
    """
    best = defaultdict(lambda: INF)              # best arrival so far, any round
    arr = [defaultdict(lambda: INF)]             # arr[k][stop] = best arrival with k vehicles
    how = [{}]                                   # how we got there, for rebuilding

    for stop, w in access.items():               # round 0 = walk to nearby stops
        arr[0][stop] = best[stop] = t0 + w
        how[0][stop] = ("walk", None, t0, t0 + w)
    marked = set(access)

    for k in range(1, max_rounds + 1):
        arr.append(defaultdict(lambda: INF, arr[k - 1]))   # copy last round
        how.append({})

        # lines passing a stop that got better last round
        queue = {}
        for stop in marked:
            for p_idx, pos in tt.stop_patterns.get(stop, []):
                queue[p_idx] = min(pos, queue.get(p_idx, pos))
        marked = set()

        # ride each line from there to the end
        for p_idx, start_pos in queue.items():
            p = tt.patterns[p_idx]
            trip, board_pos = None, None
            for pos in range(start_pos, len(p.stops)):
                stop = p.stops[pos]
                # in a vehicle and faster than before?
                if trip is not None and trip[pos][0] < best[stop]:
                    arr[k][stop] = best[stop] = trip[pos][0]
                    how[k][stop] = ("ride", p_idx, trip, board_pos, pos)
                    marked.add(stop)
                # can we catch an earlier one here?
                ready = arr[k - 1][stop]
                if ready < INF and (trip is None or ready <= trip[pos][1]):
                    earlier = min((t for t in p.trips if t[pos][1] >= ready),
                                  key=lambda t: t[pos][1], default=None)
                    if earlier is not None and earlier is not trip:
                        trip, board_pos = earlier, pos

        # walk to nearby stops (changing lines)
        for stop in list(marked):
            for other, w in transfers.get(stop, []):
                if arr[k][stop] + w < best[other]:
                    arr[k][other] = best[other] = arr[k][stop] + w
                    how[k][other] = ("walk", stop, arr[k][stop], arr[k][stop] + w)
                    marked.add(other)
        if not marked:
            break

    # for each k: best stop to get off and walk to the destination
    journeys, best_so_far = [], direct_walk_s + t0
    for k in range(1, len(arr)):
        candidates = [(arr[k][s] + w, s) for s, w in egress.items() if arr[k][s] < INF]
        if not candidates:
            continue
        arrival, last_stop = min(candidates)
        if arrival < best_so_far:
            best_so_far = arrival
            journeys.append(_rebuild(tt, how, arr, k, last_stop, egress[last_stop], arrival))
    return sorted(journeys, key=lambda j: j["arrival"])


def _rebuild(tt, how, arr, k, stop, egress_s, arrival):
    """go back through `how` from the last stop, then reverse"""
    legs = [{"type": "walk", "from": stop, "to": None, "dep": arrival - egress_s, "arr": arrival}]
    while True:
        while stop not in how[k]:                # came from an earlier round
            k -= 1
        kind, *info = how[k][stop]
        if kind == "walk":
            from_stop, dep, arr_t = info
            legs.append({"type": "walk", "from": from_stop, "to": stop, "dep": dep, "arr": arr_t})
            if from_stop is None:                # walk from start, done
                break
            stop = from_stop                     # transfer walk, same round
        else:
            p_idx, trip, board_pos, alight_pos = info
            p = tt.patterns[p_idx]
            legs.append({"type": "ride", "line": p.line, "stops": p.stops[board_pos:alight_pos + 1],
                         "from": p.stops[board_pos], "to": stop,
                         "dep": trip[board_pos][1], "arr": trip[alight_pos][0]})
            stop, k = p.stops[board_pos], k - 1
    legs.reverse()
    rides = sum(leg["type"] == "ride" for leg in legs)
    return {"arrival": arrival, "vehicles": rides, "legs": legs}


# everything in one call
def plan(conn, tt, start, end, speed_kmh, t0, transfers=None, max_walk_s=15 * 60):
    """start, end = (lat, lon). returns (walk only seconds, journeys)"""
    (lat1, lon1), (lat2, lon2) = start, end
    access = walk_from_point(conn, tt, lat1, lon1, speed_kmh, max_walk_s)
    egress = walk_to_point(conn, tt, lat2, lon2, speed_kmh, max_walk_s)
    if transfers is None:
        transfers = transfer_walks(conn, tt, speed_kmh)
    direct = conn.execute("SELECT sum(cost_s) FROM walk_route(%s, %s, %s, %s, %s)",
                          (lon1, lat1, lon2, lat2, speed_kmh)).fetchone()[0] or INF
    return direct, raptor(tt, access, egress, transfers, t0, direct)


def hhmm(seconds):
    s = int(round(seconds))
    return f"{s // 3600 % 24:02d}:{s // 60 % 60:02d}"


def describe(tt, journey):
    """journey -> lines of text"""
    name = lambda sid: tt.stops[sid][0] if sid else None
    out = []
    for leg in journey["legs"]:
        mins = (leg["arr"] - leg["dep"]) / 60
        if leg["type"] == "ride":
            out.append(f"{hhmm(leg['dep'])}  {leg['line']} from {name(leg['from'])} to {name(leg['to'])} "
                       f"({len(leg['stops']) - 1} stops, arrive {hhmm(leg['arr'])})")
        else:
            a, b = name(leg["from"]) or "start", name(leg["to"]) or "destination"
            out.append(f"{hhmm(leg['dep'])}  walk {mins:.0f} min from {a} to {b}")
    return out


# test
if __name__ == "__main__":
    import os
    import time
    import psycopg

    conn = psycopg.connect(f"host={os.environ.get('PGHOST', 'localhost')} port={os.environ.get('PGPORT', '5433')} "
                           f"dbname=riga_routing user={os.environ.get('PGUSER', 'postgres')} "
                           f"password={os.environ.get('PGPASSWORD', 'postgres')}", autocommit=True)
    START, END = (56.96139, 24.10016), (56.94743, 24.11692)       # example trip from the app
    t0 = 8 * 3600                                                  # 08:00

    clock = time.time()
    tt = load_timetable(conn, dt.date.today(), t0, t0 + 2 * 3600)
    print(f"timetable: {len(tt.stops)} stops, {len(tt.patterns)} patterns, "
          f"{sum(len(p.trips) for p in tt.patterns)} trips  ({time.time() - clock:.1f} s)")

    for speed in (3.5, 5.5):
        clock = time.time()
        direct, journeys = plan(conn, tt, START, END, speed, t0)
        print(f"\n=== {speed} km/h, leave 08:00 === ({time.time() - clock:.1f} s)")
        print(f"walking only: arrive {hhmm(t0 + direct)}")
        for j in journeys:
            print(f"-- arrive {hhmm(j['arrival'])} with {j['vehicles']} vehicle(s)")
            for line in describe(tt, j):
                print("   " + line)
