# iON devices for Telegraf

A [Telegraf](https://www.influxdata.com/time-series-platform/telegraf/) input for iON Circuits (the iON 4-Circuit Smart Relay) and the HANblue® meter reader, over your local network. Telegraf asks each device for a reading at every interval, and can write the readings and the relay's events to InfluxDB or to any other output it supports. You need neither Node-RED nor an MQTT broker.

The repository holds two files:

- `ion_telegraf.py`, a small program that Telegraf runs with its [execd input](https://github.com/influxdata/telegraf/tree/master/plugins/inputs/execd). It reaches the devices through the ion-lan Python package from [ion-lan-python](https://github.com/ionelectricity/ion-lan-python), so it works over plain HTTP or HTTPS, with the relay's passcode and with client certificates. When the devices' local API changes, the package changes, and this configuration stays the same.
- `telegraf.conf`, a configuration with one input for a relay, one for a HANblue® and an InfluxDB output.

The input only reads. It never switches a relay or changes a relay group's mode: use the iON app, or the ion-lan package, for that.

## Requirements

- Telegraf 1.32 or newer. Older versions from 1.28 work too, but log every message from the program as an error.
- Python 3.9 or newer on the computer that runs Telegraf, with the ion-lan package, version 0.3 (`ion-lan>=0.3,<0.4`), which names channels and relay groups by id. With an older one, the program stops at once and says which version it found.
- Devices that this computer can reach on the network. Use their IP addresses: names that end in `.local` don't resolve on every network.

## Install

These steps are for Linux, with Telegraf's `.deb` or `.rpm` package. They put the program and its own Python environment in `/opt/ion-telegraf`:

```bash
sudo mkdir -p /opt/ion-telegraf
sudo cp ion_telegraf.py /opt/ion-telegraf/
sudo python3 -m venv /opt/ion-telegraf/venv
sudo /opt/ion-telegraf/venv/bin/pip install "ion-lan>=0.3,<0.4"
```

The ion-lan package isn't on PyPI yet. Until it is, install it from its repository, [ion-lan-python](https://github.com/ionelectricity/ion-lan-python), instead of the last line:

```bash
git clone -b marathon/open-github-issues-lan-drivers-product-names https://github.com/ionelectricity/ion-lan-python.git
sudo /opt/ion-telegraf/venv/bin/pip install ./ion-lan-python
```

Version 0.3 is on that branch until ion-lan-python#2 and #3 are merged; then leave out `-b marathon/open-github-issues-lan-drivers-product-names`.

Check that the program reads your device. It prints a reading when it gets a newline, and stops when its input ends:

```bash
(echo; sleep 5) | /opt/ion-telegraf/venv/bin/python /opt/ion-telegraf/ion_telegraf.py relay 192.168.1.50
(echo; sleep 5) | /opt/ion-telegraf/venv/bin/python /opt/ion-telegraf/ion_telegraf.py hanblue 192.168.1.60
```

For a relay with a passcode, add the passcode right after the `|`, as in `| ION_PASSCODE=12345678 /opt/ion-telegraf/venv/bin/python ...`.

## Configure Telegraf

1. Copy the two `[[inputs.execd]]` blocks from `telegraf.conf` into a file of Telegraf's, such as `/etc/telegraf/telegraf.d/ion.conf`. Keep one block per device: copy the relay's block for each relay, and the block of the HANblue® for each HANblue®.
2. Put each device's IP address in its block. Give each relay its own state file, as in the example.
3. If a relay asks for a passcode, set it in `/etc/default/telegraf`, which Telegraf's packages read at start, so that it stays out of the configuration:

   ```bash
   ION_RELAY_PASSCODE=12345678
   ```

   With several relays, give each block a variable of its own, such as `ION_PASSCODE=${KITCHEN_RELAY_PASSCODE:-}`.
4. Restart Telegraf, for example with `sudo systemctl restart telegraf`.

`telegraf.conf` also works on its own, with `telegraf --config telegraf.conf`. Its InfluxDB output reads its address, token, organisation and bucket from the variables `INFLUX_URL`, `INFLUX_TOKEN`, `INFLUX_ORG` and `INFLUX_BUCKET`.

The program takes the device first, then its address, then options:

```text
ion_telegraf.py relay ADDRESS [options]
ion_telegraf.py hanblue ADDRESS [--port PORT]
```

| Option | For a relay |
|---|---|
| `--port PORT` | The device's port, if it isn't the usual one |
| `--https auto`, `on` or `off` | `auto`, the default, uses HTTPS, or plain HTTP when nothing answers on the HTTPS port. `on` uses HTTPS only, `off` plain HTTP only. |
| `--ca-cert FILE` | The certificate authority that signed the relay's HTTPS certificate |
| `--client-cert FILE` and `--client-key FILE` | A client certificate and its key, for a relay that only accepts clients with a certificate |
| `--no-events` | Only readings, without the relay's events |
| `--harmonics` | Also the spectrum of each channel's voltage and current, at each interval: 204 points per relay |
| `--state-file FILE` | Where the program keeps how far it has read the relay's events, so that it carries on from there after a restart. Telegraf must be able to write to the file's folder, as it can to `/var/lib/telegraf` when it was installed from its packages. |

The relay's passcode comes from the environment variable `ION_PASSCODE`, which the `environment` line in the relay's block sets. The program doesn't take it as an option, because other users of the computer can read a program's options.

<!-- TODO(sampaio96): say where installers get the CA file and client certificates. -->

## Metrics

Measured values are always floats, flags, indexes and tariff numbers are integers, and modes are text, so a field never changes type in InfluxDB. Flags are 1 or 0, not booleans, so that queries can average and add them. Telegraf adds its `host` tag to every point.

Channels and relay groups are named by id, as the ion-lan package names them: `channel1` to `channel4` and `group1` to `group4`. Phases, tariffs and harmonics keep their numbers.

### iON Circuits readings

`ion_smart_relay`, one point per channel at each interval. Tags: `serial`, the relay's serial number; `channel`, the channel's id, `channel1` to `channel4`; and `group`, the id of the relay group the channel is in, `group1` to `group4`. The points carry no time of their own: Telegraf gives them the time it gathered them.

| Field | Value |
|---|---|
| `voltage` | RMS voltage, in V |
| `current` | RMS current, in A |
| `active_power` | Active power, in W. It's negative while the channel exports, for example behind a solar inverter. |
| `apparent_power` | Apparent power, in VA |
| `power_factor` | -1 to 1, negative while the channel exports |
| `frequency` | Frequency, in Hz |
| `energy_imported`, `energy_exported` | The channel's energy counters, in Wh |
| `voltage_thd`, `current_thd` | Total harmonic distortion of the voltage and of the current, as a ratio: 0.05 is 5 % |
| `relay_on` | 1 while the channel's relay is on, so that power flows, and 0 while it's off |

The program skips a reading whose measurements are more than 30 seconds old, which points to a fault inside the relay, and logs a warning. It skips that reading's group points too.

### iON Circuits relay groups

The relay switches its channels in relay groups. Each channel is in one group, the channels of a group switch together, and each group has a mode that says what drives it. An installer sets the groups up; as the relay leaves the factory, each channel is a group of its own.

`ion_smart_relay_group`, one point per group that exists at each interval, after the channels' points. Tags: `serial` and `group`, the group's id, `group1` to `group4`. Every point carries every field below except `pending_on`, so the latest point of a group tells its whole state.

| Field | Value |
|---|---|
| `on` | 1 while the group's relays are on, 0 while they're off |
| `pending` | 1 while a switch command is still under way, 0 otherwise |
| `pending_on` | The state that command moves the group to, 1 or 0. Only while `pending` is 1. |
| `mode` | What drives the group, as text: see below |
| `mode_cause` | Why demand management acted (such as `demandcontrol`) or which protection tripped (such as `overvoltage`), as the relay names it; empty otherwise |
| `mode_pending` | The mode a mode change is on its way to; empty while no change is under way |
| `locked` | 1 while the group is locked: a protection tripped, or someone switched it by hand on the panel. It takes no command until it is released. |
| `switchable` | 1 while the group takes switch commands, 0 otherwise |
| `channels` | The ids of the group's channels, as text such as `channel1,channel2,channel3` |

| `mode` | What drives the group |
|---|---|
| `schedule` | The relay's schedule |
| `manual_override` | Switch commands, from the iON app or another client |
| `managed` | The relay's demand management, within the limits it was given |
| `schedule_override` | A switch command on top of the schedule, until the schedule's next event (only on firmware built for it) |
| `timetable` | The measuring chip's own timetable |
| `local_control` | Someone switched the group by hand on the panel. Locked. |
| `fault` | A protection tripped; `mode_cause` says which. Locked. |
| `unknown` | A mode the ion-lan package doesn't know |

When an installer regroups the channels, the new groups show within a minute: the channels' `group` tags change, a group that no longer has channels gets no more points, and a new group starts getting them. The program keeps running.

### iON Circuits harmonics

`ion_smart_relay_harmonics`, with `--harmonics`: one point per channel and harmonic at each interval, 204 points per relay. Tags: `serial`, `channel` (`channel1` to `channel4`) and `harmonic` (0 to 50: 0 is the DC component, 1 the fundamental). Like the readings, the points carry no time of their own, and stale ones are skipped.

| Field | Value |
|---|---|
| `voltage`, `current` | The magnitude of that harmonic in the channel's voltage or current, on the relay's own scale from 0 to 1. Divide it by the same channel's harmonic 1 to get it as a share of the fundamental. |

### iON Circuits events

A thread of the program follows the relay's event logs, so no event is lost between Telegraf's intervals. Each event becomes a point at the time the relay logged it, and reaches Telegraf at the next interval. Every event point has the tag `serial` and the field `index`, the event's number in the relay's log.

| Measurement | Tags | Fields |
|---|---|---|
| `ion_smart_relay_power_quality`: a voltage event on one channel | `channel`, the channel's id, and `kind`: `interruption`, `dip`, `swell`, `rapid_voltage_change` or `other` | `duration` in seconds; `voltage` in V, which is the residual voltage of a dip or an interruption, the peak of a swell, or the largest change of a rapid voltage change; `steady_state_change`, the difference between the steady voltages before and after, in V; `raw_type`, the relay's name for an event of the kind `other` |
| `ion_smart_relay_switching`: one point for each channel that switched, for whatever reason: a command, the schedule, demand management, a switch on the panel or a protection | `channel`, the id of the channel that switched | `on`: 1 if the channel switched on, 0 if it switched off |
| `ion_smart_relay_device_event`: the relay powered up, or its clock was set or synchronised | `kind`: `power_up`, `clock_changed`, `clock_synchronized` or `other` | `clock_before` and `clock_after`, ISO 8601 times, when the relay logged them |

The program passes on the events that the relay logs from the time it first reaches the relay. With `--state-file`, it saves how far it has read after each interval with events, and a restart carries on from there, including the events that the relay logged while the program wasn't running. The relay keeps its latest 4096 system events and 1024 voltage events.

### HANblue® readings

The HANblue® reports what the meter sent it when it last read the meter. A field is left out when the meter doesn't report it. Every point has the tag `device_id`, the ID of the HANblue® in the iON cloud, usually its MAC address.

| Measurement | Tags | Fields |
|---|---|---|
| `ion_hanblue`: the whole installation | | `supply_on`, 1 while the meter's own breaker lets power through; `active_power` in W, negative while exporting; `reactive_power` in var; `apparent_power` in VA; `current` in A, summed over the phases; `power_factor`, 0 to 1; `frequency` in Hz; `neutral_current` in A; `energy_imported` and `energy_exported` in Wh, the meter's counters over all tariffs; `reactive_energy_imported` and `reactive_energy_exported` in varh; `active_tariff`, the tariff in force, numbered from 1 |
| `ion_hanblue_phase`: each phase the meter reports | `phase`, 1 to 3 | `voltage` in V, `current` in A, `active_power` in W, `power_factor`, 0 to 1 |
| `ion_hanblue_tariff`: each tariff the meter reports | `tariff`, numbered from 1 | `energy_imported` and `energy_exported` in Wh |

## Messages

The program writes its messages to Telegraf's log, as errors, warnings or information.

- A device that doesn't answer, or that refuses the passcode or the certificate, is logged once as an error, and again only when the error changes. A message says when it answers again.
- If the relay's events stop because of an error that waiting doesn't fix, the program logs it and starts following them again a minute later, from the last event it passed on.
- If the program itself stops, Telegraf starts it again after the input's `restart_delay`, 10 seconds by default.
- Without the ion-lan package, or with one older than 0.3, the program stops at once with an error that says what it found, such as `E! ion_telegraf.py needs the ion-lan package, version 0.3, which names channels and relay groups by id (found 0.2.0).`

## Upgrading from 0.2

Version 0.3 of the input runs on version 0.3 of the ion-lan package, which names channels and relay groups by id instead of numbering them ([ion-lan#7](https://github.com/ionelectricity/ion-lan/issues/7)), and its points name them the same way. Install ion-lan 0.3 with it, as in [Install](#install).

| What | 0.2 | 0.3 |
|---|---|---|
| `channel` tag of `ion_smart_relay`, `ion_smart_relay_harmonics`, `ion_smart_relay_power_quality` and `ion_smart_relay_switching` | `1` to `4` | `channel1` to `channel4` |
| `group` tag of `ion_smart_relay` and `ion_smart_relay_group` | `1` to `4` | `group1` to `group4` |
| `channels` field of `ion_smart_relay_group` | `1,2,3` | `channel1,channel2,channel3` |
| ion-lan package | 0.2.0 or newer, from the archived ion-lan repository | 0.3 (`ion-lan>=0.3,<0.4`), from [ion-lan-python](https://github.com/ionelectricity/ion-lan-python) |

Measurement names, field names, field types and the other tags stay as they were: `serial`, `harmonic`, `kind`, and the `device_id`, `phase` and `tariff` of the HANblue® points.

Tag values are part of a series' identity, so InfluxDB keeps the points written by 0.3 in new series, next to those of 0.2. A query, dashboard or alert that names a channel or a group by number, such as `channel = '1'`, finds only the points from before the upgrade: name the id instead, `channel = 'channel1'`. One that groups by `channel` or `group` shows the old and the new series apart. Telegraf's own filters on these tags, such as `tagpass` and `tagdrop`, also need the ids: `channel = ["channel1"]`. To read a channel's points from before and after the upgrade together, match both values, as in InfluxQL: `WHERE "channel" = '1' OR "channel" = 'channel1'`. In Flux, rename the old values as you read them, and the points of each channel from before and after the upgrade come in one table (write your bucket's name):

```flux
from(bucket: "telegraf")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "ion_smart_relay" and r._field == "active_power")
  |> map(fn: (r) => ({r with channel: if r.channel =~ /^[1-4]$/ then "channel" + r.channel else r.channel}))
  |> group(columns: ["serial", "channel"])
  |> sort(columns: ["_time"])
```

## Tests

The tests run the program the way Telegraf does, against the simulated devices of [ion-lan-simulator](https://github.com/ionelectricity/ion-lan-simulator), which [ion-lan-python](https://github.com/ionelectricity/ion-lan-python) has as a git submodule. They need Python 3.9 or newer. Get ion-lan-python with its submodule next to this repository, then run the tests and the linter in this repository's folder:

```bash
git clone --recurse-submodules -b marathon/open-github-issues-lan-drivers-product-names https://github.com/ionelectricity/ion-lan-python.git ../ion-lan-python
python3 -m venv .venv
.venv/bin/pip install pytest ruff -e ../ion-lan-python
ION_LAN_SIMULATOR=../ion-lan-python/ion-lan-simulator/simulator/ion_sim.py .venv/bin/python -m pytest
.venv/bin/ruff check .
```

ion-lan 0.3 is on that branch until ion-lan-python#2 and #3 are merged; then leave out `-b marathon/open-github-issues-lan-drivers-product-names`. Without `ION_LAN_SIMULATOR`, only the tests that need no device run. The tests also check that the program sends the relay nothing but reads.

Neither the program nor the configuration has been tried with a real relay or HANblue® yet. [docs/NOTES.md](docs/NOTES.md) says what was tried, and how.

## Licence

[GNU Affero General Public License v3.0](LICENSE).
