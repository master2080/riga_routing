r"""
riga route planner, streamlit app
run from repo root (PGPORT / PGPASSWORD set in the same window):
    .venv\Scripts\python.exe -m streamlit run app.py
"""
import datetime as dt
import json
import os

import folium
import pandas as pd
import psycopg
import streamlit as st
from streamlit_folium import st_folium

import raptor

# settings
DB_CONN = (f"host={os.environ.get('PGHOST', 'localhost')} port={os.environ.get('PGPORT', '5433')} "
           f"dbname=riga_routing user={os.environ.get('PGUSER', 'postgres')} "
           f"password={os.environ.get('PGPASSWORD', 'postgres')}")

MAP_CENTRE = (56.952, 24.110)                                  # riga centre (lat, lon)
EXAMPLE_TRIP = ((56.96139, 24.10016), (56.94743, 24.11692))    # trip from README, switches at 5.3 km/h
SLOW_COLOUR, FAST_COLOUR = "#d62728", "#1f77b4"                # red, blue

st.set_page_config(page_title="Riga route planner", layout="wide")


# db
@st.cache_resource
def get_conn():
    """one connection, reused"""
    return psycopg.connect(DB_CONN, autocommit=True)


def query(sql, params=()):
    """SELECT -> dataframe"""
    conn = get_conn()
    if conn.closed:                          # reconnect if it dropped
        get_conn.clear()
        conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])


@st.cache_data
def signals():
    """traffic lights (yellow dots)"""
    return query("""SELECT ST_Y(geometry) AS lat, ST_X(geometry) AS lon FROM walk_nodes
                    WHERE highway = 'traffic_signals' OR crossing = 'traffic_signals'""")


@st.cache_data
def route(start, end, speed):
    """walking route at one speed: time, distance, lights, shape"""
    (lat1, lon1), (lat2, lon2) = start, end
    return query("""
        SELECT sum(r.cost_s)        AS total_s,
               sum(r.length_m)      AS distance_m,
               count(*) FILTER (WHERE n.highway = 'traffic_signals'
                                   OR n.crossing = 'traffic_signals') AS lights,
               left(md5(string_agg(r.edge::text, ',' ORDER BY r.seq)), 8) AS route_id,
               ST_AsGeoJSON(ST_Collect(r.geom)) AS geojson
        FROM walk_route(%s, %s, %s, %s, %s) r
        JOIN walk_edges e      ON e.id = r.edge      -- drops the last row (edge -1)
        LEFT JOIN walk_nodes n ON n.osmid = e.v      -- light at the end node, same as the cost
        """, (lon1, lat1, lon2, lat2, speed)).iloc[0].to_dict()


@st.cache_data
def sweep(start, end):
    """same trip at 3.0 - 6.0 km/h"""
    (lat1, lon1), (lat2, lon2) = start, end
    return query("""
        SELECT round(s, 1)::float8                              AS speed_kmh,
               round((sum(r.cost_s) / 60)::numeric, 1)::float8  AS minutes,
               round(sum(r.length_m))::int                      AS distance_m,
               left(md5(string_agg(r.edge::text, ',' ORDER BY r.seq)), 8) AS route_id
        FROM generate_series(3.0, 6.0, 0.1) AS s,
             LATERAL walk_route(%s, %s, %s, %s, s::float8) AS r
        GROUP BY s ORDER BY s""", (lon1, lat1, lon2, lat2))


# public transport (algorithm is in raptor.py)
@st.cache_resource
def timetable(day, t0):
    """trips from t0 to t0 + 2h, loaded once"""
    return raptor.load_timetable(get_conn(), day, t0, t0 + 2 * 3600)


@st.cache_resource
def transfers(day, t0, speed):
    """walk times between stops at this speed"""
    return raptor.transfer_walks(get_conn(), timetable(day, t0), speed)


def transit_plan(start, end, speed, day, t0):
    """(walk only seconds, best journey or None)"""
    direct, journeys = raptor.plan(get_conn(), timetable(day, t0), start, end, speed, t0,
                                   transfers(day, t0, speed))
    return direct, (journeys[0] if journeys else None)


def first_ride(journey):
    """first vehicle, e.g. 'Tram 7 at 08:10', or 'walk'"""
    ride = next((leg for leg in journey["legs"] if leg["type"] == "ride"), None) if journey else None
    return f"{ride['line']} at {raptor.hhmm(ride['dep'])}" if ride else "walk"


@st.cache_data
def transit_sweep(start, end, day, t0):
    """same trip at 3.0 - 6.0 km/h: arrival + first vehicle"""
    rows = []
    for speed in (3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0):
        direct, j = transit_plan(start, end, speed, day, t0)
        rows.append({"speed_kmh": speed,
                     "arrive": raptor.hhmm(j["arrival"] if j else t0 + direct),
                     "first vehicle": first_ride(j),
                     "walking only": raptor.hhmm(t0 + direct)})
    return pd.DataFrame(rows)


try:
    get_conn()
except psycopg.OperationalError as e:
    st.error(f"Cannot connect to the database. Did you set PGPORT and PGPASSWORD in this window?\n\n{e}")
    st.stop()

# kept between refreshes
ss = st.session_state
for name in ("start", "end", "last_click"):
    ss.setdefault(name, None)

# sidebar
with st.sidebar:
    mode = st.radio("Mode", ["Walking only", "Walk + public transport"])
    transit = mode == "Walk + public transport"
    if transit:
        day = st.date_input("Date", dt.date.today())
        dep = st.time_input("Departure time", dt.time(8, 0), step=300)
        t0 = dep.hour * 3600 + dep.minute * 60          # seconds
    st.header("Walking speeds")
    slow = st.slider("Slow walker (km/h)", 3.0, 6.0, 3.5, 0.1)
    fast = st.slider("Fast walker (km/h)", 3.0, 6.0, 5.5, 0.1)
    show_signals = st.checkbox("Show traffic lights", value=True)
    st.divider()
    if st.button("Load example trip"):
        ss.start, ss.end = EXAMPLE_TRIP
    if st.button("Clear trip"):
        ss.start = ss.end = None
    st.caption("Click the map: 1st click = start, 2nd = end, 3rd starts a new trip.")

st.title("Riga speed-aware route planner")

# map
m = folium.Map(location=MAP_CENTRE, zoom_start=15, tiles="OpenStreetMap")   # no api key needed

if show_signals:
    for lat, lon in signals().itertuples(index=False):
        folium.CircleMarker((lat, lon), radius=3, color="#b38f00", weight=1,
                            fill=True, fill_color="#ffd21f", fill_opacity=1).add_to(m)

def draw_journey(m, journey, speed, colour, width, label):
    """walk = dashed, tram/bus = solid"""
    stops = timetable(day, t0).stops                      # stop_id -> (name, lat, lon, node)
    where = lambda sid, point: point if sid is None else stops[sid][1:3]
    for leg in journey["legs"]:
        if leg["type"] == "walk":
            w = route(where(leg["from"], ss.start), where(leg["to"], ss.end), speed)
            if w["geojson"]:
                folium.GeoJson(json.loads(w["geojson"]), tooltip=f"{label} walker: walk",
                               style_function=lambda _, c=colour, wd=width: {
                                   "color": c, "weight": wd, "opacity": 0.8, "dashArray": "6 8"}).add_to(m)
        else:
            folium.PolyLine([stops[s][1:3] for s in leg["stops"]], color=colour, weight=width + 2, opacity=0.9,
                            tooltip=f"{label} walker: {leg['line']} {raptor.hhmm(leg['dep'])}").add_to(m)
            for s in (leg["from"], leg["to"]):
                folium.CircleMarker(stops[s][1:3], radius=6, color=colour, fill=True, fill_color="white",
                                    fill_opacity=1, tooltip=stops[s][0]).add_to(m)


results, transit_results = {}, {}
if ss.start and ss.end and transit:
    for label, speed, colour, width in (("Slow", slow, SLOW_COLOUR, 7), ("Fast", fast, FAST_COLOUR, 3)):
        direct, journey = transit_plan(ss.start, ss.end, speed, day, t0)
        transit_results[label] = (speed, direct, journey)
        if journey:
            draw_journey(m, journey, speed, colour, width, label)
elif ss.start and ss.end:
    # slow = wide underneath, fast = thin on top
    for label, speed, colour, width in (("Slow", slow, SLOW_COLOUR, 9), ("Fast", fast, FAST_COLOUR, 4)):
        r = route(ss.start, ss.end, speed)
        results[label] = (speed, r)
        if r["geojson"]:
            folium.GeoJson(json.loads(r["geojson"]), tooltip=f"{label} walker, {speed:.1f} km/h",
                           style_function=lambda _, c=colour, w=width: {"color": c, "weight": w, "opacity": 0.8}
                           ).add_to(m)

if ss.start:
    folium.Marker(ss.start, tooltip="Start", icon=folium.Icon(color="green")).add_to(m)
if ss.end:
    folium.Marker(ss.end, tooltip="End", icon=folium.Icon(color="black")).add_to(m)

# layout: map left, results right
col_map, col_info = st.columns([3, 2])

with col_map:
    out = st_folium(m, key="map", height=600, use_container_width=True, returned_objects=["last_clicked"])

# click = start, then end
click = (out or {}).get("last_clicked")
if click and click != ss.last_click:
    ss.last_click = click
    point = (click["lat"], click["lng"])
    if ss.start is None or ss.end is not None:
        ss.start, ss.end = point, None
    else:
        ss.end = point
    st.rerun()

with col_info:
    if not results and not transit_results:
        st.info("Click the map to set a start point, then an end point - or press **Load example trip**.")
    elif transit_results:
        for label, (speed, direct, j) in transit_results.items():
            st.subheader(f"{label} walker - {speed:.1f} km/h")
            a, b = st.columns(2)
            a.metric("Arrive", raptor.hhmm(j["arrival"] if j else t0 + direct))
            b.metric("Walking the whole way", raptor.hhmm(t0 + direct))
            if j:
                st.markdown("\n".join(f"- {line}" for line in raptor.describe(timetable(day, t0), j)))
            else:
                st.write("Walking the whole way is fastest.")
        if first_ride(transit_results["Slow"][2]) == first_ride(transit_results["Fast"][2]):
            st.write("Both walkers catch **the same first vehicle** - only the walking time differs.")
        else:
            st.success("The two walkers catch **different trams/buses**: speed changes the whole journey.")
    else:
        for label, (speed, r) in results.items():
            st.subheader(f"{label} walker - {speed:.1f} km/h")
            if r["distance_m"] is None:
                st.warning("No route found between these points.")
                continue
            a, b, c = st.columns(3)
            a.metric("Time", f"{r['total_s'] / 60:.1f} min")
            b.metric("Distance", f"{r['distance_m']:.0f} m")
            c.metric("Traffic lights", int(r["lights"]))

        if results["Slow"][1]["route_id"] == results["Fast"][1]["route_id"]:
            st.write("Both walkers take **the same route** - only the time differs.")
        else:
            st.success("The two walkers take **different routes**: speed changes which way is fastest.")

# speed table
if ss.start and ss.end and transit:
    st.subheader("Which tram or bus can you catch at each speed?")
    sw = transit_sweep(ss.start, ss.end, day, t0)
    changes = sw[sw["first vehicle"] != sw["first vehicle"].shift()].iloc[1:]
    if changes.empty:
        st.write(f"From 3.0 to 6.0 km/h everybody takes the same first vehicle: {sw['first vehicle'].iloc[0]}.")
    else:
        st.write("The first vehicle changes at: " + ", ".join(
            f"**{r['speed_kmh']:.1f} km/h** ({r['first vehicle']})" for _, r in changes.iterrows()))
    st.dataframe(sw, hide_index=True, use_container_width=True)
elif ss.start and ss.end:
    st.subheader("At which speed does the best route change?")
    sw = sweep(ss.start, ss.end)
    changes = sw[sw["route_id"] != sw["route_id"].shift()].iloc[1:]   # rows where the route changes
    if changes.empty:
        st.write("The route stays the same at every speed from 3.0 to 6.0 km/h.")
    else:
        st.write("The route changes at: " + ", ".join(f"**{s:.1f} km/h**" for s in changes["speed_kmh"]))
    with st.expander("Full speed sweep (3.0 - 6.0 km/h)"):
        st.dataframe(sw, hide_index=True, use_container_width=True)
