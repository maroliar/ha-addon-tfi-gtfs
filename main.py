"""
TFI GTFS addon.

Fetches real-time bus/Luas/rail arrival predictions from the NTA (National
Transport Authority, Ireland) GTFS-Realtime feed, resolves them against the
static GTFS timetable to get clock times and route names, and publishes one
MQTT sensor per configured stop_id via Home Assistant MQTT discovery.

Attribution: data provided by the National Transport Authority (NTA) and
Transport for Ireland (TFI) open data program.
"""

import csv
import io
import json
import os
import re
import time
import zipfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from paho.mqtt.publish import multiple as mqtt_publish_multiple

OPTIONS_PATH = "/data/options.json"
STATIC_ZIP_PATH = "/data/static_gtfs.zip"

REALTIME_URL = "https://api.nationaltransport.ie/gtfsr/v2/gtfsr"
STATIC_GTFS_URL = "https://www.transportforireland.ie/transitData/Data/GTFS_Realtime.zip"

STATIC_REFRESH_SECONDS = 24 * 3600  # NTA revises schedules/trip_ids often enough that a week-old cache silently drops some stops' realtime matches
MAX_UPCOMING = 5  # how many upcoming arrivals to keep per stop
STALE_THRESHOLD_MINUTES = -2  # drop arrivals older than this (feed reporting lag)

DUBLIN_TZ = ZoneInfo("Europe/Dublin")

DEVICE_INFO = {
    "identifiers": ["tfi_gtfs_addon"],
    "name": "TFI GTFS",
    "manufacturer": "maroliar",
    "model": "NTA GTFS-Realtime",
}


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%d/%m/%Y - %H:%M:%S')}] {msg}", flush=True)


def http_get(url: str, retries: int = 3, backoff_seconds: int = 3, **kwargs) -> requests.Response:
    """GET with a short retry. The NTA API gateway intermittently serves an
    incomplete TLS chain from some backend nodes; retrying a few seconds
    later reliably lands on a healthy node."""
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as e:
            last_error = e
            if attempt < retries:
                log(f"Request to {url} failed (attempt {attempt}/{retries}): {e}. Retrying...")
                time.sleep(backoff_seconds)
    raise last_error


def load_options() -> dict:
    with open(OPTIONS_PATH, encoding="utf-8") as f:
        return json.load(f)


def normalize_stop_ids(raw) -> list:
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    return [s.strip() for s in str(raw).split(",") if s.strip()]


def parse_gtfs_time(time_str: str) -> timedelta:
    """GTFS allows hours >= 24 for trips that cross midnight."""
    h, m, s = (int(x) for x in time_str.split(":"))
    return timedelta(hours=h, minutes=m, seconds=s)


STATIC_ZIP_STAMP_PATH = STATIC_ZIP_PATH + ".stamp"


def get_remote_static_gtfs_stamp() -> str | None:
    """Cheap staleness check via HTTP HEAD (no body download): returns the
    NTA's Last-Modified (falling back to ETag) for the static GTFS zip, or
    None if it can't be determined (e.g. a transient network error)."""
    try:
        resp = requests.head(STATIC_GTFS_URL, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        return resp.headers.get("Last-Modified") or resp.headers.get("ETag")
    except requests.exceptions.RequestException:
        return None


def ensure_static_gtfs() -> bool:
    """Downloads the static GTFS zip if missing, or if the NTA has published
    a newer one. The NTA appears to regenerate the static feed multiple
    times a day (observed: trip_ids that matched the realtime feed stopped
    matching within hours), so staleness is checked on every call via a
    lightweight HEAD request comparing Last-Modified/ETag, rather than
    trusting a fixed refresh interval. Returns True if a fresh copy was
    downloaded."""
    if os.path.exists(STATIC_ZIP_PATH):
        remote_stamp = get_remote_static_gtfs_stamp()
        if remote_stamp is not None:
            local_stamp = None
            if os.path.exists(STATIC_ZIP_STAMP_PATH):
                with open(STATIC_ZIP_STAMP_PATH, encoding="utf-8") as f:
                    local_stamp = f.read().strip()
            if remote_stamp == local_stamp:
                return False
        else:
            # HEAD failed (transient network issue) - fall back to the
            # zip's own age so a single hiccup doesn't force a redownload
            # on every poll.
            age = time.time() - os.path.getmtime(STATIC_ZIP_PATH)
            if age < STATIC_REFRESH_SECONDS:
                return False

    log("Downloading static GTFS data from TFI (this can take a minute)...")
    resp = http_get(STATIC_GTFS_URL, stream=True, timeout=120)
    remote_stamp = resp.headers.get("Last-Modified") or resp.headers.get("ETag")

    tmp_path = STATIC_ZIP_PATH + ".tmp"
    with open(tmp_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=1024 * 1024):
            f.write(chunk)
    os.replace(tmp_path, STATIC_ZIP_PATH)
    if remote_stamp:
        with open(STATIC_ZIP_STAMP_PATH, "w", encoding="utf-8") as f:
            f.write(remote_stamp)
    log("Static GTFS data downloaded.")
    return True


def resolve_stop_ids(zip_path: str, raw_ids: list[str]) -> list[str]:
    """Resolves each configured entry to a real GTFS stop_id. Entries that
    already match a stop_id pass through unchanged; entries that match a
    stop_code (the number printed on the physical stop pole, e.g. the "4320"
    on a sign, also shown on TFI's own live departures site) are translated.
    stop_code isn't guaranteed unique across the whole country, so ambiguous
    matches are rejected rather than guessed."""
    with zipfile.ZipFile(zip_path) as z:
        with z.open("stops.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            all_stop_ids = set()
            stop_ids_by_code = {}
            for row in reader:
                all_stop_ids.add(row["stop_id"])
                code = row.get("stop_code", "").strip()
                if code:
                    stop_ids_by_code.setdefault(code, []).append(row["stop_id"])

    resolved = []
    for raw in raw_ids:
        if raw in all_stop_ids:
            resolved.append(raw)
            continue

        candidates = stop_ids_by_code.get(raw, [])
        if len(candidates) == 1:
            log(f"Resolved stop_code '{raw}' to stop_id '{candidates[0]}'.")
            resolved.append(candidates[0])
        elif len(candidates) > 1:
            log(f"'{raw}' matches multiple stop_ids ({', '.join(candidates)}) - "
                f"use one of those stop_ids directly instead of the stop_code. Skipping.")
        else:
            log(f"Could not find '{raw}' as a stop_id or stop_code in the static GTFS data. Skipping.")

    return resolved


def build_static_index(zip_path: str, stop_ids: set[str]) -> dict:
    """Builds an in-memory index limited to the configured stop_ids, so we
    don't have to re-scan the (300MB+) stop_times.txt file on every poll."""
    with zipfile.ZipFile(zip_path) as z:
        with z.open("routes.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            routes = {
                row["route_id"]: {
                    "short_name": row.get("route_short_name", ""),
                    "long_name": row.get("route_long_name", ""),
                }
                for row in reader
            }

        with z.open("stops.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            stop_names = {}
            stop_codes = {}
            for row in reader:
                if row["stop_id"] not in stop_ids:
                    continue
                stop_names[row["stop_id"]] = row["stop_name"]
                stop_codes[row["stop_id"]] = row.get("stop_code", "")

        with z.open("trips.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            trips = {
                row["trip_id"]: {
                    "route_id": row.get("route_id", ""),
                    "headsign": row.get("trip_headsign", ""),
                }
                for row in reader
            }

        stop_schedule = {stop_id: {} for stop_id in stop_ids}
        with z.open("stop_times.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            for row in reader:
                stop_id = row["stop_id"]
                if stop_id not in stop_schedule:
                    continue
                time_str = row.get("arrival_time") or row.get("departure_time")
                if time_str:
                    stop_schedule[stop_id][row["trip_id"]] = parse_gtfs_time(time_str)

    return {
        "routes": routes,
        "stop_names": stop_names,
        "stop_codes": stop_codes,
        "trips": trips,
        "stop_schedule": stop_schedule,
    }


def fetch_realtime(api_key: str, stop_ids: set[str]) -> dict:
    """Returns stop_id -> list of raw {trip_id, delay_seconds, event_label}."""
    headers = {"x-api-key": api_key, "Cache-Control": "no-cache"}
    resp = http_get(REALTIME_URL, headers=headers, params={"format": "json"}, timeout=30)
    feed = resp.json()

    updates = {stop_id: [] for stop_id in stop_ids}
    for entity in feed.get("entity", []):
        trip_update = entity.get("trip_update")
        if not trip_update:
            continue
        trip_id = trip_update.get("trip", {}).get("trip_id", "")

        for stop_time in trip_update.get("stop_time_update", []):
            stop_id = stop_time.get("stop_id")
            if stop_id not in updates:
                continue

            arrival = stop_time.get("arrival") or {}
            departure = stop_time.get("departure") or {}
            delay = arrival.get("delay")
            event_label = "arrival"
            if delay is None:
                delay = departure.get("delay")
                event_label = "departure"

            updates[stop_id].append({
                "trip_id": trip_id,
                "delay_seconds": delay or 0,
                "event_label": event_label,
            })

    return updates


def compute_arrivals(stop_id: str, raw_updates: list, static_index: dict, now: datetime) -> list:
    schedule = static_index["stop_schedule"].get(stop_id, {})
    trips = static_index["trips"]
    routes = static_index["routes"]
    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

    results = []
    for u in raw_updates:
        scheduled_delta = schedule.get(u["trip_id"])
        if scheduled_delta is None:
            continue

        real_time = today_midnight + scheduled_delta + timedelta(seconds=u["delay_seconds"])
        minutes_until = (real_time - now).total_seconds() / 60
        if minutes_until < STALE_THRESHOLD_MINUTES:
            continue  # bus has already left

        trip_info = trips.get(u["trip_id"], {})
        route_info = routes.get(trip_info.get("route_id", ""), {})

        results.append({
            "route": route_info.get("short_name") or trip_info.get("route_id", "?"),
            "route_long_name": route_info.get("long_name", ""),
            "headsign": trip_info.get("headsign", ""),
            "real_time": real_time,
            "delay_minutes": round(u["delay_seconds"] / 60),
            "minutes_until": round(minutes_until),
            "event": u["event_label"],
        })

    results.sort(key=lambda r: r["real_time"])
    return results[:MAX_UPCOMING]


def discovery_topic(slug: str) -> str:
    return f"homeassistant/sensor/{slug}/config"


def state_topic(id_part: str) -> str:
    return f"tfi_gtfs/{id_part}/state"


def attributes_topic(id_part: str) -> str:
    return f"tfi_gtfs/{id_part}/attributes"


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def build_messages_for_stop(stop_id: str, stop_name: str, stop_code: str, arrivals: list, next_update: datetime) -> list:
    # slug drives the MQTT topic paths and the suggested entity_id, keyed on
    # stop_id (never on stop_name) so nothing here changes if the NTA ever
    # renames the stop upstream. The human-readable name is still published
    # via "name"/"stop_name" for display purposes.
    #
    # unique_id is kept separate and must never change format going
    # forward - it's the permanent identity Home Assistant uses to
    # recognize "this is the same entity" across restarts, independent of
    # slug/entity_id/topic naming.
    unique_id = f"tfi_gtfs_{stop_id}"
    id_part = slugify(stop_id)
    slug = f"tfi_gtfs_{id_part}"

    # Several physical stops near a station can share the exact same
    # stop_name in NTA's data (e.g. multiple bays at "Heuston Station") -
    # stop_code is the number printed on the actual stop pole, so append it
    # to disambiguate the display name.
    display_name = f"{stop_name} ({stop_code})" if stop_code else stop_name

    discovery_payload = {
        "name": display_name,
        "unique_id": unique_id,
        "default_entity_id": f"sensor.{slug}",
        "state_topic": state_topic(id_part),
        "json_attributes_topic": attributes_topic(id_part),
        "device_class": "timestamp",
        "icon": "mdi:bus-clock",
        "device": DEVICE_INFO,
    }

    # real_time/next_update are already aware datetimes in DUBLIN_TZ (derived
    # from datetime.now(DUBLIN_TZ) in main()), so isoformat() needs no
    # further conversion.
    next_arrival = arrivals[0] if arrivals else None
    state_payload = next_arrival["real_time"].isoformat() if next_arrival else ""

    attributes_payload = {
        "stop_id": stop_id,
        "stop_code": stop_code,
        "stop_name": stop_name,
        "route": next_arrival["route"] if next_arrival else None,
        "headsign": next_arrival["headsign"] if next_arrival else None,
        "delay_minutes": next_arrival["delay_minutes"] if next_arrival else None,
        "minutes_until": next_arrival["minutes_until"] if next_arrival else None,
        "event": next_arrival["event"] if next_arrival else None,
        "upcoming": [
            {
                "route": a["route"],
                "route_long_name": a["route_long_name"],
                "headsign": a["headsign"],
                "arrival_time": a["real_time"].isoformat(),
                "delay_minutes": a["delay_minutes"],
                "minutes_until": a["minutes_until"],
                "event": a["event"],
            }
            for a in arrivals
        ],
        "next_update": next_update.isoformat(),
    }

    return [
        {"topic": discovery_topic(slug), "payload": json.dumps(discovery_payload), "qos": 1, "retain": True},
        {"topic": state_topic(id_part), "payload": state_payload, "qos": 1, "retain": True},
        {"topic": attributes_topic(id_part), "payload": json.dumps(attributes_payload), "qos": 1, "retain": True},
    ]


def main() -> None:
    options = load_options()
    api_key = options["api_key"]
    raw_stop_ids = normalize_stop_ids(options.get("stop_ids", []))
    interval_seconds = options.get("update_interval_seconds", 90)
    mqtt_config = options.get("mqtt", {})

    # The run script already validates api_key/stop_ids before starting
    # this process and stops the addon if they're missing, so reaching
    # here with an empty configuration should not happen.
    if not raw_stop_ids or not api_key:
        log("Missing required configuration (api_key/stop_ids). Exiting.")
        return

    ensure_static_gtfs()
    stop_ids = resolve_stop_ids(STATIC_ZIP_PATH, raw_stop_ids)
    if not stop_ids:
        log("No valid stop_ids left after resolving configuration. Exiting.")
        return

    log(f"Monitoring {len(stop_ids)} stop(s): {', '.join(stop_ids)}")

    auth = {"username": mqtt_config.get("user", ""), "password": mqtt_config.get("pass", "")}
    static_index = None

    while True:
        try:
            refreshed = ensure_static_gtfs()
            if static_index is None or refreshed:
                log("Building static GTFS index for configured stops...")
                static_index = build_static_index(STATIC_ZIP_PATH, set(stop_ids))
                log("Static GTFS index ready.")

            raw_updates = fetch_realtime(api_key, set(stop_ids))
            now = datetime.now(DUBLIN_TZ)
            next_update = now + timedelta(seconds=interval_seconds)

            messages = []
            counts = []
            for stop_id in stop_ids:
                raw = raw_updates.get(stop_id, [])
                arrivals = compute_arrivals(stop_id, raw, static_index, now)
                counts.append(f"{stop_id}: {len(raw)} live update(s) -> {len(arrivals)} matched")
                stop_name = static_index["stop_names"].get(stop_id, stop_id)
                stop_code = static_index["stop_codes"].get(stop_id, "")
                messages.extend(build_messages_for_stop(stop_id, stop_name, stop_code, arrivals, next_update))
            log("; ".join(counts))

            mqtt_publish_multiple(
                messages,
                hostname=mqtt_config["host"],
                port=mqtt_config["port"],
                auth=auth,
                client_id="tfi_gtfs",
            )
            log(f"Published arrivals for {len(stop_ids)} stop(s).")
        except Exception as e:
            log(f"ERROR: {e}")

        time.sleep(interval_seconds)


if __name__ == "__main__":
    main()
