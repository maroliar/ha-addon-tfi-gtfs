# TFI GTFS

Home Assistant add-on that shows real-time arrival predictions for specific
bus stops in Ireland — a "next bus at my stop" sensor, right inside Home
Assistant. Luas and rail stops are planned for a future release.

Each configured stop becomes its own sensor entity, so it works well for
households where different people care about different stops (e.g. each
person's commute).

<p align="center">
  <img src="logo.png" width="128" alt="TFI GTFS logo">
</p>

## Example

<p align="center">
  <img src="lovelace_example.png" width="500" alt="TFI GTFS dashboard card example">
</p>

## Data source and attribution

This add-on uses open data published by the **National Transport Authority
(NTA)** and **Transport for Ireland (TFI)**:

- Real-time GTFS-R feed: `api.nationaltransport.ie/gtfsr/v2/gtfsr`
- Static GTFS timetable: `transportforireland.ie/transitData/Data/GTFS_Realtime.zip`

Data is provided by the National Transport Authority and Transport for
Ireland, under their open data program. This add-on is an independent,
unofficial project and is not affiliated with, endorsed by, or sponsored by
the NTA or TFI. See the [NTA Developer portal](https://developer.nationaltransport.ie/)
for the data license and Fair Usage Policy.

## Features

- One sensor per configured `stop_id`, published via MQTT discovery
- Resolves route codes to readable route names (e.g. `4`, `S2`) and
  destination (`headsign`) using the static GTFS timetable
- Sensor state is the timestamp of the next predicted arrival; a full list
  of upcoming arrivals (route, destination, delay, ETA) is available as an
  attribute
- A `next_update` attribute shows when the add-on will next refresh, so a
  card can show a countdown
- The static timetable (~130MB) is downloaded once and cached in `/data`,
  refreshed automatically once a day
- Sensor data survives Home Assistant restarts (published with MQTT retain)

**Bus stops only for now.** Luas and rail tracking is planned for a future
release — the underlying data supports it, but there's no convenient way
yet for users to find their Luas/rail stop (unlike buses, those stops
aren't identified by a number printed anywhere a rider would see it).

## Finding your stop

Use the number printed on the physical stop pole - the same one shown on
[TFI's own live departures page](https://www.transportforireland.ie/plan-a-journey/live-departures/)
(e.g. "Stop 4320"). The add-on resolves that number to the internal GTFS
`stop_id` automatically on startup.

That public number isn't guaranteed unique nationwide (a handful collide
between different operators), so if the add-on logs that a number matches
more than one stop, use the internal `stop_id` directly instead for that
entry - download the static GTFS zip linked above and look it up by name in
`stops.txt`.

## Installation

1. Make sure you have a working MQTT broker reachable from Home Assistant
   (e.g. the official *Mosquitto broker* add-on), with the
   [MQTT integration](https://www.home-assistant.io/integrations/mqtt/)
   configured in Home Assistant.
2. Get a free API key from the [NTA Developer portal](https://developer.nationaltransport.ie/)
   (subscribe to the GTFS-Realtime product to get your `x-api-key`).
3. In Home Assistant, go to **Settings → Add-ons → Add-on Store**.
4. Click the **⋮** menu (top right) → **Repositories**, and add:
   ```
   https://github.com/maroliar/ha-addon-tfi-gtfs
   ```
5. Find **TFI GTFS** in the store and click **Install**.
6. Go to the **Configuration** tab and fill in your settings (see
   [Configuration](#configuration) below), then start the add-on.
7. Check the **Log** tab to confirm it resolved your stops and published to
   MQTT successfully.
8. Your stops will appear as sensors (e.g. `sensor.tfi_gtfs_8220db004320`).

## Configuration

```yaml
api_key: "your-nta-api-key"
stop_ids:
  - "4320"
  - "4413"
update_interval_seconds: 90
mqtt:
  host: "core-mosquitto"
  port: 1883
  user: ""
  pass: ""
```

| Option                     | Description                                                                 |
|----------------------------|-------------------------------------------------------------------------------|
| `api_key`                  | Your NTA GTFS-Realtime `x-api-key`.                                          |
| `stop_ids`                 | List of stops to monitor - the public stop number (e.g. `"4320"`) or the internal GTFS `stop_id`. One sensor is created per entry. See [Finding your stop](#finding-your-stop). |
| `update_interval_seconds`  | Polling interval for the realtime feed (60-3600s). The NTA Fair Usage Policy allows one request per minute per key; keep this at 60s or higher. |
| `mqtt.host` / `mqtt.port`  | MQTT broker address, usually `core-mosquitto` / `1883` for the Mosquitto add-on. |
| `mqtt.user` / `mqtt.pass`  | MQTT credentials, if your broker requires them.                              |

Note: only **one** realtime request is made per poll regardless of how many
`stop_id`s are configured — the feed is fetched once and filtered locally.

## Sensor attributes

`sensor.tfi_gtfs_<stop_id>` (one per configured stop)

| Field           | Description                                                                                                                             |
|-----------------|-------------------------------------------------------------------------------------------------------------------------------------------|
| state           | ISO 8601 timestamp of the stop's next predicted arrival.                                                                                |
| `stop_id`       | The configured GTFS `stop_id`.                                                                                                          |
| `stop_code`     | The public stop number printed on the physical stop pole, if available.                                                                 |
| `stop_name`     | Stop name resolved from the static GTFS timetable. Several physical stops can share the same name (e.g. different bays at a station) - the sensor's display name appends `stop_code` to tell them apart. |
| `route`         | Route short name of the next arrival (e.g. `4`, `S2`).                                                                                  |
| `headsign`      | Destination/headsign of the next arrival.                                                                                               |
| `delay_minutes` | Delay of the next arrival, in minutes (negative if running early).                                                                      |
| `minutes_until` | Minutes until the next arrival.                                                                                                         |
| `event`         | `"arrival"` or `"departure"` — which event the prediction is based on (some stops, like a route's first stop, only report departures). |
| `upcoming`      | List of up to 5 upcoming arrivals, each with the same `route`/`headsign`/`arrival_time`/`delay_minutes`/`minutes_until`/`event` fields. |
| `next_update`   | ISO 8601 timestamp of when the add-on will next poll the realtime feed.                                                                 |

## Dashboard card (optional)

> **Before pasting the card below**, confirm your sensor's actual entity id
> under **Settings → Devices & services → Entities** (under the *TFI GTFS*
> device) and use that instead. It should be `sensor.tfi_gtfs_<stop_id>`
> (lowercased, e.g. `sensor.tfi_gtfs_8220db004320`).

The sensor's state is just the next arrival's timestamp; the full list of
upcoming arrivals lives in its `upcoming` attribute. This card requires the
[html-template-card](https://github.com/PiotrMachowski/lovelace-html-template-card)
custom card from HACS (the same one used by
[LeapCard Balance](https://github.com/maroliar/ha-addon-leapcard-balance)):

```yaml
type: grid
cards:
  - type: custom:html-template-card
    ignore_line_breaks: true
    entities:
      - sensor.tfi_gtfs_8220db004320
    content: >
      <style>
        body { font-family: sans-serif; padding: 20px; }
        table { border-collapse: collapse; width: 100%; }
        th, td { border: 1px solid #ddd; padding: 8px; text-align: center; }
        th { background-color: #1976D2; color: white; }
        h2 { margin-bottom: 0.2em; }
        p { margin: 0.2em 0; }
      </style>
      <h2>{{ state_attr('sensor.tfi_gtfs_8220db004320', 'stop_name') }} ({{ state_attr('sensor.tfi_gtfs_8220db004320', 'stop_code') }})</h2>
      {%- set next_update = state_attr('sensor.tfi_gtfs_8220db004320', 'next_update') %}
      <p><strong>Next update: </strong>{{ as_timestamp(next_update) | timestamp_custom('%H:%M:%S') if next_update else 'unknown' }}</p>
      {%- set arrivals = state_attr('sensor.tfi_gtfs_8220db004320', 'upcoming') %}
      {% if arrivals %}
        <table>
          <thead>
            <tr>
              <th>Route</th><th>Destination</th><th>ETA</th><th>Status</th>
            </tr>
          </thead>
          <tbody>
            {% for a in arrivals %}
            <tr>
              <td><b>{{ a.route }}</b></td>
              <td>{{ a.headsign }}</td>
              <td>{{ a.minutes_until }} min</td>
              <td>{% if a.delay_minutes > 0 %}+{{ a.delay_minutes }} min{% elif a.delay_minutes < 0 %}{{ a.delay_minutes }} min{% else %}on time{% endif %}</td>
            </tr>
            {% endfor %}
          </tbody>
        </table>
      {% else %}
        <p style="text-align:center;">No upcoming arrivals</p>
      {% endif %}
    column_span: 1
```

Add one more entry under `cards:` (with its own `entities:`/`content:`,
pointed at a different `sensor.tfi_gtfs_<stop_id>`) for each additional
stop you want side by side in the same grid.

`content: >` (not `|`) is fine here, unlike a Markdown card - raw HTML
doesn't depend on preserved line breaks to render correctly, so YAML's
folded style works.

`minutes_until` is a snapshot from the add-on's last poll, not a live
countdown - it only changes when the add-on polls again (every
`update_interval_seconds`). This is deliberate: a countdown that ticks down
on its own between polls would be extrapolating ("nothing has changed since
we last asked the NTA"), which silently breaks the moment a bus actually
gets held up by traffic, a diversion, or anything else that changes its
real-world delay between polls - the display would keep counting down to
"0 min" as if arrival were guaranteed, even though the add-on has no way of
knowing that until its next poll. Showing the last known value as-is, and
letting `next_update` tell you how fresh it is, is more honest about what
the add-on actually knows.

`next_update` (and `upcoming`) only exist as attributes after the add-on's
first successful publish, so guard each `state_attr()` lookup with an
`{% if %}` rather than assuming it's always present - otherwise Jinja
functions like `as_timestamp()` raise an error on `None` instead of quietly
returning it.

> **Tip:** `upcoming` is republished on every poll, which the
> [recorder](https://www.home-assistant.io/integrations/recorder/) will
> snapshot as attribute history each time. If you'd rather not grow your
> database with repeated copies of the same list, exclude each stop sensor:
> ```yaml
> recorder:
>   exclude:
>     entities:
>       - sensor.tfi_gtfs_8220db004320
> ```

## Known limitations

- Occasionally you may see a route at a stop that doesn't match what TFI's
  own website shows for that same stop. This happens because the add-on
  reads the NTA's raw open transit data directly, while TFI's own site
  applies some extra filtering behind the scenes that isn't part of the
  public data. If you spot this, it's a known quirk of the source data —
  not a sign that something's broken.
- Some scheduled departures don't show up at all if the NTA's live feed
  hasn't published real-time data for them yet (this is more common late at
  night or well ahead of the scheduled time). TFI's own site falls back to
  showing the plain timetable in that case; this add-on doesn't yet -
  tracked below under Roadmap.
- ETAs can be a minute or two behind TFI's own live departures page. TFI's
  site checks for updates every 30 seconds; this add-on checks every 60-90+
  seconds (however you've configured `update_interval_seconds`) because the
  NTA's Fair Usage Policy limits how often a single API key can ask for
  fresh data - and the displayed ETA is the exact value from that last
  check, not a live-ticking countdown (see the note on `minutes_until` in
  the dashboard card section for why). Check the `next_update` time to see
  how fresh the current numbers are.

## Roadmap

- [ ] Luas and rail stop support (the underlying data already works - see
      [Finding your stop](#finding-your-stop))
- [ ] Fall back to the plain static timetable for scheduled departures that
      don't yet have real-time data, matching TFI's own site
- [ ] Configurable log level (debug/info/warning/error), so a user
      troubleshooting an issue can turn on more detailed logging without
      needing a custom build

## License

MIT — see [LICENSE](LICENSE).
