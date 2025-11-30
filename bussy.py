import os
from datetime import datetime, timezone
from typing import Dict, List, Optional

import pandas as pd
import pydeck as pdk
import requests
import streamlit as st

# autoselected for my routes

# I think next this I want to do is get ETA for MIT and harvard
# if not easy then color code based on direction their going ... 

################################################
#                    MBTA                      #
################################################

# -------------- Configuration -----------------

MBTA_BASE = "https://api-v3.mbta.com"
MBTA_API_KEY = os.getenv("MBTA_API_KEY", "")
DEFAULT_TTL = 15 # seconds for live calls

# --------------- Utilities --------------------

def _headers() -> Dict[str, str]:
    hdrs = {"accept": "application/vnd.api+json"}
    if MBTA_API_KEY:
        hdrs["x-api-key"] = MBTA_API_KEY
    return hdrs

def iso_to_local(ts: Optional[str]) -> str:
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return ts

@st.cache_data(ttl=3600)
def get_bus_routes_mbta() -> pd.DataFrame:
    """Return MBTS bus routes (type+3)."""
    url = f"{MBTA_BASE}/routes?filter[type]=3&sort=long_name"
    r = requests.get(url, headers=_headers(), timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    rows = []
    for d in data:
        rows.append({
            "id": d["id"],
            "short_name": d["attributes"].get("short_name") or d["id"],
            "long_name": d["attributes"].get("long_name", ""),
            "sort_order": d["attributes"].get("sort_order", 0),
        })
    df = pd.DataFrame(rows).sort_values(["sort_order", "short_name"]) # stable UI
    return df

@st.cache_data(ttl=3600)
def get_stops_for_route_mbta(route_id: str) -> pd.DataFrame:
    url = f"{MBTA_BASE}/stops?filter[route]={route_id}&page[limit]=2000&sort=name"
    r = requests.get(url, headers=_headers(), timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    rows = []
    for d in data:
        attr = d["attributes"]
        rows.append({
            "id": d["id"],
            "name": attr.get("name", ""),
            "lat": attr.get("latitude"),
            "lon": attr.get("longitude"),
        })
    df = pd.DataFrame(rows).dropna(subset=["lat", "lon"]).reset_index(drop=True)
    return df

@st.cache_data(ttl=DEFAULT_TTL)
def get_vehicles_for_route_mbta(route_id: str) -> pd.DataFrame:
    url = (
        f"{MBTA_BASE}/vehicles?filter[route]={route_id}"
        "&fields[vehicle]=latitude,longitude,bearing,label,updated_at,current_status,vehicle_type"
        "&page[limit]=200"
    )
    r = requests.get(url, headers=_headers(), timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    rows = []
    for d in data:
        attr = d["attributes"]
        rows.append({
            "vehicle_id": d.get("id"),
            "lat": attr.get("latitude"),
            "lon": attr.get("longitude"),
            "bearing": attr.get("bearing"),
            "label": attr.get("label"),
            "status": attr.get("current_status"),
            "updated": iso_to_local(attr.get("updated_at")),
        })
    df = pd.DataFrame(rows).dropna(subset=["lat", "lon"]).reset_index(drop=True)
    return df

@st.cache_data(ttl=DEFAULT_TTL)
def get_predictions_for_stop_mbta(stop_id: str, route_filter: Optional[str] = None) -> pd.DataFrame:
    # Include linked route and vehicle to enrich table
    params = [f"filter[stop]={stop_id}", "sort=departure_time", "page[limit]=50", "include=route,vehicle,trip"]
    if route_filter:
        params.append(f"filter[route]={route_filter}")
    url = f"{MBTA_BASE}/predictions?" + "&".join(params)
    r = requests.get(url, headers=_headers(), timeout=20)
    r.raise_for_status()
    js = r.json()

    # Build id->name maps from included
    route_name: Dict[str, str] = {}
    vehicle_label: Dict[str, str] = {}
    for inc in js.get("included", []):
        typ = inc.get("type")
        if typ == "route":
            route_name[inc["id"]] = inc["attributes"].get("long_name") or inc["attributes"].get("short_name") or inc["id"]
        elif typ == "vehicle":
            vehicle_label[inc["id"]] = inc["attributes"].get("label") or inc["id"]

    rows = []
    for d in js.get("data", []):
        attr = d["attributes"]
        rel = d.get("relationships", {})
        rid = (rel.get("route", {}).get("data") or {}).get("id")
        vid = (rel.get("vehicle", {}).get("data") or {}).get("id")
        dep = attr.get("departure_time") or attr.get("arrival_time")
        if not dep:
            continue
        try:
            dt = datetime.fromisoformat(dep.replace("Z", "+00:00")).astimezone()
        except Exception:
            continue
        rows.append({
            "when": dt,
            "in_min": int((dt - datetime.now(dt.tzinfo)).total_seconds() // 60),
            "route": route_name.get(rid, rid),
            "direction": attr.get("direction_id"),
            "headsign": attr.get("headsign"),
            "vehicle": vehicle_label.get(vid, vid or ""),
            "schedule_relationship": attr.get("schedule_relationship"),
        })
    df = pd.DataFrame(rows).sort_values("when").reset_index(drop=True)
    return df


################################################
#                    MIT                       #
################################################

# -------------- Configuration -----------------

PASSIO_BASE = "https://passiogo.com"
MIT_SYSTEM_ID = "94"
DEFAULT_TTL = 15  # seconds for live calls

# -------------- Passio helpers -----------------

def _passio_post(path: str, payload: Dict[str, str], timeout: int = 20) -> Dict:
    """Call the Passio GO API and raise friendly errors."""
    url = f"{PASSIO_BASE}/{path}"
    r = requests.post(url, json=payload, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(data["error"])
    return data

@st.cache_data(ttl=3600)
def get_routes_df_mit() -> pd.DataFrame:
    """Return MIT routes as a dataframe with id, name, color."""
    data = _passio_post(
        "mapGetData.php?getRoutes=3",
        {"systemSelected0": MIT_SYSTEM_ID, "amount": 1},
    )
    rows = []
    for route in data.get("all", []):
        if str(route.get("archive", "0")) == "1":
            continue
        rid = route.get("myid") or route.get("id")
        if not rid:
            continue
        rows.append(
            {
                "id": str(rid),
                "name": route.get("name", ""),
                "short_name": route.get("shortName") or route.get("name", ""),
                "color": route.get("color") or "#0072c6",
            }
        )
    df = pd.DataFrame(rows).sort_values("name").reset_index(drop=True)
    return df

@st.cache_data(ttl=3600)
def _stops_payload() -> Dict:
    return _passio_post(
        "mapGetData.php?getStops=2",
        {"s0": MIT_SYSTEM_ID, "sA": 1},
    )

@st.cache_data(ttl=3600)
def get_stops_for_route_mit(route_id: str) -> pd.DataFrame:
    """Stops for a given Passio route (ordered by the published sequence)."""
    payload = _stops_payload()
    rows = []
    for stop in payload.get("stops", {}).values():
        rid = str(stop.get("routeId") or "")
        if rid != str(route_id):
            continue
        lat = stop.get("latitude")
        lon = stop.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            lat = float(lat)
            lon = float(lon)
        except Exception:
            continue
        rows.append(
            {
                "stopId": str(stop.get("stopId") or stop.get("id")),
                "name": stop.get("name", ""),
                "lat": lat,
                "lon": lon,
                "seq": int(stop.get("position") or 0),
            }
        )
    df = pd.DataFrame(rows).sort_values("seq").reset_index(drop=True)
    return df

@st.cache_data(ttl=DEFAULT_TTL)
def get_vehicles_for_route_mit(route_id: Optional[str]) -> pd.DataFrame:
    """Live vehicles from Passio getBuses. Filter to a route if provided."""
    payload = _passio_post(
        "mapGetData.php?getBuses=2",
        {"s0": MIT_SYSTEM_ID, "sA": 1},
    )
    rows = []
    for key, entries in payload.get("buses", {}).items():
        if key == "-1":
            continue  # heartbeat entry
        vehicle = entries[0] if isinstance(entries, list) and entries else entries
        rid = str(vehicle.get("routeId") or "")
        if route_id and rid != str(route_id):
            continue
        lat = vehicle.get("latitude")
        lon = vehicle.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            lat = float(lat)
            lon = float(lon)
        except Exception:
            continue
        rows.append(
            {
                "vehicle_id": str(vehicle.get("busId") or key),
                "label": vehicle.get("busName") or vehicle.get("busId") or key,
                "lat": lat,
                "lon": lon,
                "routeId": rid,
                "routeName": vehicle.get("route"),
                "updated": vehicle.get("created"),
                "speed": vehicle.get("speed"),
            }
        )
    return pd.DataFrame(rows)

################################################
#                   HARVARD                    #
################################################

# -------------- Configuration -----------------

HARVARD_BASE = "https://masco.transloc.com/Services/JSONPRelay.svc"

# -------------- masco helpers -----------------

def _harvard_get_json(endpoint: str, params: Optional[Dict[str, str]] = None, timeout: int = 20) -> List[Dict]:
    """Helper to call the MASCO TransLoc endpoint."""
    url = f"{HARVARD_BASE}/{endpoint}"
    resp = requests.get(url, params=params or {}, timeout=timeout)
    resp.raise_for_status()
    try:
        return resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON response from {endpoint}") from exc

@st.cache_data(ttl=3600)
def fetch_routes_payload_harvard() -> List[Dict]:
    return _harvard_get_json(
        "GetRoutesForMapWithScheduleWithEncodedLine",
        params={"isDispatch": "false"},
    )

@st.cache_data(ttl=3600)
def get_routes_df_harvard() -> pd.DataFrame:
    routes = fetch_routes_payload_harvard()
    rows = []
    for route in routes:
        rid = str(route.get("RouteID") or "")
        if not rid:
            continue
        rows.append(
            {
                "id": rid,
                "name": route.get("Description", ""),
                "color": route.get("MapLineColor") or "#f97316",
                "is_running": bool(route.get("IsRunning")),
            }
        )
    return pd.DataFrame(rows).sort_values("name").reset_index(drop=True)

def _harvard_route_lookup() -> Dict[str, Dict]:
    return {str(route.get("RouteID")): route for route in fetch_routes_payload_harvard()}

@st.cache_data(ttl=3600)
def get_stops_for_route_harvard(route_id: str) -> pd.DataFrame:
    route = _harvard_route_lookup().get(str(route_id), {})
    stops_raw = route.get("Stops", []) or []
    rows = []
    for stop in stops_raw:
        lat = stop.get("Latitude")
        lon = stop.get("Longitude")
        if lat is None or lon is None:
            continue
        try:
            lat = float(lat)
            lon = float(lon)
        except Exception:
            continue
        rows.append(
            {
                "stopId": str(stop.get("RouteStopID") or stop.get("AddressID") or ""),
                "name": stop.get("Description") or stop.get("Line1") or "",
                "lat": lat,
                "lon": lon,
                "seq": int(stop.get("Order") or 0),
            }
        )
    return pd.DataFrame(rows).sort_values("seq").reset_index(drop=True)

@st.cache_data(ttl=DEFAULT_TTL)
def get_vehicles_for_route_harvard(route_id: Optional[str]) -> pd.DataFrame:
    payload = _harvard_get_json("GetMapVehiclePoints", params={"isPublicMap": "true"})
    route_meta = _harvard_route_lookup()
    rows = []
    for vehicle in payload:
        rid = str(vehicle.get("RouteID") or "")
        if route_id and rid != str(route_id):
            continue
        lat = vehicle.get("Latitude")
        lon = vehicle.get("Longitude")
        if lat is None or lon is None:
            continue
        try:
            lat = float(lat)
            lon = float(lon)
        except Exception:
            continue
        rows.append(
            {
                "vehicle_id": str(vehicle.get("VehicleID") or vehicle.get("Name") or ""),
                "label": vehicle.get("Name") or vehicle.get("VehicleID") or "",
                "lat": lat,
                "lon": lon,
                "routeId": rid,
                "routeName": (route_meta.get(rid) or {}).get("Description", ""),
                "updated": vehicle.get("GPSTime") or "",
                "speed": vehicle.get("GroundSpeed"),
            }
        )
    return pd.DataFrame(rows)


################################################
#                      UI                      #
################################################

st.set_page_config(page_title="Bussy", page_icon="🚌", layout="wide", initial_sidebar_state="collapsed")
st.title("🚌 Bussy")

with st.sidebar:
    st.subheader("Filters")
    # MBTA
    routes_df_mbta = get_bus_routes_mbta()
    route_display_mbta = routes_df_mbta.apply(lambda r: f"{r['short_name']} - {r['long_name']}", axis = 1)
    mbta_route_options = list(routes_df_mbta["id"])
    default_mbta_route = "1"
    mbta_index = mbta_route_options.index(default_mbta_route) if default_mbta_route in mbta_route_options else 0
    route_choice_mbta = st.selectbox(
        "Route",
        options=mbta_route_options,
        index=mbta_index,
        format_func=lambda rid: route_display_mbta.iloc[mbta_route_options.index(rid)],
    )

    st.caption("Data: MBTA v3 API. Updates every ~15s")

    # MIT
    try:
        routes_df_mit = get_routes_df_mit()
    except Exception as exc:
        st.error(f"Could not load MIT routes from Passio: {exc}")
        st.stop()
    if routes_df_mit.empty:
        st.error("Passio returned no MIT routes")
        st.stop()
    route_lookup_mit = routes_df_mit.set_index("id")
    mit_route_options = list(route_lookup_mit.index)
    default_mit_name = "Boston daytime"
    default_mit_route = next((rid for rid in mit_route_options if route_lookup_mit.loc[rid, "name"].lower() == default_mit_name.lower()), mit_route_options[0])
    route_choice_mit = st.selectbox(
        "Route",
        options=mit_route_options,
        index=mit_route_options.index(default_mit_route),
        format_func=lambda rid: route_lookup_mit.loc[rid, "name"],
    )
    
    try:
        stops_df_mit = get_stops_for_route_mit(route_choice_mit)
    except Exception as exc:
        st.error(f"Could not load stops for this route: {exc}")
        st.stop()
    if stops_df_mit.empty:
        st.info("This route has no published stops right now")
        st.stop()
    stop_lookup_mit = stops_df_mit.set_index("stopId")
    stop_choice_mit = st.selectbox("Stop (for arrivals)", options=list(stop_lookup_mit.index), format_func=lambda sid: stop_lookup_mit.loc[sid, "name"],
    )

    st.caption("Data: MIT Passio GO feed. Updates every ~15s")

    # Harvard
    try:
        routes_df_harvard = get_routes_df_harvard()
    except Exception as exc:
        st.error(f"Could not load Harvard routes: {exc}")
        st.stop()
    if routes_df_harvard.empty:
        st.error("Harvard feed returned no routes.")
        st.stop()
    route_lookup_harvard = routes_df_harvard.set_index("id")
    harvard_route_options = list(route_lookup_harvard.index)
    default_harvard_name = "M2"
    default_harvard_route = next((rid for rid in harvard_route_options if route_lookup_harvard.loc[rid, "name"].lower() == default_harvard_name.lower()), harvard_route_options[0])
    route_choice_harvard = st.selectbox(
        "Harvard Route",
        options=harvard_route_options,
        index=harvard_route_options.index(default_harvard_route),
        format_func=lambda rid: route_lookup_harvard.loc[rid, "name"],
    )

    try:
        stops_df_harvard = get_stops_for_route_harvard(route_choice_harvard)
    except Exception as exc:
        st.error(f"Could not load Harvard stops: {exc}")
        st.stop()
    if stops_df_harvard.empty:
        st.info("This Harvard route has no published stops right now.")
        st.stop()
    stop_lookup_harvard = stops_df_harvard.set_index("stopId")
    stop_choice_harvard = st.selectbox(
        "Harvard Stop",
        options=list(stop_lookup_harvard.index),
        format_func=lambda sid: stop_lookup_harvard.loc[sid, "name"],
    )

    st.caption("Data: Harvard MASCO / TransLoc feed.")


col1, col2 = st.columns([2, 1])

with col1:
    # st.subheader("Live vehicle locations")
    st.subheader("#1 Bus")

    vehicles_mbta = get_vehicles_for_route_mbta(route_choice_mbta)
    print('-------------------------------------------')
    print(route_choice_mbta)
    print('-------------------------------------------')

    try:
        vehicles_mit = get_vehicles_for_route_mit(route_choice_mit)
    except Exception as exc:
        st.error(f"Vehicle look up failed: {exc}")
        vehicles_mit = pd.DataFrame()

    try:
        vehicles_harvard = get_vehicles_for_route_harvard(route_choice_harvard)
    except Exception as exc:
        st.error(f"Harvard vehicle lookup failed: {exc}")
        vehicles_harvard = pd.DataFrame()

    map_frames: List[pd.DataFrame] = []
    if not vehicles_mbta.empty:
        map_frames.append(vehicles_mbta.assign(source="MBTA", color_r=255, color_g=216, color_b=254))
    if not vehicles_mit.empty:
        map_frames.append(vehicles_mit.assign(source="MIT", color_r=176, color_g=0, color_b=47))
    if not vehicles_harvard.empty:
        map_frames.append(vehicles_harvard.assign(source="Harvard", color_r=46, color_g=108, color_b=234))

    if not map_frames:
        st.info("No active MBTA or MIT vehicles on the selected routes right now.")
    else:
        map_df = pd.concat(map_frames, ignore_index=True)
        avg_lat = map_df["lat"].mean()
        avg_lon = map_df["lon"].mean()
        view_state = pdk.ViewState(latitude=avg_lat, longitude=avg_lon, zoom=12)
        layer = pdk.Layer(
            "ScatterplotLayer",
            data=map_df,
            get_position='[lon, lat]',
            get_radius=60,
            get_fill_color='[color_r, color_g, color_b]',
            pickable=True,
        )
        deck = pdk.Deck(
            layers=[layer],
            initial_view_state=view_state,
            tooltip={"text": "{source} bus {label}\nRoute {routeName}\nUpdated {updated}"},
        )
        st.pydeck_chart(deck)
        if vehicles_mbta.empty:
            st.caption("No MBTA buses right now; showing MIT shuttles only.")
        elif vehicles_mit.empty and vehicles_harvard.empty:
            st.caption("No MIT or Harvard shuttles right now; showing MBTA buses only.")

with col2:
    st.subheader("MBTA arrivals")
    mbta_fixed_stops = [
        ("75", "Going home – 84 Massachusetts Ave"),
        ("95", "Going to school – Mass Ave @ Beacon"),
    ]
    for stop_id, label in mbta_fixed_stops:
        preds_mbta = get_predictions_for_stop_mbta(stop_id, route_filter=route_choice_mbta)
        st.markdown(f"**{label}**")
        if preds_mbta.empty:
            st.info("No MBTA predictions for this stop.")
        else:
            preds_display = preds_mbta.assign(
                time_local=preds_mbta["when"].dt.strftime("%I:%M %p"),
                in_min=preds_mbta["in_min"].clip(lower=0),
                # dir=preds_mbta["direction"].map({0: "Outbound", 1: "Inbound"}).fillna(""),
            )[["time_local", "in_min"]] #, "dir", "headsign", "vehicle", "schedule_relationship"]]
            preds_display.rename(
                columns={"time_local": "Time", "in_min": "In (min)", "schedule_relationship": "SchedRel"},
                inplace=True,
            )
            st.dataframe(preds_display, use_container_width=True)
    st.caption("Tip: Click the route name at left to switch; the MBTA tables update automatically.")

    # st.subheader("MIT stop details")
    # # change this to put more useful information
    # selected_stop_mit = stop_lookup_mit.loc[stop_choice_mit]
    # st.metric("Stop name", selected_stop_mit["name"])
    # st.metric("Sequence on route", selected_stop_mit["seq"])
    # st.caption(
    #     "MIT migrated off the public NextBus API, and the Passio feed used here "
    #     "does not expose ETA predictions. Use the official Passio GO site for live ETAs."
    # )
    # st.map(
    #     pd.DataFrame(
    #         [
    #             {
    #                 "lat": selected_stop_mit["lat"],
    #                 "lon": selected_stop_mit["lon"],
    #             }
    #         ]
    #     ),
    #     latitude="lat",
    #     longitude="lon",
    #     size=60,
    # )
    # st.dataframe(
    #     stops_df_mit[["seq", "name", "stopId"]],
    #     hide_index=True,
    #     use_container_width=True,
    #     column_config={
    #         "seq": "Order",
    #         "name": "Stop",
    #         "stopId": "Passio stop ID",
    #     },
    # )

    # st.subheader("Harvard stop details")
    # selected_stop_harvard = stop_lookup_harvard.loc[stop_choice_harvard]
    # st.metric("Stop name", selected_stop_harvard["name"])
    # st.metric("Sequence on route", selected_stop_harvard["seq"])
    # st.caption(
    #     "Harvard shuttle data comes from the MASCO TransLoc feed; it exposes stops and vehicles but no ETA predictions."
    # )
    # st.map(
    #     pd.DataFrame(
    #         [
    #             {
    #                 "lat": selected_stop_harvard["lat"],
    #                 "lon": selected_stop_harvard["lon"],
    #             }
    #         ]
    #     ),
    #     latitude="lat",
    #     longitude="lon",
    #     size=60,
    # )
    # st.dataframe(
    #     stops_df_harvard[["seq", "name", "stopId"]],
    #     hide_index=True,
    #     use_container_width=True,
    #     column_config={
    #         "seq": "Order",
    #         "name": "Stop",
    #         "stopId": "Harvard stop ID",
    #     },
    # )

# st.divider()
with st.expander("Configuration & Help"):
    st.markdown(
        """
        **MBTA API key (optional):** Set an environment variable `MBTA_API_KEY` for higher rate limits.

        **Notes**
        - Vehicle locations update roughly every 15 seconds.
        - Predictions table is sorted soonest-first and can include arrivals if no departure time is provided.
        - If a route has branches/directions, the headsign column helps disambiguate.
        **Notes**
        - MIT now uses Passio GO for shuttles; the old NextBus/UmoIQ API was shut down.
        - Passio's public endpoints share routes, stops, and vehicle locations but do not expose ETA tables.
        - For full ETAs you still need to open the official Passio site/app (passio3.com/mit).
        """
    )
