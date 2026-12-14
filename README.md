# GYX winter alert scanner

Emails you when NWS Gray (GYX) issues, updates, extends, upgrades, cancels or expires a winter alert for western and southern Maine or central and southern New Hampshire. Each email says whether Fryeburg, Maine is in the alert.

## What it watches

- **Office:** NWS Gray ME (VTEC office KGYX).
- **Where:** any of these forecast zones, or for county based products such as Snow Squall Warnings, their counties:
  - Western Maine: Northern and Southern Oxford, Northern and Southern Franklin (MEZ007, MEZ012, MEZ008, MEZ013).
  - Southern Maine: Interior and Coastal York, Central Interior Cumberland, Interior Cumberland Highlands, Coastal Cumberland, Androscoggin, Sagadahoc (MEZ018, MEZ023, MEZ019, MEZ033, MEZ024, MEZ020, MEZ025).
  - Central and southern New Hampshire: every GYX zone south of Coos County (NHZ003 to NHZ015).
  - Left out: Coos County NH, Somerset, Kennebec, Lincoln, Knox and Waldo. Change the list with the `ZONES` variable.
- **Fryeburg:** an alert includes Fryeburg when it lists zone MEZ012 or county MEC017, or for a Snow Squall Warning, when its polygon covers Fryeburg's point (44.0176, -70.9806). The email says so either way.
- **Alerts (VTEC phenomena):** Winter Storm Watch and Warning (WS), Winter Weather Advisory (WW), Blizzard (BZ), Ice Storm Warning (IS), Extreme Cold Watch and Warning (EC), Cold Weather Advisory (CW), Snow Squall Warning (SQ), plus the retired Wind Chill (WC), Freezing Rain (ZR) and Lake Effect Snow (LE) products in case they appear.
- **Sources, every run:**
  - `api.weather.gov/alerts/active?area=ME,NH` (current alerts)
  - `api.weather.gov/alerts?area=ME,NH&start=...` (the last 6 hours of messages, which catches cancellations and expirations)
  - The CAP file feed at `tgftp.nws.noaa.gov/SL.us008001/DF.xml/DC.cap/` (GYX winter files from the last 6 hours)

  Whichever source sees a message first triggers the email. Messages are deduplicated by CAP identifier, so each one emails once. If one source is down the others still run; the run fails only if every source fails.

## What the email looks like

One email per run, with every new message in it. The subject leads with the most important change, for example `Winter Storm Warning issued for Fryeburg` when Fryeburg is included, or `Winter Storm Warning issued for Coastal York, Coastal Cumberland and 1 more` when it isn't. Each alert opens with a line saying whether Fryeburg is in it. Each alert gets the headline, issued, begins, ends and message-expires times in Eastern time, the description (with WHAT, WHERE, WHEN and IMPACTS as labeled lines), the instructions, and links to weather.gov and the raw alert.

### Map

Each alert in the email gets a map of its area, embedded inline so it shows in the Gmail app without tapping anything.

- **Polygon alerts** (Snow Squall Warnings and anything else that carries a polygon) are drawn from the alert's own polygon.
- **Zone alerts** (most winter products) shade the forecast zones in the alert's UGC list, or its counties when it lists counties only.
- The background is shaded terrain relief, tinted with an elevation color ramp (green lowlands, tan hills, brown mountains, light gray summits) and lightened so the alert color stands out. Lakes and ocean are light blue. County lines, state lines, state highways and interstates are drawn on top. State highways are thinner and lighter gray than the interstates. Each interstate gets an Interstate shield drawn in the Google Maps style (white rim, red band, blue field, bold white numerals), with a wider shield for three digit routes. State highways get the Google Maps state route shield (a white rounded box with black numerals), up to 8 per map.
- The alert area is shaded in the product's NWS color, see-through so the terrain still shows, with a dark edge and a white halo around it so it reads on any background. Up to 30 towns are labeled in a regular weight with a thin white outline, and Fryeburg is marked in bold. Cancelled, upgraded and expiring messages are shaded gray.
- The bottom right corner credits aaronperry-dev.github.io.
- County and state lines come from the zone file; along the coast, where the county outline is the shoreline, the line is left off because the terrain image already shows the coast.
- The box in the top left corner names the product and lists when it was issued, when it starts and when it ends, in Eastern time (for example Tue 12/15 7:00 PM EST). A cancelled or upgraded alert shows when that message was issued and its status in place of the start and end times. Town labels stay clear of this box.
- Zone, county and state outlines come from `basemap/gyx_basemap.json`, built once from api.weather.gov zone geometry by `tools/build_basemap.py` (all GYX forecast zones, and every county in ME, NH, VT and MA). A zone that isn't in that file is fetched from api.weather.gov when needed.
- Towns come from `basemap/towns.json`, built by `tools/build_towns.py` from the NWS place list that api.weather.gov uses for forecast points, plus Mount Washington. Each town has a rank: cities and regional hubs are labeled first, then state route shields, then other towns nearest Fryeburg. A label is moved to the right, left, above, below or a corner of its dot, and a town is left off when no spot is clear, so labels never overlap each other, the highway shields, the legend or the credit. Fryeburg is always labeled. Small villages that aren't in the NWS place list, such as Lovell or Brownfield, don't appear.
- Terrain and water come from `basemap/terrain.jpg`, built once by `tools/build_terrain.py` from AWS Terrain Tiles (USGS 3DEP elevation in the US, Canadian CDEM across the border, bathymetry offshore; https://registry.opendata.aws/terrain-tiles/). Lakes are the areas 3DEP flattens to one height, plus Natural Earth 1:10m lakes (public domain) for the largest lakes. Ponds smaller than about half a kilometer across don't show.
- Map text uses DejaVu Sans from the `fonts` folder (free to share, license in `fonts/DEJAVU-LICENSE.txt`), so the map looks the same on GitHub's servers as on your computer.
- Interstates and state highways come from `basemap/interstates.json`, built by `tools/build_roads.py` from Natural Earth 1:10m roads (public domain). Their lines are generalized, so they can sit a few hundred meters off the real road. Natural Earth keeps only the main state routes, so some smaller ones (for example ME 113 and ME 5) are missing, and US routes such as US 302 are not drawn.
- The map needs Pillow, which the workflow installs. If Pillow is missing or a map can't be drawn, the email still goes out without it. Set the `MAPS` variable to `off` to stop adding maps.

Example maps: `examples/sample_email_map1.png` (zone based), `examples/sample_email_map2.png` (snow squall polygon) and `examples/sample_cancel_email_map1.png` (cancellation).

### Colors

Each alert's header band uses its official NWS hazard color from https://www.weather.gov/help-map, set with both a `bgcolor` attribute and inline style so the Gmail Android app keeps it. Text on the band is black or white, whichever reads better on that color. Cancelled, upgraded and expiring messages get a neutral gray band with a thin strip of the product's own color under it. When several changes arrive together they're ordered by action, then by NWS display priority.

| Product | NWS color | Hex |
| --- | --- | --- |
| Blizzard Warning | Orangered | #FF4500 |
| Snow Squall Warning | Mediumvioletred | #C71585 |
| Ice Storm Warning | Darkmagenta | #8B008B |
| Winter Storm Warning | Hotpink | #FF69B4 |
| Lake Effect Snow Warning | Darkcyan | #008B8B |
| Extreme Cold Warning | Blue | #0000FF |
| Winter Weather Advisory | Mediumslateblue | #7B68EE |
| Cold Weather Advisory | Paleturquoise | #AFEEEE |
| Winter Storm Watch | Steelblue | #4682B4 |
| Extreme Cold Watch | CadetBlue | #5F9EA0 |

Retired products (Wind Chill, Freezing Rain Advisory, Blizzard Watch, Lake Effect Snow Watch and Advisory) keep their last official NWS colors. All colors live in one table, `NWS_HAZARD_COLORS`, in `scanner.py`.

Examples (open them from the `examples` folder so the maps load): `examples/sample_email.html`, `examples/sample_cancel_email.html` and `examples/color_preview.html` (every product's band).

The first time it runs it records what is already out and only emails alerts that are still in effect, so you won't get a pile of old messages.

## Setup

### 1. Create a Gmail app password

App passwords need 2-Step Verification on the Google account that will send the email.

1. Go to https://myaccount.google.com/apppasswords (sign in to the sending account).
2. Name it `gyx-winter-alert-scanner` and select **Create**.
3. Copy the 16-character password. You'll paste it into GitHub next and won't see it again.

### 2. Create the repository

1. On GitHub, create a new repository, for example `gyx-winter-alert-scanner`.
2. Make it **public**. A 5-minute schedule runs about 8,600 job-minutes a month, which is free on public repos but well past the 2,000 free minutes a month for private repos. Nothing private is in the repo: the address and password live in secrets, and `state.json` only holds NWS alert IDs.
3. Upload everything in this folder, keeping the layout (including the hidden `.github/workflows` folder):

```
scanner.py
alert_map.py
requirements.txt
basemap/gyx_basemap.json
basemap/towns.json
basemap/terrain.jpg
basemap/terrain.json
basemap/interstates.json
tools/build_basemap.py
tools/build_towns.py
tools/build_terrain.py
tools/build_roads.py
fonts/DejaVuSans.ttf
fonts/DejaVuSans-Bold.ttf
fonts/DEJAVU-LICENSE.txt
README.md
.gitignore
.github/workflows/scan.yml
.github/workflows/keepalive.yml
tests/test_scanner.py
tests/fixtures/...
examples/...
```

From a terminal in this folder:

```bash
git init -b main
git add .
git commit -m "GYX winter alert scanner"
git remote add origin https://github.com/YOUR-USERNAME/gyx-winter-alert-scanner.git
git push -u origin main
```

### 3. Add the secrets

In the repo, go to **Settings**, then **Secrets and variables**, then **Actions**, then **New repository secret**, and add:

| Secret | Value |
| --- | --- |
| `GMAIL_ADDRESS` | The Gmail address that sends the alerts |
| `GMAIL_APP_PASSWORD` | The 16-character app password from step 1 |
| `ALERT_RECIPIENT` | Where alerts go. Separate several addresses with commas |

### 4. Allow the workflow to save its state

**Settings**, then **Actions**, then **General**, then **Workflow permissions**: choose **Read and write permissions** and save. The scan commits `state.json` after each new message so it never emails the same message twice.

### 5. Test it

1. Open the **Actions** tab and enable workflows if GitHub asks.
2. Select **GYX winter alert scan**, then **Run workflow**, choose `test-email`, and run it. You should get an email whose subject starts with `Test:`, with a sample map. If the map can't be drawn, the test email says why in its first paragraph and the run log shows a yellow warning, for example when `alert_map.py`, the `basemap` folder or Pillow is missing from the repo.
3. Run it once more with `scan`. This first scan creates `state.json`.

From then on it runs every 5 minutes on its own.

## Options

Set these as repository **variables** (Settings, Secrets and variables, Actions, Variables) or edit the `env:` block in `.github/workflows/scan.yml`:

| Name | Default | What it does |
| --- | --- | --- |
| `SKIP_ACTIONS` | empty | VTEC actions not to email, comma separated. `CON` silences routine "remains in effect" reissues, `EXP` silences expiration notices |
| `ZONES` | the area above | UGC zone and county codes to match, comma separated |
| `AREA_NAME` | `western and southern Maine and central and southern New Hampshire` | How the email footer names the area |
| `HOME_ZONES` | `MEZ012,MEC017` | Zones and counties that count as Fryeburg |
| `STATE_AREA` | `ME,NH` | States asked of api.weather.gov |
| `POINT` | `44.0176,-70.9806` | Point used for polygon alerts |
| `NWS_OFFICE` | `GYX` | Issuing office |
| `MAX_AGE_HOURS` | `24` | Never email a message older than this |
| `HISTORY_HOURS` | `6` | How far back the history and CAP feeds look |
| `MAPS` | `on` | `off` sends emails without the area map |

Only `SKIP_ACTIONS`, `MAPS`, `ZONES` and `AREA_NAME` are wired to a repository variable in the workflow; add the others to the workflow's `env:` block if you change them.

## Running it yourself

Python 3.9 or newer. The scanner itself is standard library only; the map needs Pillow (`pip install -r requirements.txt`). On GitHub Actions the workflow installs Pillow, and if that step fails the scanner installs it once itself before drawing the map. Set `AUTO_INSTALL_PILLOW=1` to allow the same anywhere else.

```bash
python3 scanner.py --dry-run                 # scan live feeds, print any email, change nothing
python3 scanner.py --test-email --dry-run    # print the sample email
python3 scanner.py --fixture tests/fixtures/sample_winter_storm_warning.xml --now 2026-12-15T12:00:00Z
python3 -m unittest discover -s tests        # offline tests
python3 tools/build_basemap.py               # rebuild the zone and county outlines (only if NWS redraws zones)
python3 tools/build_towns.py                 # rebuild the town list (takes about 10 minutes)
python3 tools/build_terrain.py               # rebuild the terrain image (needs numpy, downloads about 30 MB)
python3 tools/build_roads.py                 # rebuild the interstates (interstates and state highways; downloads about 50 MB)
```

## Things to know

- **Timing:** GitHub starts scheduled runs late when it's busy, often by 5 to 15 minutes and sometimes more. Expect most emails within about 5 to 20 minutes of issuance. For alerts within seconds, an always-on NWWS-OI listener is the faster path.
- **Failures:** if every source fails, or Gmail rejects the login, the run fails and GitHub emails the repo owner about the failed workflow. A message whose email fails to send isn't marked as seen, so the next run tries again.
- **Keepalive:** GitHub turns off schedules in public repos after 60 days without commits. `keepalive.yml` makes a one-line commit on the 1st of each month to prevent that. Alert commits to `state.json` also count.
- **Gmail filter:** emails come from your sending address with the name `GYX winter alerts`. A Gmail filter on that name can mark them important or give them their own notification sound on Android.
