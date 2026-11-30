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
