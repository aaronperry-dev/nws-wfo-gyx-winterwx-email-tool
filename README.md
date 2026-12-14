# GYX winter alert scanner

Emails you when NWS Gray (GYX) issues, updates, extends, upgrades, cancels or expires a winter alert for Fryeburg, Maine.

## What it watches

- **Office:** NWS Gray ME (VTEC office KGYX).
- **Where:** forecast zone MEZ012 (Southern Oxford) or county MEC017 (Oxford). Snow Squall Warnings are polygon based, so they are tested against Fryeburg's point (44.0176, -70.9806) instead of the whole county.
- **Alerts (VTEC phenomena):** Winter Storm Watch and Warning (WS), Winter Weather Advisory (WW), Blizzard (BZ), Ice Storm Warning (IS), Extreme Cold Watch and Warning (EC), Cold Weather Advisory (CW), Snow Squall Warning (SQ), plus the retired Wind Chill (WC), Freezing Rain (ZR) and Lake Effect Snow (LE) products in case they appear.
- **Sources, every run:**
  - `api.weather.gov/alerts/active?area=ME` (current alerts)
  - `api.weather.gov/alerts?area=ME&start=...` (the last 6 hours of messages, which catches cancellations and expirations)
  - The CAP file feed at `tgftp.nws.noaa.gov/SL.us008001/DF.xml/DC.cap/` (GYX winter files from the last 6 hours)

  Whichever source sees a message first triggers the email. Messages are deduplicated by CAP identifier, so each one emails once. If one source is down the others still run; the run fails only if every source fails.

## What the email looks like

One email per run, with every new message in it. The subject leads with the most important change, for example `Winter Storm Warning issued for Fryeburg`. Each alert gets the headline, issued, begins, ends and message-expires times in Eastern time, the description (with WHAT, WHERE, WHEN and IMPACTS as labeled lines), the instructions, and links to weather.gov and the raw alert.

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

Examples: `examples/sample_email.html`, `examples/sample_cancel_email.html` and `examples/color_preview.html` (every product's band).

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
2. Select **GYX winter alert scan**, then **Run workflow**, choose `test-email`, and run it. You should get an email whose subject starts with `Test:`.
3. Run it once more with `scan`. This first scan creates `state.json`.

From then on it runs every 5 minutes on its own.

## Options

Set these as repository **variables** (Settings, Secrets and variables, Actions, Variables) or edit the `env:` block in `.github/workflows/scan.yml`:

| Name | Default | What it does |
| --- | --- | --- |
| `SKIP_ACTIONS` | empty | VTEC actions not to email, comma separated. `CON` silences routine "remains in effect" reissues, `EXP` silences expiration notices |
| `ZONES` | `MEZ012,MEC017` | UGC zone and county codes to match |
| `POINT` | `44.0176,-70.9806` | Point used for polygon alerts |
| `NWS_OFFICE` | `GYX` | Issuing office |
| `MAX_AGE_HOURS` | `24` | Never email a message older than this |
| `HISTORY_HOURS` | `6` | How far back the history and CAP feeds look |

Only `SKIP_ACTIONS` is wired to a repository variable in the workflow; add the others to the workflow's `env:` block if you change them.

## Running it yourself

Python 3.9 or newer, standard library only.

```bash
python3 scanner.py --dry-run                 # scan live feeds, print any email, change nothing
python3 scanner.py --test-email --dry-run    # print the sample email
python3 scanner.py --fixture tests/fixtures/sample_winter_storm_warning.xml --now 2026-12-15T12:00:00Z
python3 -m unittest discover -s tests        # offline tests
```

## Things to know

- **Timing:** GitHub starts scheduled runs late when it's busy, often by 5 to 15 minutes and sometimes more. Expect most emails within about 5 to 20 minutes of issuance. For alerts within seconds, an always-on NWWS-OI listener is the faster path.
- **Failures:** if every source fails, or Gmail rejects the login, the run fails and GitHub emails the repo owner about the failed workflow. A message whose email fails to send isn't marked as seen, so the next run tries again.
- **Keepalive:** GitHub turns off schedules in public repos after 60 days without commits. `keepalive.yml` makes a one-line commit on the 1st of each month to prevent that. Alert commits to `state.json` also count.
- **Gmail filter:** emails come from your sending address with the name `GYX winter alerts`. A Gmail filter on that name can mark them important or give them their own notification sound on Android.
