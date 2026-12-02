import json
import time
from types import SimpleNamespace

import pytest
import zmq

from src.processes.lens import (
    LiquidLens,
    _is_lens_rate_limited,
    configure_active_braid_socket,
)


class FakeSocket:
    def __init__(self, messages=None):
        self.messages = list(messages or [])

    def recv_multipart(self, flags=0):
        if not self.messages:
            raise zmq.Again()
        return self.messages.pop(0)


def make_active_message(payload):
    return [b"ACTIVE_BRAID", json.dumps(payload).encode("utf-8")]


@pytest.fixture
def lens():
    instance = object.__new__(LiquidLens)
    instance.current_tracked_obj = 7
    instance.active_braid_socket = FakeSocket()
    instance._trial_count = 0
    return instance


def test_drain_active_braid_idle_discards_all_pending_messages(lens):
    lens.active_braid_socket = FakeSocket(
        [
            make_active_message({"obj_id": 7, "frame": 11}),
            make_active_message({"obj_id": 7, "frame": 12}),
        ]
    )

    lens._drain_active_braid_idle()

    assert lens.active_braid_socket.messages == []


def test_get_latest_active_update_returns_newest_payload(lens):
    lens.active_braid_socket = FakeSocket(
        [
            make_active_message({"obj_id": 7, "frame": 11, "z": 0.1}),
            make_active_message({"obj_id": 7, "frame": 12, "z": 0.2}),
        ]
    )

    assert lens._get_latest_active_update() == {"obj_id": 7, "frame": 12, "z": 0.2}
    assert lens.active_braid_socket.messages == []


def test_zone_enter_payload_becomes_pending_first_update(lens):
    lens.zmq_config = type("Config", (), {"zone_enter_topic": "ZONE_ENTER"})()
    lens.is_tracking = False
    lens.current_tracked_obj = None
    lens._timing_rows = ["stale"]
    lens._recording_obj_id = None
    lens._recording_frame = None
    lens._log_csv = lambda *args, **kwargs: None
    lens.logger = type("Logger", (), {"info": lambda *args, **kwargs: None})()
    lens.trigger_socket = FakeSocket(
        [
            [
                b"ZONE_ENTER",
                json.dumps(
                    {"obj_id": 7, "frame": 12, "x": 0.1, "y": 0.2, "z": 0.3}
                ).encode("utf-8"),
            ]
        ]
    )

    lens._drain_trigger_socket()

    assert lens.is_tracking is True
    assert lens.current_tracked_obj == 7
    assert lens._pending_first_update == {
        "obj_id": 7,
        "frame": 12,
        "x": 0.1,
        "y": 0.2,
        "z": 0.3,
    }


def test_get_latest_active_update_ignores_other_object_ids(lens):
    """BraidPublisher switches its active-object broadcast to whichever
    object most recently triggered ZONE_ENTER, but LiquidLens ignores
    ZONE_ENTER while a trial is already in progress -- if a second object
    triggers before the first trial ends, the two processes disagree
    about which object is 'active'. Filtering by obj_id here keeps
    current_tracked_obj authoritative regardless of what BraidPublisher
    is currently broadcasting."""
    lens.current_tracked_obj = 7
    lens.active_braid_socket = FakeSocket(
        [
            make_active_message({"obj_id": 8, "frame": 1, "z": 0.9}),
            make_active_message({"obj_id": 7, "frame": 11, "z": 0.1}),
            make_active_message({"obj_id": 8, "frame": 2, "z": 0.9}),
        ]
    )

    assert lens._get_latest_active_update() == {"obj_id": 7, "frame": 11, "z": 0.1}


def test_rate_limited_when_recent_command_and_no_pending_first_update():
    assert (
        _is_lens_rate_limited(
            pending_first_update=None, last_cmd_time=100.0, now_monotonic=100.01
        )
        is True
    )


def test_not_rate_limited_once_25ms_have_elapsed():
    assert (
        _is_lens_rate_limited(
            pending_first_update=None, last_cmd_time=100.0, now_monotonic=100.03
        )
        is False
    )


def test_never_rate_limited_for_pending_first_update_even_if_recent():
    """The first command after ZONE_ENTER must always be evaluated -- the
    late rate-limit check right before the serial write still enforces the
    25ms floor for this path, so it's safe (and necessary, to avoid
    dropping the trial-onset command) to skip the early check here."""
    assert (
        _is_lens_rate_limited(
            pending_first_update={"obj_id": 7},
            last_cmd_time=100.0,
            now_monotonic=100.001,
        )
        is False
    )


def test_not_rate_limited_before_any_command_sent():
    assert (
        _is_lens_rate_limited(
            pending_first_update=None, last_cmd_time=0.0, now_monotonic=5.0
        )
        is False
    )


def test_not_rate_limited_before_any_command_when_elapsed_time_would_otherwise_trigger():
    """Distinguishes the last_cmd_time > 0 guard from the elapsed-time
    check itself -- at now_monotonic=0.01 (10ms), elapsed would be within
    the 25ms window if last_cmd_time were treated as a real prior command
    time of 0.0, so only the explicit `last_cmd_time > 0` guard (not the
    elapsed-time arithmetic) is what makes this return False."""
    assert (
        _is_lens_rate_limited(
            pending_first_update=None, last_cmd_time=0.0, now_monotonic=0.01
        )
        is False
    )


def test_rate_limited_at_exact_25ms_boundary_is_not_rate_limited():
    """25ms elapsed exactly should NOT be rate-limited (the check is a
    strict less-than: `< 0.025`, not `<= 0.025`) -- catches a boundary
    off-by-one between < and <=.

    last_cmd_time=0.001 and now_monotonic=last_cmd_time + 0.025 are chosen
    so that now_monotonic - last_cmd_time floating-point-evaluates to
    exactly 0.025. Round-number choices like last_cmd_time=100.0,
    now_monotonic=100.025 don't work: 100.025 - 100.0 rounds to
    0.025000000000005684 (slightly ABOVE 0.025), which is False under
    both `<` and `<=` and fails to discriminate the boundary bug."""
    last_cmd_time = 0.001
    now_monotonic = last_cmd_time + 0.025
    assert (now_monotonic - last_cmd_time) == 0.025  # sanity: exact fp boundary
    assert (
        _is_lens_rate_limited(
            pending_first_update=None,
            last_cmd_time=last_cmd_time,
            now_monotonic=now_monotonic,
        )
        is False
    )


def test_pending_first_update_carries_braid_and_handler_timestamp(lens):
    lens.zmq_config = type("Config", (), {"zone_enter_topic": "ZONE_ENTER"})()
    lens.is_tracking = False
    lens.current_tracked_obj = None
    lens._timing_rows = []
    lens._recording_obj_id = None
    lens._recording_frame = None
    lens._log_csv = lambda *args, **kwargs: None
    lens.logger = type("Logger", (), {"info": lambda *args, **kwargs: None})()
    lens.trigger_socket = FakeSocket(
        [
            [
                b"ZONE_ENTER",
                json.dumps(
                    {
                        "obj_id": 7,
                        "frame": 12,
                        "x": 0.1,
                        "y": 0.2,
                        "z": 0.3,
                        "braid_timestamp": 500.0,
                        "handler_timestamp": 500.01,
                    }
                ).encode("utf-8"),
            ]
        ]
    )

    lens._drain_trigger_socket()

    assert lens._pending_first_update["braid_timestamp"] == 500.0
    assert lens._pending_first_update["handler_timestamp"] == 500.01


class FakeLatencySocket:
    def __init__(self):
        self.sent = []

    def send(self, raw):
        self.sent.append(json.loads(raw))


def test_zone_enter_payload_carries_record_frame_into_pending_first_update(lens):
    lens.zmq_config = type("Config", (), {"zone_enter_topic": "ZONE_ENTER"})()
    lens.is_tracking = False
    lens.current_tracked_obj = None
    lens._timing_rows = []
    lens._recording_obj_id = None
    lens._recording_frame = None
    lens._log_csv = lambda *args, **kwargs: None
    lens.logger = type("Logger", (), {"info": lambda *args, **kwargs: None})()
    lens.trigger_socket = FakeSocket(
        [
            [
                b"ZONE_ENTER",
                json.dumps(
                    {
                        "obj_id": 7,
                        "frame": 12,
                        "record_frame": 12,
                        "x": 0.1,
                        "y": 0.2,
                        "z": 0.3,
                    }
                ).encode("utf-8"),
            ]
        ]
    )

    lens._drain_trigger_socket()

    assert lens._pending_first_update["record_frame"] == 12


def test_publish_latency_sends_lens_system_message_never_sham(lens):
    lens.latency_socket = FakeLatencySocket()
    lens.logger = type("Logger", (), {"error": lambda *a, **k: None})()

    lens._publish_latency(
        {
            "obj_id": 7,
            "frame": 12,
            "record_frame": 12,
            "braid_timestamp": 500.0,
            "handler_timestamp": 500.01,
        },
        activation_timestamp=500.02,
    )

    sent = lens.latency_socket.sent
    assert sent[0] == {
        "system": "lens",
        "obj_id": 7,
        "frame": 12,
        "record_frame": 12,
        "braid_timestamp": 500.0,
        "trigger_timestamp": 500.01,
        "activation_timestamp": 500.02,
        "sham": False,
    }


def test_active_braid_socket_conflate_delivers_multipart_updates():
    """Regression: zmq.CONFLATE is documented to not support multi-part
    messages, but BraidPublisher's ACTIVE_BRAID feed is always sent as a
    two-part [topic, payload] message (see braid.py's
    active_braid_socket.send_multipart), and LiquidLens subscribes with a
    topic filter (zmq.SUBSCRIBE, "ACTIVE_BRAID"). Combining CONFLATE with a
    filtered multipart SUB silently drops every message -- the socket never
    becomes readable at all, so LiquidLens only ever sees the one synthetic
    "first update" built from ZONE_ENTER itself and never refocuses again
    for the rest of the trial, no matter how long it runs.

    This calls configure_active_braid_socket() -- the real function
    LiquidLens.initialize() uses to set up this socket -- against a real PUB
    socket publishing the same multipart shape BraidPublisher uses, proving
    messages actually arrive.
    """
    ctx = zmq.Context()
    pub = ctx.socket(zmq.PUB)
    pub.setsockopt(zmq.SNDHWM, 1)  # matches BraidPublisher.active_braid_socket
    pub.bind("tcp://127.0.0.1:0")
    address = pub.getsockopt(zmq.LAST_ENDPOINT).decode("utf-8")

    sub = ctx.socket(zmq.SUB)
    zmq_config = type(
        "ZMQConfig",
        (),
        {
            "lens_update_conflate": True,  # config.toml default
            "active_braid_port": 0,  # unused: get_subscriber_address is stubbed
            "active_braid_topic": "ACTIVE_BRAID",
            "get_subscriber_address": lambda self, port: address,
        },
    )()
    configure_active_braid_socket(sub, zmq_config)

    poller = zmq.Poller()
    poller.register(sub, zmq.POLLIN)

    try:
        import time as _time

        _time.sleep(0.2)  # let the SUB's subscription reach the PUB

        received = 0
        deadline = _time.monotonic() + 2.0
        for i in range(50):
            pub.send_multipart(
                [b"ACTIVE_BRAID", json.dumps({"obj_id": 1, "i": i}).encode("utf-8")]
            )
            _time.sleep(0.01)
            if dict(poller.poll(timeout=0)).get(sub) == zmq.POLLIN:
                sub.recv_multipart(flags=zmq.NOBLOCK)
                received += 1
            if _time.monotonic() > deadline:
                break

        assert received > 1, (
            "active_braid_socket with CONFLATE+topic-filter delivered "
            f"{received}/50 messages -- CONFLATE does not support "
            "multi-part messages and must not be combined with a "
            "filtered SUBSCRIBE on this channel"
        )
    finally:
        sub.close()
        pub.close()
        ctx.term()


def test_latency_socket_setsockopt_technique_makes_send_non_blocking():
    """A dead/slow LatencyLogger must never be able to block LiquidLens's
    focus loop. Without SNDTIMEO=0/LINGER=0, a full SNDHWM=1000 queue makes
    the next latency_socket.send() hang forever.

    This is a technique-level test, not an exercise of LiquidLens.initialize()
    itself: that method also loads lens calibration from a CSV and opens a
    real serial connection to the lens hardware (LensDriver), neither of
    which exist in a test environment, so driving it end-to-end isn't
    proportionate here. Instead this proves the exact two setsockopt calls
    used at the real call site (src/processes/lens.py, in initialize())
    against a real zmq.Context()/zmq.PUSH socket, confirming getsockopt
    reports back what was set."""
    context = zmq.Context()
    socket = context.socket(zmq.PUSH)
    try:
        socket.setsockopt(zmq.SNDTIMEO, 0)
        socket.setsockopt(zmq.LINGER, 0)

        assert socket.getsockopt(zmq.SNDTIMEO) == 0
        assert socket.getsockopt(zmq.LINGER) == 0
    finally:
        socket.close()
        context.term()


def test_local_timeout_stops_tracking_when_updates_stop(lens):
    from types import SimpleNamespace

    lens.is_tracking = True
    lens.lens_config = SimpleNamespace(zone_timeout=2.0)

    lens._last_update_time = 100.0

    warnings, csv_rows = [], []

    lens.logger = SimpleNamespace(warning=lambda msg, *a: warnings.append(msg))
    lens._log_csv = lambda event, **kw: csv_rows.append((event, kw))
    lens._flush_timing_csv = lambda: None

    stopped = lens._check_local_timeout(now=103.1)

    assert stopped is True
    assert lens.is_tracking is False
    assert csv_rows == [("zone_exit", {"obj_id": 7, "reason": "lens_timeout"})]
    assert len(warnings) == 1


def test_local_timeout_not_triggered_while_updates_arrive(lens):
    # Arrange: trial started 10 s ago, far past the 3 s limit
    lens.is_tracking = True
    lens.lens_config = SimpleNamespace(zone_timeout=2.0)
    lens._last_update_time = time.monotonic() - 10.0
    lens.active_braid_socket = FakeSocket(
        [make_active_message({"obj_id": 7, "frame": 11})]
    )
    warnings, csv_rows = [], []
    lens.logger = SimpleNamespace(warning=lambda msg, *a: warnings.append(msg))
    lens._log_csv = lambda event, **kw: csv_rows.append((event, kw))
    lens._flush_timing_csv = lambda: None

    # Act: an update for our fly arrives, then we check
    assert lens._get_latest_active_update() is not None
    stopped = lens._check_local_timeout(time.monotonic())

    # Assert
    assert stopped is False
    assert lens.is_tracking is True
    assert warnings == []
    assert csv_rows == []


def test_timeout_at_zone_entry(lens):
    # Arrange: a previous trial ended 10 s ago; now a new ZONE_ENTER for fly 7 arrives
    lens.zmq_config = type("Config", (), {"zone_enter_topic": "ZONE_ENTER"})()
    lens.lens_config = SimpleNamespace(
        zone_timeout=2.0
    )  # ← same as the other cases (limit 3 s)
    lens._last_update_time = time.monotonic() - 10
    lens.is_tracking = False
    lens.current_tracked_obj = None
    lens._timing_rows = ["stale"]
    lens._recording_obj_id = None
    lens._recording_frame = None
    lens._log_csv = lambda *args, **kwargs: None
    warnings = []  # ← record warnings
    lens.logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda msg, *a: warnings.append(msg),
    )
    lens._flush_timing_csv = lambda: None  # ← in case _stop_tracking runs
    lens.trigger_socket = FakeSocket(
        [
            [
                b"ZONE_ENTER",
                json.dumps(
                    {"obj_id": 7, "frame": 12, "x": 0.1, "y": 0.2, "z": 0.3}
                ).encode("utf-8"),
            ]
        ]
    )

    # Act: ZONE_ENTER, then immediately ask "is this trial dead?"
    lens._drain_trigger_socket()
    stopped = lens._check_local_timeout(time.monotonic())  # ← keep the answer

    # Assert: the new trial is alive, with its first command still waiting
    assert stopped is False
    assert lens.is_tracking is True
    assert lens.current_tracked_obj == 7
    assert warnings == []
    assert lens._pending_first_update == {
        "obj_id": 7,
        "frame": 12,
        "x": 0.1,
        "y": 0.2,
        "z": 0.3,
    }
