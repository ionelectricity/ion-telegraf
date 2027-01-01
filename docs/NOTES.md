# Notes: 0.3.0, channels and relay groups by id (December 2026)

Work notes of the December marathon, unit `open-github-issues/integration-ion-telegraf` (kiro-web sampaio96 "December marathon 71a74435", sub-agent telegraf), branch `marathon/integration-ion-telegraf`. The [README](../README.md) describes the input, and its "Upgrading from 0.2" section lists what changes for a user.

## What changed

- **ion-lan 0.3** from [ion-lan-python](https://github.com/ionelectricity/ion-lan-python) (the archived ion-lan repository was split on 2026-12-29). 0.3.0 is ion-lan-python#2, with #3 on top of it (product names in its messages), neither merged yet: the README's two clone commands name #3's branch until they are. It names channels and relay groups by id ([ion-lan#7](https://github.com/ionelectricity/ion-lan/issues/7)) and holds them in mappings keyed by id.
- **Ids in the points.** `channel` tags hold `channel1` to `channel4`, `group` tags `group1` to `group4`, and a group's `channels` field lists ids (`channel1,channel2,channel3`), as ion-node-red v4 (ion-node-red#2) and ion-prometheus-exporter#2 write them. Measurement names, field names, field types and the other tags are unchanged. The README's "Upgrading from 0.2" says what the change of series identity means for queries, dashboards, alerts and Telegraf's filters, with an InfluxQL and a Flux hint for reading old and new points together.
- **Loops over mappings.** `reading.channels`, `reading.groups` and `harmonics.channels` are mappings in 0.3, so the loops take `.values()`. On ion-lan 0.3, main's script looped over the ids and stopped at the first reading (`AttributeError: 'Channel' object has no attribute 'voltage'`). The switching points still come from `RelayChanged.changes`, one per channel that switched; `before` and `after` aren't read.
- **An older ion-lan is refused.** Without 0.3's `Channel` and `Group`, the program exits 2 before it reads a device: `E! ion_telegraf.py needs the ion-lan package, version 0.3, which names channels and relay groups by id (found 0.2.0).`
- **Nothing to configure.** No option, environment variable or line of `telegraf.conf` selects a channel or a group, so none of them needed ids. Users' own Telegraf filters (`tagpass`, `tagdrop`) on `channel` or `group` need them; the README says so.
- **Names.** iON Circuits (the iON 4-Circuit Smart Relay) and HANblue® in the README, the help texts, the docstring and `telegraf.conf`. Identifiers stay: `SmartRelay` and `HANblue` from ion-lan, the `relay` and `hanblue` commands, the measurement names.
- **Version 0.3.0.** The docstring's example command also gets the README's path, `/opt/ion-telegraf/venv/bin/python`.

## How to test

```bash
git clone --recurse-submodules -b marathon/open-github-issues-lan-drivers-product-names https://github.com/ionelectricity/ion-lan-python.git ../ion-lan-python
python3 -m venv .venv && .venv/bin/pip install pytest ruff -e ../ion-lan-python
ION_LAN_SIMULATOR=../ion-lan-python/ion-lan-simulator/simulator/ion_sim.py .venv/bin/python -m pytest
.venv/bin/ruff check .
```

## What was tested (2026-12-31)

- **pytest:** 18 tests pass on Python 3.9.25 (17.8 s) and 3.14.4 (19.3 s), against ion-lan 0.3.0 from ion-lan-python#3's branch at 088fde0, with its ion-lan-simulator submodule at 9245318. ruff 0.17.6 is clean. Before the change, main's 14 tests passed on ion-lan 0.2.0 (the archived ion-lan repository), and 7 of them failed on ion-lan 0.3.0.
- **New tests:** points from readings, harmonics and events built by hand with ion-lan 0.3 carry ids, and each point holds its own channel's or group's values (the readings and harmonics tests fail on main's script). The simulator tests check every point they get for a number where an id belongs. With a stand-in ion-lan that has no ids, the program exits 2 with the message above; the message was also checked by hand with the real ion-lan 0.2.0.
- **Telegraf and InfluxDB:** Telegraf 1.41.0 and InfluxDB 2.10.3 (release tarballs for Linux amd64, with the checksums of their release notes) ran this repository's `telegraf.conf`, with the paths, addresses and ports changed, the interval at 2 s and an `outputs.file` next to the InfluxDB output, against a simulated relay (`--groups 1,1,1,2`) and HANblue®. First main's script on ion-lan 0.2.0 ran for 12 s, then this branch's on ion-lan 0.3.0 for 26 s, into the same bucket. During the second run, group2 tripped (`overvoltage`), channel3 had a dip, and the channels were regrouped to 1,2,2,3.
  - The second run wrote 52 channel points; 32 group points (group1 and group2, then group1 to group3, with group3 showing `mode="fault",mode_cause="overvoltage",locked=1i,channels="channel4"`); the dip, tagged `channel=channel3,kind=dip`, at the relay's time; and the HANblue®'s points. The state file held `{"serial": "SIM00001", "system": 2, "power_quality": 1}`. Telegraf logged no error, only its general warning about strict handling of environment variables.
  - InfluxDB then held both runs as separate series: `channel` values `1` to `4` and `channel1` to `channel4` in `ion_smart_relay`, `group` values `1`, `2`, `group1`, `group2` and `group3` in `ion_smart_relay_group`.
  - The README's hints: InfluxQL `count("voltage")` gave 6 points for `"channel" = '1'`, 13 for `"channel" = 'channel1'`, and 19 for both with `OR`. The README's Flux block, run as written, gave one table per channel, `channel1` to `channel4`, of 19 rows each, in time order.

## What wasn't tested

- A real relay or HANblue®: none was available.
- HTTPS and client certificates through this program: the options go straight to ion-lan, whose own tests cover them. The passcode is tested here.
- InfluxDB 1.x and 3.x.

## Open for Gonçalo

- **One InfluxDB schema for the relay?** ion-telegraf and ion-node-red's formatter now agree on the tag values (`channel1`, `group1`) and on the channel lists, and their HANblue® points have the same names. For the relay they still write the same quantities under different names: measurements (`ion_smart_relay` and `meter_readings`, `ion_smart_relay_group` and `relay_groups`, and so on), the relay's tag (`serial` and `device`), fields (`voltage` and `vrms`, `energy_imported` and `eap`, ...), voltage events (`kind=dip` with `duration` in s, and `type=DIP` with `duration` in ms) and switching (a point per channel, and one `system_events` point with `channel1=ON,...`). The PR lists them all. Choosing one schema is your call; ion-node-red's notes lean to this one, which its HANblue® points already follow.
- **`ion_smart_relay*` measurement names.** They keep the relay's old name, since ion-node-red's formatter has no `ion_circuits` name to match. Renaming them would be one more change of series names, so it is best done with the schema question, if at all.
- **HANblue® field types.** This input writes `supply_on` and `active_tariff` as integers, node-red-contrib-influxdb writes them as floats, so the two writers can't share a bucket. Either side could change.
- **Series identity.** Points written by 0.3 are new series next to 0.2's; there are no users yet, so nothing is migrated.

# Notes: 0.2.0, relay groups

Written 2026-11-30 by the sub-agent "py-readonly" of the Kiro Web thread "November marathon: pip-npm-drivers", on the branch `marathon/pip-npm-drivers`. The README describes the input; this file says what changed, how it was tested, and what is still open.

## What changed

The relay's firmware replaced its build variants and per-channel modes with relay groups (ion-lan 0.2.0). The input follows it, and stays read only:

- `ion_smart_relay` (one point per channel) gets the tag `group` and loses the field `manual`: a channel no longer has a mode of its own.
- New measurement `ion_smart_relay_group`, one point per existing group, tags `serial` and `group`: `on`, `pending`, `pending_on`, `mode`, `mode_cause`, `mode_pending`, `locked`, `switchable` and `channels` (text such as `1,2,3`). Every field is in every point (empty texts, `pending` 0) except `pending_on`, so `last()` in a query always gives the current state rather than a value from an older point.
- `ion_hanblue_phase` gets `power_factor`, which ion-lan 0.2.0 reads.
- Events are as before: `ion_smart_relay_switching` is still per channel, as the relay logs it.
- A stale reading (measurements over 30 s old) is skipped whole, group points included.
- `ion_telegraf.py` is version 0.2.0. Without ion-lan 0.2.0 it exits 2 with `E! ion_telegraf.py needs the ion-lan package, version 0.2.0 or newer`.
- When an installer regroups the channels, the next readings carry the new groups (the package re-reads its group map at once when the set of groups changes, else within a minute). Nothing restarts.

## How to test

```bash
git clone -b marathon/pip-npm-drivers https://github.com/ion-intelligent-electricity/ion-lan.git ../ion-lan
python3 -m venv .venv && .venv/bin/pip install pytest -e ../ion-lan/python
ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py .venv/bin/python -m pytest
```

The tests start the simulator with `--groups 1,1,1,2`, trip a protection, put a group under demand management and in local control, regroup the channels through `/__sim/control`, and check the points at each step. They also check, through the simulator's request counts, that the program sends only reads: device info, the info and live pages, the event logs, `/api/relays/groups`, `/api/relays` and `/api/relays/modes`.

## What was tested (2026-11-30)

- 14 tests pass on Python 3.9.25, 3.11.15 and 3.12.13, against ion-lan's branch at ae3e533; ruff is clean.
- A real Telegraf 1.40.3 (release tarball, Linux amd64) ran this repository's `telegraf.conf` for 30 s, with the paths and ports changed and `outputs.file` in place of InfluxDB, against a simulated relay (`--groups 1,1,1,2`) and HANblue. Halfway through, group 2 tripped (`overvoltage`), channel 3 had a dip, and the channels were regrouped to 1,2,2,3. The output had 166 points: 40 channel points, 25 group points (groups 1 and 2 before the regroup, then 1, 2 and 3, with group 3 showing `mode="fault",mode_cause="overvoltage",locked=1i`), the dip at the relay's time, and the HANblue's points. The state file held `{"serial": "SIM00001", "system": 2, "power_quality": 1}`. Telegraf logged no error.
- Telegraf 1.40.3's strict handling of environment variables (the default since 1.38) turns `${ION_RELAY_PASSCODE:-}` into an empty string when the variable is unset, and into its value when set: checked with a small execd command that echoes the variable.

## What wasn't tested

- A real relay or HANblue: none was available.
- InfluxDB itself: the Telegraf run wrote to a file. The field types (floats, integers, texts) are the ones InfluxDB keeps per field.
- HTTPS and client certificates through this program: the options go straight to ion-lan, whose own tests cover them. The passcode is tested here.

## Open for Gustavo

- **Schema change.** Dashboards built on 0.1.0's `manual` field have to read the group's `mode` instead. Nothing was released, so there is no migration. The October question still stands: the input uses ion-lan's names, not the older InfluxDB schema of the Node-RED formatter and the Notion integration guide.
- **`group` as a tag on channel points.** That is what the brief asked for. A consequence: when an installer moves a channel to another group, the channel's points start a new series in InfluxDB. If you'd rather keep one series per channel, `group` could be a field instead.
- **An `inputs.http` template** (the October brief's first idea) still waits for a public read API.
