"""Tests of ion_telegraf.py: its line protocol, and the program against the ion-lan simulator.

The simulator tests run only when ION_LAN_SIMULATOR names simulator/ion_sim.py in
the ion-lan repository. They run the program as Telegraf's execd input does: a
newline on stdin asks for metrics, and closing stdin stops it.

    ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py python -m pytest
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ion_lan import RelayGroup, RelayMode  # noqa: E402

import ion_telegraf  # noqa: E402
from ion_telegraf import Fields, group_fields, line  # noqa: E402

PROGRAM = ROOT / "ion_telegraf.py"
SIMULATOR = os.environ.get("ION_LAN_SIMULATOR")
needs_simulator = pytest.mark.skipif(not SIMULATOR, reason="ION_LAN_SIMULATOR names no simulator script")

Point = Tuple[str, Dict[str, str], Dict[str, str], Optional[int]]


def split(text: str, separator: str) -> List[str]:
    """Split line protocol on `separator`, but not inside a quoted string or after a backslash."""
    parts, current, quoted, escaped = [], "", False, False
    for char in text:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char == separator and not quoted:
            parts.append(current)
            current = ""
            continue
        current += char
    return parts + [current]


def parse(text: str) -> Point:
    """One line of line protocol. Field values stay as written: 230.0, 1i, "text"."""
    parts = split(text.rstrip("\n"), " ")
    assert len(parts) in (2, 3), text
    measurement, *tags = split(parts[0], ",")
    fields = dict(field.split("=", 1) for field in split(parts[1], ","))
    return measurement, dict(tag.split("=", 1) for tag in tags), fields, int(parts[2]) if len(parts) == 3 else None


# Line protocol

def test_line_protocol_types_and_escaping() -> None:
    fields = Fields().number("voltage", 230).integer("index", 7).flag("on", True).text("note", 'say "hi" \\ bye')
    assert fields == {"voltage": 230.0, "index": 7, "on": 1, "note": 'say "hi" \\ bye'}
    text = line("my measure,x", {"b": "two words", "a": "k=v,w", "empty": "", "none": None}, fields)
    assert text == ('my\\ measure\\,x,a=k\\=v\\,w,b=two\\ words '
                    'voltage=230.0,index=7i,on=1i,note="say \\"hi\\" \\\\ bye"\n')


def test_line_protocol_leaves_out_missing_values_and_points() -> None:
    assert Fields().number("a", None).number("b", float("nan")).number("c", float("inf")).integer("d", None) == {}
    assert line("m", {"t": "1"}, Fields()) is None


def test_line_protocol_times_in_nanoseconds() -> None:
    when = datetime(2026, 10, 31, 14, 3, 11, 403000, tzinfo=timezone.utc)
    assert line("m", {}, {"v": 1.5}, when) == "m v=1.5 1793455391403000000\n"


def test_group_fields_tell_the_whole_state() -> None:
    quiet = RelayGroup(group=1, channels=(1, 2, 3), on=True, pending=None, mode=RelayMode.SCHEDULE,
                       mode_cause=None, mode_pending=None)
    assert group_fields(quiet) == {
        "on": 1, "pending": 0, "mode": "schedule", "mode_cause": "", "mode_pending": "",
        "locked": 0, "switchable": 0, "channels": "1,2,3",
    }
    tripped = RelayGroup(group=2, channels=(4,), on=False, pending=True, mode=RelayMode.FAULT,
                         mode_cause="overvoltage", mode_pending=RelayMode.MANUAL_OVERRIDE)
    assert group_fields(tripped) == {
        "on": 0, "pending": 1, "pending_on": 1, "mode": "fault", "mode_cause": "overvoltage",
        "mode_pending": "manual_override", "locked": 1, "switchable": 0, "channels": "4",
    }
    text = line("ion_smart_relay_group", {"serial": "S1", "group": 1}, group_fields(quiet))
    assert text == ('ion_smart_relay_group,group=1,serial=S1 on=1i,pending=0i,mode="schedule",mode_cause="",'
                    'mode_pending="",locked=0i,switchable=0i,channels="1,2,3"\n')
    assert parse(text)[2]["channels"] == '"1,2,3"'


# The program against the simulator

class Simulator:
    """A simulated device from the ion-lan repository, on a free local port."""

    def __init__(self, *args: str) -> None:
        assert SIMULATOR
        self.process = subprocess.Popen(
            [sys.executable, SIMULATOR, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        assert self.process.stdout is not None
        self.port = int(json.loads(self.process.stdout.readline())["port"])

    def control(self, actions: Dict[str, Any]) -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/__sim/control", data=json.dumps(actions).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as answer:
            assert answer.status == 200

    def requests(self) -> Dict[str, int]:
        """Every request the device got so far ("METHOD /path": how many), outside the simulator's own."""
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/__sim/state", timeout=5) as answer:
            return dict(json.load(answer)["requests"])

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=5)


@pytest.fixture
def relay() -> Iterator[Simulator]:
    """A relay as it leaves the factory: each channel is a group of its own."""
    simulator = Simulator("relay", "--refresh", "0.5", "--apply-delay", "0.2")
    yield simulator
    simulator.stop()


@pytest.fixture
def grouped() -> Iterator[Simulator]:
    """A relay whose channels 1 to 3 are group 1 (on), and channel 4 group 2 (off)."""
    simulator = Simulator("relay", "--refresh", "0.5", "--apply-delay", "0.2", "--groups", "1,1,1,2")
    yield simulator
    simulator.stop()


class Program:
    """ion_telegraf.py, run the way Telegraf's execd input runs it."""

    def __init__(self, *args: str, env: Optional[Dict[str, str]] = None) -> None:
        self.process = subprocess.Popen(
            [sys.executable, str(PROGRAM), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env={**os.environ, **(env or {})},
        )
        self._lines: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for text in self.process.stdout:
            self._lines.put(text)

    def tick(self) -> None:
        """What Telegraf sends at each interval."""
        assert self.process.stdin is not None
        self.process.stdin.write("\n")
        self.process.stdin.flush()

    def points(self, until: Callable[[List[Point]], bool], timeout: float = 15.0) -> List[Point]:
        """Ask for metrics once a second, until the points so far satisfy `until`."""
        found: List[Point] = []
        deadline = time.monotonic() + timeout
        next_tick = 0.0
        while not until(found):
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out; got {found}")
            if time.monotonic() >= next_tick:
                self.tick()
                next_tick = time.monotonic() + 1.0
            try:
                found.append(parse(self._lines.get(timeout=0.1)))
            except queue.Empty:
                pass
        return found

    def stop(self) -> Tuple[int, str]:
        """Close stdin, as Telegraf does when it stops. The exit code and what went to stderr."""
        assert self.process.stdin is not None and self.process.stderr is not None
        self.process.stdin.close()
        code = self.process.wait(timeout=10)
        return code, self.process.stderr.read()


def measurements(points: List[Point], name: str) -> List[Point]:
    return [point for point in points if point[0] == name]


def relay_args(simulator: Simulator, *more: str) -> Tuple[str, ...]:
    return ("relay", "127.0.0.1", "--port", str(simulator.port), "--https", "off", *more)


def started(program: Program) -> None:
    """Wait for the first readings, then give the events thread time to take its place in the logs."""
    program.points(lambda found: len(found) >= 4)
    time.sleep(1.0)


def latest_groups(points: List[Point]) -> Dict[str, Dict[str, str]]:
    """The fields of the last point of each group, by group number."""
    return {tags["group"]: fields for _, tags, fields, _ in measurements(points, "ion_smart_relay_group")}


QUIET_GROUP = {"pending": "0i", "mode_cause": '""', "mode_pending": '""', "locked": "0i", "switchable": "0i"}


@needs_simulator
def test_relay_readings(grouped: Simulator) -> None:
    program = Program(*relay_args(grouped, "--no-events"))
    points = program.points(lambda found: len(measurements(found, "ion_smart_relay_group")) >= 2)
    assert program.stop() == (0, "")
    readings = measurements(points, "ion_smart_relay")[:4]
    assert [tags for _, tags, _, _ in readings] == [
        {"channel": str(n), "group": group, "serial": "SIM00001"} for n, group in ((1, "1"), (2, "1"), (3, "1"), (4, "2"))
    ]
    first = readings[0][2]
    assert set(first) == {
        "voltage", "current", "active_power", "apparent_power", "power_factor", "frequency",
        "energy_imported", "energy_exported", "voltage_thd", "current_thd", "relay_on",
    }
    assert 200 < float(first["voltage"]) < 260
    assert "." in first["energy_imported"] and "." in first["energy_exported"]  # floats, even when whole
    assert [fields["relay_on"] for _, _, fields, _ in readings] == ["1i", "1i", "1i", "0i"]
    assert all(when is None for _, _, _, when in readings)  # Telegraf gives them the time it gathers them

    groups = measurements(points, "ion_smart_relay_group")[:2]
    assert [tags for _, tags, _, _ in groups] == [{"group": "1", "serial": "SIM00001"}, {"group": "2", "serial": "SIM00001"}]
    assert groups[0][2] == {"on": "1i", "mode": '"schedule"', "channels": '"1,2,3"', **QUIET_GROUP}
    assert groups[1][2] == {"on": "0i", "mode": '"schedule"', "channels": '"4"', **QUIET_GROUP}
    assert all(when is None for _, _, _, when in groups)


@needs_simulator
def test_group_points_follow_the_relay(grouped: Simulator) -> None:
    """Locks, causes and an installer's regrouping show at the next intervals; nothing is switched."""
    program = Program(*relay_args(grouped, "--no-events"))
    program.points(lambda found: len(measurements(found, "ion_smart_relay_group")) >= 2)
    grouped.control({"fault": {"2": "overvoltage"}, "chip_mode": {"1": "managed_demandcontrol"}})
    points = program.points(lambda found: latest_groups(found).get("2", {}).get("mode") == '"fault"'
                            and latest_groups(found).get("1", {}).get("mode") == '"managed"')
    groups = latest_groups(points)
    assert groups["1"] == {**groups["1"], "mode_cause": '"demandcontrol"', "locked": "0i", "switchable": "0i"}
    assert groups["2"] == {**groups["2"], "on": "0i", "mode_cause": '"overvoltage"', "locked": "1i", "switchable": "0i"}

    grouped.control({"local_control": {"1": True}})
    points = program.points(lambda found: latest_groups(found).get("1", {}).get("mode") == '"local_control"')
    assert latest_groups(points)["1"]["locked"] == "1i"

    grouped.control({"groups": [1, 2, 2, 3]})  # an installer regroups the channels
    points = program.points(lambda found: set(latest_groups(found)) == {"1", "2", "3"})
    readings = measurements(points, "ion_smart_relay")[-4:]
    assert [tags["group"] for _, tags, _, _ in readings] == ["1", "2", "2", "3"]
    assert [latest_groups(points)[n]["channels"] for n in ("1", "2", "3")] == ['"1"', '"2,3"', '"4"']
    code, errors = program.stop()
    assert code == 0 and "E!" not in errors, errors
    assert set(grouped.requests()) <= READS  # read only: no PATCH, no other write


# What a read-only client may ask a relay: device info, the live and info pages, the event logs, the groups.
READS = {
    "GET /api/deviceInfo", "POST /api/readInfo", "POST /api/readFile",
    "GET /api/relays/groups", "GET /api/relays", "GET /api/relays/modes",
}


@needs_simulator
def test_relay_harmonics(relay: Simulator) -> None:
    program = Program(*relay_args(relay, "--no-events", "--harmonics"))
    points = program.points(lambda found: len(measurements(found, "ion_smart_relay_harmonics")) >= 4 * 51)
    assert program.stop() == (0, "")
    harmonics = measurements(points, "ion_smart_relay_harmonics")[: 4 * 51]
    assert [(tags["channel"], tags["harmonic"]) for _, tags, _, _ in harmonics] == [
        (str(channel), str(harmonic)) for channel in (1, 2, 3, 4) for harmonic in range(51)
    ]
    assert all(set(fields) == {"voltage", "current"} and "." in fields["voltage"] for _, _, fields, _ in harmonics)
    fundamental = harmonics[1]  # channel 1, harmonic 1
    assert 0.3 < float(fundamental[2]["voltage"]) < 0.4
    assert all(when is None for _, _, _, when in harmonics)


@needs_simulator
def test_relay_events(relay: Simulator) -> None:
    program = Program(*relay_args(relay))
    started(program)
    before = time.time()
    relay.control({
        "pq_event": {"channel": 3, "type": "DIP", "duration": 70, "value": 175.5, "dvss": 4},
        "timetable": {"1": False},  # group 1 (channel 1) is on its schedule, whose next event switches it off
    })
    points = program.points(lambda found: bool(
        measurements(found, "ion_smart_relay_power_quality") and measurements(found, "ion_smart_relay_switching")
    ))
    assert program.stop() == (0, "")
    assert set(relay.requests()) <= READS
    (dip,) = measurements(points, "ion_smart_relay_power_quality")
    assert dip[1] == {"channel": "3", "kind": "dip", "serial": "SIM00001"}
    assert dip[2] == {"duration": "0.07", "voltage": "175.5", "steady_state_change": "4.0", "index": "0i"}
    assert dip[3] is not None and before - 5 < dip[3] / 1e9 < time.time() + 5
    (switch,) = measurements(points, "ion_smart_relay_switching")
    assert switch[1] == {"channel": "1", "serial": "SIM00001"}
    assert switch[2]["on"] == "0i"


@needs_simulator
def test_the_state_file_carries_on_after_a_restart(relay: Simulator, tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    args = relay_args(relay, "--state-file", str(state))
    program = Program(*args)
    started(program)
    relay.control({"pq_event": {"channel": 2, "type": "SWELL", "duration": 40, "value": 253.1, "dvss": 2}})
    program.points(lambda found: bool(measurements(found, "ion_smart_relay_power_quality")))
    assert program.stop() == (0, "")
    # The simulator logged two system events when it started, before the program ran.
    assert json.loads(state.read_text()) == {"serial": "SIM00001", "system": 2, "power_quality": 1}

    relay.control({"pq_event": {"channel": 4, "type": "INTERRUPT", "duration": 1200, "value": 0, "dvss": 0}})
    program = Program(*args)  # started again: it reads the interruption from while it was stopped
    points = program.points(lambda found: bool(measurements(found, "ion_smart_relay_power_quality")))
    assert program.stop() == (0, "")
    (interruption,) = measurements(points, "ion_smart_relay_power_quality")
    assert interruption[1] == {"channel": "4", "kind": "interruption", "serial": "SIM00001"}
    assert interruption[2]["index"] == "1i"
    assert json.loads(state.read_text())["power_quality"] == 2

    state.write_text(json.dumps({"serial": "OTHER", "system": 0, "power_quality": 0}))
    program = Program(*args)
    started(program)
    code, errors = program.stop()
    assert code == 0
    assert errors.startswith("W! ") and "is for the relay OTHER, not SIM00001" in errors


@needs_simulator
def test_the_passcode_comes_from_the_environment() -> None:
    locked = Simulator("relay", "--refresh", "0.5", "--passcode", "12345678")
    try:
        program = Program(*relay_args(locked, "--no-events"), env={"ION_PASSCODE": "12345678"})
        program.points(lambda found: len(found) >= 4)
        assert program.stop() == (0, "")
        refused = Program(*relay_args(locked, "--no-events"), env={"ION_PASSCODE": ""})
        refused.tick()
        time.sleep(1.5)
        code, errors = refused.stop()
        assert code == 0 and errors.startswith("E! 127.0.0.1: ")
    finally:
        locked.stop()


@needs_simulator
def test_hanblue() -> None:
    hanblue = Simulator("hanblue", "--refresh", "1")
    try:
        time.sleep(1.5)  # until it has read the simulated meter
        program = Program("hanblue", "127.0.0.1", "--port", str(hanblue.port))
        points = program.points(lambda found: bool(measurements(found, "ion_hanblue_tariff")))
        assert program.stop() == (0, "")
    finally:
        hanblue.stop()
    meter = measurements(points, "ion_hanblue")[0]
    assert meter[1] == {"device_id": "sim-hanblue-0001"}
    assert meter[2]["supply_on"] == "1i" and meter[2]["active_tariff"].endswith("i")
    assert "." in meter[2]["active_power"] and "." in meter[2]["energy_imported"]
    phases = measurements(points, "ion_hanblue_phase")[:3]
    assert [tags["phase"] for _, tags, _, _ in phases] == ["1", "2", "3"]
    assert set(phases[0][2]) == {"voltage", "current", "active_power", "power_factor"}
    assert 0 <= float(phases[0][2]["power_factor"]) <= 1
    assert measurements(points, "ion_hanblue_tariff")[0][1] == {"device_id": "sim-hanblue-0001", "tariff": "1"}


def closed_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_device_that_doesnt_answer_is_reported_once() -> None:
    program = Program("relay", "127.0.0.1", "--port", str(closed_port()), "--https", "off")
    for _ in range(3):
        program.tick()
        time.sleep(0.7)
    code, errors = program.stop()
    assert code == 0
    assert errors.count("E! 127.0.0.1: ") == 1, errors


def test_a_client_certificate_needs_its_key() -> None:
    result = subprocess.run(
        [sys.executable, str(PROGRAM), "relay", "10.0.0.2", "--client-cert", "client.pem"],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 2
    assert "--client-cert and --client-key go together" in result.stderr


def test_version() -> None:
    result = subprocess.run([sys.executable, str(PROGRAM), "--version"], capture_output=True, text=True, timeout=20)
    assert result.stdout.strip() == f"ion_telegraf.py {ion_telegraf.__version__}"
