#!/usr/bin/env python3
"""A Telegraf input for iON devices: the iON Circuits relay and the HANblue® meter reader.

Telegraf runs this program with its execd input and signal = "STDIN". At each of
Telegraf's intervals it writes a newline, and the program answers with the device's
latest reading, in InfluxDB line protocol. For a relay, it also passes on the
relay's events as they happen: relays switching, voltage events, power-ups and
clock changes.

    [[inputs.execd]]
      command = ["/opt/ion-telegraf/venv/bin/python", "/opt/ion-telegraf/ion_telegraf.py", "relay", "192.168.1.50"]
      environment = ["ION_PASSCODE=12345678"]
      signal = "STDIN"
      data_format = "influx"

It reaches the devices through the ion-lan package (ion-lan-python), version 0.3,
and only reads them: it never switches a relay or changes a relay group's mode.
Channels and relay groups are named by id, as ion-lan 0.3 names them, never
numbered (ion-lan#7): the points are tagged channel=channel1 and group=group1.
Messages go to stderr with the level prefixes that Telegraf reads: E! for errors,
W! for warnings, I! for information.
"""

import argparse
import json
import logging
import math
import os
import queue
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, TextIO, Union

try:
    from ion_lan import (
        Channel,
        DeviceEvent,
        EventCursor,
        Group,
        HANblue,
        IonLanError,
        MeterReading,
        PowerQualityEvent,
        PowerQualityKind,
        RelayChanged,
        RelayEvent,
        RelayGroup,
        RelayHarmonics,
        RelayReading,
        SmartRelay,
    )
except ImportError as missing:  # no ion-lan, or one from before channel and group ids, such as 0.2
    _found = getattr(sys.modules.get("ion_lan"), "__version__", None)
    _why = f"found {_found}" if _found else str(missing)
    sys.stderr.write(f"E! ion_telegraf.py needs the ion-lan package, version 0.3, which names channels and relay groups by id"
                     f" ({_why}).\n")
    sys.exit(2)

__version__ = "0.3.0"

PASSCODE_VARIABLE = "ION_PASSCODE"
EVENTS_RETRY_SECONDS = 60.0

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

FieldValue = Union[float, int, str]


def report(level: str, message: str) -> None:
    """A message for Telegraf's log, with its level prefix: E!, W! or I!."""
    sys.stderr.write(f"{level} {message}\n")
    sys.stderr.flush()


# InfluxDB line protocol

def _measurement(name: str) -> str:
    return name.replace(",", r"\,").replace(" ", r"\ ")


def _key(text: object) -> str:
    """A tag key, a tag value or a field key."""
    return str(text).replace("\n", " ").replace(",", r"\,").replace("=", r"\=").replace(" ", r"\ ")


def _field_value(value: FieldValue) -> str:
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, int):
        return f"{value}i"
    return repr(value)


def line(measurement: str, tags: Dict[str, object], fields: Dict[str, FieldValue],
         when: Optional[datetime] = None) -> Optional[str]:
    """One point in line protocol, or None without fields. Without `when`, Telegraf
    gives the point the time it gathered it."""
    if not fields:
        return None
    text = _measurement(measurement)
    text += "".join(f",{_key(k)}={_key(v)}" for k, v in sorted(tags.items()) if v is not None and str(v) != "")
    text += " " + ",".join(f"{_key(k)}={_field_value(v)}" for k, v in fields.items())
    if when is not None:
        text += f" {(when - _EPOCH) // timedelta(microseconds=1) * 1000}"
    return text + "\n"


class Fields(dict):  # type: ignore[type-arg]
    """A point's fields. Measured values are always floats, and flags, indexes and
    numbers are integers: InfluxDB refuses a field whose type changes."""

    def number(self, name: str, value: Optional[float]) -> "Fields":
        if value is not None and math.isfinite(float(value)):
            self[name] = float(value)
        return self

    def integer(self, name: str, value: Optional[int]) -> "Fields":
        if value is not None:
            self[name] = int(value)
        return self

    def flag(self, name: str, value: Optional[bool]) -> "Fields":
        if value is not None:
            self[name] = 1 if value else 0
        return self

    def text(self, name: str, value: Optional[str]) -> "Fields":
        if value is not None:
            self[name] = str(value)
        return self


# Points

def _id(member: Union[Channel, Group]) -> str:
    """A channel's or a relay group's id, as the points name it: "channel1", "group1", never a number."""
    return member.value


def relay_reading_lines(serial: str, reading: RelayReading) -> List[str]:
    """One point per channel (its measurements), then one per relay group that exists (its state),
    tagged with their ids. The readings' channels and groups are mappings keyed by id: loop over their values."""
    lines = []
    for channel in reading.channels.values():
        fields = (
            Fields()
            .number("voltage", channel.voltage)
            .number("current", channel.current)
            .number("active_power", channel.active_power)
            .number("apparent_power", channel.apparent_power)
            .number("power_factor", channel.power_factor)
            .number("frequency", channel.frequency)
            .number("energy_imported", channel.energy_imported)
            .number("energy_exported", channel.energy_exported)
            .number("voltage_thd", channel.voltage_thd)
            .number("current_thd", channel.current_thd)
            .flag("relay_on", channel.relay_on)
        )
        tags = {"serial": serial, "channel": _id(channel.channel), "group": _id(channel.group)}
        lines.append(line("ion_smart_relay", tags, fields))
    lines += [line("ion_smart_relay_group", {"serial": serial, "group": _id(group.group)}, group_fields(group))
              for group in reading.groups.values()]
    return [text for text in lines if text]


def group_fields(group: RelayGroup) -> Fields:
    """A relay group's state. Every field is in every point, so the latest point tells the whole state:
    texts are empty and pending_on is left out when there is nothing to say. `channels` lists the
    group's channel ids, such as "channel1,channel2"."""
    return (
        Fields()
        .flag("on", group.on)
        .flag("pending", group.pending is not None)
        .flag("pending_on", group.pending)
        .text("mode", group.mode.value)
        .text("mode_cause", group.mode_cause or "")
        .text("mode_pending", "" if group.mode_pending is None else group.mode_pending.value)
        .flag("locked", group.locked)
        .flag("switchable", group.switchable)
        .text("channels", ",".join(_id(channel) for channel in group.channels))
    )


def relay_harmonics_lines(serial: str, harmonics: RelayHarmonics) -> List[str]:
    """One point per channel and harmonic, tagged with the channel's id and the harmonic's order:
    0 is the DC component, 1 the fundamental."""
    lines = []
    for channel in harmonics.channels.values():
        for harmonic, (voltage, current) in enumerate(zip(channel.voltage, channel.current)):
            tags = {"serial": serial, "channel": _id(channel.channel), "harmonic": harmonic}
            lines.append(line("ion_smart_relay_harmonics", tags, Fields().number("voltage", voltage).number("current", current)))
    return [text for text in lines if text]


def relay_event_lines(serial: str, event: RelayEvent) -> List[str]:
    lines: List[Optional[str]] = []
    if isinstance(event, PowerQualityEvent):
        fields = (
            Fields()
            .number("duration", event.duration)
            .number("voltage", event.voltage)
            .number("steady_state_change", event.steady_state_change)
            .integer("index", event.index)
        )
        if event.kind is PowerQualityKind.OTHER:
            fields.text("raw_type", event.raw_type)
        tags = {"serial": serial, "channel": _id(event.channel), "kind": event.kind.value}
        lines.append(line("ion_smart_relay_power_quality", tags, fields, event.time))
    elif isinstance(event, RelayChanged):
        for change in event.changes:  # the channels that switched; before and after hold all four
            fields = Fields().flag("on", change.on).integer("index", event.index)
            tags = {"serial": serial, "channel": _id(change.channel)}
            lines.append(line("ion_smart_relay_switching", tags, fields, event.time))
    elif isinstance(event, DeviceEvent):
        fields = (
            Fields()
            .integer("index", event.index)
            .text("clock_before", None if event.clock_before is None else event.clock_before.isoformat())
            .text("clock_after", None if event.clock_after is None else event.clock_after.isoformat())
        )
        lines.append(line("ion_smart_relay_device_event", {"serial": serial, "kind": event.kind.value}, fields, event.time))
    return [text for text in lines if text]


def hanblue_lines(device_id: str, reading: MeterReading) -> List[str]:
    tags = {"device_id": device_id}
    meter = (
        Fields()
        .flag("supply_on", reading.supply_on)
        .number("active_power", reading.active_power)
        .number("reactive_power", reading.reactive_power)
        .number("apparent_power", reading.apparent_power)
        .number("current", reading.current)
        .number("power_factor", reading.power_factor)
        .number("frequency", reading.frequency)
        .number("neutral_current", reading.neutral_current)
        .number("energy_imported", reading.energy_imported)
        .number("energy_exported", reading.energy_exported)
        .number("reactive_energy_imported", reading.reactive_energy_imported)
        .number("reactive_energy_exported", reading.reactive_energy_exported)
        .integer("active_tariff", reading.active_tariff)
    )
    lines = [line("ion_hanblue", tags, meter)]
    for phase in reading.phases:
        fields = (
            Fields()
            .number("voltage", phase.voltage)
            .number("current", phase.current)
            .number("active_power", phase.active_power)
            .number("power_factor", phase.power_factor)
        )
        lines.append(line("ion_hanblue_phase", {**tags, "phase": phase.phase}, fields))
    for tariff in reading.tariffs:
        fields = Fields().number("energy_imported", tariff.energy_imported).number("energy_exported", tariff.energy_exported)
        lines.append(line("ion_hanblue_tariff", {**tags, "tariff": tariff.tariff}, fields))
    return [text for text in lines if text]


# Telegraf's requests, the relay's events, and failures

class Ticks:
    """Telegraf's requests for metrics: a newline on stdin at each of its intervals.
    Requests that arrive while a reading is still going count as one."""

    def __init__(self, stream: TextIO) -> None:
        self._wanted = threading.Event()
        self.closed = False
        threading.Thread(target=self._read, args=(stream,), name="telegraf-requests", daemon=True).start()

    def _read(self, stream: TextIO) -> None:
        while stream.readline():
            self._wanted.set()
        self.closed = True  # Telegraf stopped, or closed stdin
        self._wanted.set()

    def next(self) -> bool:
        """Wait for Telegraf's next request. False once Telegraf has closed stdin."""
        self._wanted.wait()
        self._wanted.clear()
        return not self.closed


def sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


class Trouble:
    """Reports a device that fails once, not at every request, and reports when it
    answers again."""

    def __init__(self, host: str, what: str = "", back: str = "answering again.") -> None:
        self._host = host
        self._what = what
        self._back = back
        self._message: Optional[str] = None

    def failed(self, exc: Exception) -> None:
        message = sentence(str(exc) or type(exc).__name__)
        if message != self._message:
            report("E!", f"{self._host}: {self._what}{message}")
        self._message = message

    def recovered(self) -> None:
        if self._message is not None:
            report("I!", f"{self._host}: {self._back}")
        self._message = None


class EventFollower:
    """Follows the relay's events in a thread of its own, so that none is lost
    between Telegraf's requests. While the relay is out of reach, the package keeps
    trying. After any other error, the follower starts again from the last event,
    EVENTS_RETRY_SECONDS later."""

    def __init__(self, relay: SmartRelay, start: Optional[EventCursor]) -> None:
        self._relay = relay
        self._start = start
        self._events: "queue.Queue[RelayEvent]" = queue.Queue()
        self.stopping = False
        threading.Thread(target=self._follow, name="relay-events", daemon=True).start()

    def _follow(self) -> None:
        while not self.stopping:
            try:
                for event in self._relay.events(start=self._start):
                    self._start = event.cursor
                    self._events.put(event)
            except Exception as exc:  # any error: the thread must not end while the program runs
                if self.stopping:
                    return
                report("E!", f"{self._relay.host}: the relay's events stopped: {sentence(str(exc) or type(exc).__name__)}"
                             f" Trying again in {EVENTS_RETRY_SECONDS:.0f} s.")
            time.sleep(EVENTS_RETRY_SECONDS)

    def take(self) -> List[RelayEvent]:
        """The events that came since the last call, in the order the relay logged them."""
        events = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                return events


def load_cursor(path: Optional[str], serial: str) -> Optional[EventCursor]:
    """Where the last run stopped reading the relay's events, from --state-file."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as file:
            saved = json.load(file)
        if saved.get("serial") != serial:
            report("W!", f"{path} is for the relay {saved.get('serial')}, not {serial}: starting with the events from now on.")
            return None
        cursor = EventCursor(int(saved["system"]), int(saved["power_quality"]))
        if min(cursor) < 0:
            raise ValueError("a negative position")
        return cursor
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        report("W!", f"Can't read {path} ({exc}): starting with the events from now on.")
        return None


def save_cursor(path: str, serial: str, cursor: EventCursor) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump({"serial": serial, "system": cursor.system, "power_quality": cursor.power_quality}, file)
    os.replace(temporary, path)


# The devices

class RelaySource:
    def __init__(self, relay: SmartRelay, *, events: bool, state_file: Optional[str], harmonics: bool = False) -> None:
        self._relay = relay
        self._events = events
        self._state_file = state_file
        self._harmonics = harmonics
        self._serial: Optional[str] = None
        self._trouble = Trouble(relay.host)
        self._harmonics_trouble = Trouble(relay.host, "can't read the harmonics: ", "reading the harmonics again.")
        self.follower: Optional[EventFollower] = None

    def gather(self) -> List[str]:
        lines: List[str] = []
        try:
            if self._serial is None:
                self._serial = self._relay.info().serial_number
                if self._events:
                    self.follower = EventFollower(self._relay, load_cursor(self._state_file, self._serial))
            reading = self._relay.read()
        except (IonLanError, OSError) as exc:
            self._trouble.failed(exc)
        else:
            self._trouble.recovered()
            if reading.stale:
                report("W!", f"{self._relay.host}: skipped a reading whose measurements are more than 30 seconds old,"
                             " which points to a fault inside the relay.")
            else:
                lines += relay_reading_lines(self._serial, reading)
                if self._harmonics:
                    lines += self._gather_harmonics(self._serial)
        if self.follower is not None and self._serial is not None:
            last: Optional[EventCursor] = None
            for event in self.follower.take():
                lines += relay_event_lines(self._serial, event)
                last = event.cursor
            if last is not None and self._state_file:
                try:
                    save_cursor(self._state_file, self._serial, last)
                except OSError as exc:
                    report("E!", f"Can't write {self._state_file}: {exc}")
        return lines

    def _gather_harmonics(self, serial: str) -> List[str]:
        try:
            harmonics = self._relay.read_harmonics()
        except (IonLanError, OSError) as exc:
            self._harmonics_trouble.failed(exc)
            return []
        self._harmonics_trouble.recovered()
        return [] if harmonics.stale else relay_harmonics_lines(serial, harmonics)

    def stop(self) -> None:
        if self.follower is not None:
            self.follower.stopping = True


class HANblueSource:
    def __init__(self, hanblue: HANblue) -> None:
        self._hanblue = hanblue
        self._device_id: Optional[str] = None
        self._trouble = Trouble(hanblue.host)

    def gather(self) -> List[str]:
        try:
            if self._device_id is None:
                self._device_id = self._hanblue.info().device_id
            reading = self._hanblue.read()
        except (IonLanError, OSError) as exc:
            self._trouble.failed(exc)
            return []
        self._trouble.recovered()
        return hanblue_lines(self._device_id, reading)

    def stop(self) -> None:
        pass


class _TelegrafLevels(logging.Formatter):
    """The ion-lan package's log messages, with Telegraf's level prefixes."""

    def format(self, record: logging.LogRecord) -> str:
        level = "E!" if record.levelno >= logging.ERROR else "W!" if record.levelno >= logging.WARNING else "I!"
        return f"{level} {record.getMessage()}"


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ion_telegraf.py",
        description="Telegraf input for iON devices: iON Circuits and the HANblue®. Run it from Telegraf's execd input,"
                    " with signal = \"STDIN\".",
        epilog=f"A relay's passcode comes from the environment variable {PASSCODE_VARIABLE}.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    devices = parser.add_subparsers(dest="device", required=True, metavar="DEVICE")
    relay = devices.add_parser("relay", help="an iON Circuits relay (the iON 4-Circuit Smart Relay)")
    relay.add_argument("address", help="the relay's IP address, such as 192.168.1.50")
    relay.add_argument("--port", type=int, help="the relay's port, if it isn't the usual one")
    relay.add_argument("--https", choices=["auto", "on", "off"], default="auto",
                       help="auto (the default) tries HTTPS, then plain HTTP if nothing answers on the HTTPS port")
    relay.add_argument("--ca-cert", metavar="FILE", help="the certificate authority that signed the relay's HTTPS certificate")
    relay.add_argument("--client-cert", metavar="FILE", help="a client certificate, for a relay that asks for one")
    relay.add_argument("--client-key", metavar="FILE", help="that certificate's key")
    relay.add_argument("--no-events", action="store_true", help="readings only, without the relay's events")
    relay.add_argument("--harmonics", action="store_true",
                       help="also the spectrum of each channel's voltage and current, at each interval")
    relay.add_argument("--state-file", metavar="FILE",
                       help="where to keep how far the events have been read, so that a restart carries on from there")
    hanblue = devices.add_parser("hanblue", help="a HANblue® meter reader")
    hanblue.add_argument("address", help="the IP address of the HANblue®, such as 192.168.1.60")
    hanblue.add_argument("--port", type=int, help="the port of the HANblue®, if it isn't the usual one")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = arguments()
    args = parser.parse_args(argv)
    if args.device == "relay" and bool(args.client_cert) != bool(args.client_key):
        parser.error("--client-cert and --client-key go together")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_TelegrafLevels())
    logging.getLogger("ion_lan").addHandler(handler)
    logging.getLogger("ion_lan").setLevel(logging.WARNING)

    client: Union[SmartRelay, HANblue]
    source: Union[RelaySource, HANblueSource]
    try:
        if args.device == "relay":
            https = {"auto": None, "on": True, "off": False}[args.https]
            client = SmartRelay(
                args.address, port=args.port, https=https, passcode=os.environ.get(PASSCODE_VARIABLE) or None,
                ca_cert=args.ca_cert, client_cert=args.client_cert, client_key=args.client_key,
            )
            source = RelaySource(client, events=not args.no_events, state_file=args.state_file, harmonics=args.harmonics)
        else:
            client = HANblue(args.address, port=args.port)
            source = HANblueSource(client)
    except (IonLanError, OSError, ValueError) as exc:
        report("E!", sentence(str(exc)))
        return 2

    ticks = Ticks(sys.stdin)
    try:
        while ticks.next():
            lines = source.gather()
            if lines:
                sys.stdout.write("".join(lines))
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        source.stop()
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
