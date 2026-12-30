import json
from pathlib import Path

import pytest

from agent.ports.desktop import (
    DesktopError,
    DesktopInvoke,
    DesktopSetValue,
)
from agent.protocol.json_value import ThawedJsonValue
from infrastructure.sidecars.desktop.protocol import (
    decode_activity_end,
    decode_capabilities,
    decode_input_result,
    decode_observation,
    decode_observation_validated,
    decode_response,
    decode_windows,
    encode_request,
)


@pytest.mark.parametrize("frame", [
    b"{}", b"[]\n", b"{\n", b"\xff\n",
    b'{"v":1,"v":1,"id":"a","ok":true,"result":{}}\n',
    b'{"v":true,"id":"a","ok":true,"result":{}}\n',
    b'{"v":1,"id":"b","ok":true,"result":{}}\n',
    b'{"v":1,"id":"a","ok":1,"result":{}}\n',
    b'{"v":1,"id":"a","ok":true,"result":{},"error":null}\n',
])
def test_rejects_malformed_or_ambiguous_frames(frame: bytes) -> None:
    with pytest.raises(DesktopError) as failure:
        decode_response(frame, "a")
    assert failure.value.code == "protocol_error"


def test_sky_response_contract(fixtures_root: Path) -> None:
    cases = json.loads((fixtures_root / "desktop_frames.json").read_text(encoding="utf-8"))
    for sample in cases["native"]:
        capabilities = decode_capabilities({
            "platform": sample["platform"], "coordinateSpace": sample["coordinateSpace"],
            "protocol": 1, "activityScope": "turn", "inputSupported": True, "captureSupported": True,
            "actions": ["list_windows", "observe", "validate_observation", "end_activity", "activate", "input"],
            "controlActions": sample["controlActions"],
        })
        assert capabilities.control_actions == ("invoke", "set_value")
    assert decode_response(cases["valid"].encode(), "test") == {"n": 1}
    for frame in cases["invalid"]:
        with pytest.raises(DesktopError):
            decode_response(frame.encode(), "test")


def test_request_preserves_unicode_and_is_bounded() -> None:
    assert json.loads(encode_request("a", "observe", {"window": "中文"}))["parameters"] == {"window": "中文"}
    with pytest.raises(DesktopError) as failure:
        encode_request("a", "observe", {"window": "x" * 65536})
    assert failure.value.code == "request_limit"


def test_native_failure_remains_structured() -> None:
    frame = b'{"v":1,"id":"a","ok":false,"error":{"code":"stale_window","message":"Observe again"}}\n'
    with pytest.raises(DesktopError) as failure:
        decode_response(frame, "a")
    assert failure.value.code == "stale_window"


def test_handshake_requires_observation_validation() -> None:
    capabilities: dict[str, ThawedJsonValue] = {
        "protocol": 1, "platform": "windows", "activityScope": "turn", "actions": ["list_windows", "observe"],
        "coordinateSpace": "physical_screen_pixels", "captureSupported": True, "inputSupported": False, "controlActions": [],
    }
    with pytest.raises(DesktopError):
        decode_capabilities(capabilities)
    capabilities["actions"] = ["list_windows", "observe", "validate_observation"]
    with pytest.raises(DesktopError):
        decode_capabilities(capabilities)
    capabilities["actions"] = ["list_windows", "observe", "validate_observation", "end_activity"]
    assert "validate_observation" in decode_capabilities(capabilities).actions
    for platform, invalid in (("windows", "logical_screen_points"), ("macos", "physical_screen_pixels")):
        with pytest.raises(DesktopError):
            decode_capabilities({**capabilities, "platform": platform, "coordinateSpace": invalid})
    with pytest.raises(DesktopError):
        decode_capabilities({**capabilities, "actions": ["list_windows", "observe", "validate_observation",
                                                        "end_activity", "unknown"]})
    capabilities["activityScope"] = "session"
    with pytest.raises(DesktopError):
        decode_capabilities(capabilities)
    del capabilities["activityScope"]
    with pytest.raises(DesktopError):
        decode_capabilities(capabilities)


def test_activity_end_requires_explicit_stop_fact() -> None:
    assert decode_activity_end({"stopped": True}) is True
    assert decode_activity_end({"stopped": False}) is False
    for invalid in ({}, {"stopped": 1}, {"stopped": False, "extra": "invalid"}):
        with pytest.raises(DesktopError):
            decode_activity_end(invalid)


def test_observation_validation_requires_empty_success() -> None:
    assert decode_observation_validated({}) is None
    with pytest.raises(DesktopError):
        decode_observation_validated({"valid": True})


@pytest.mark.parametrize("payload", [
    {"eventsSubmitted": True, "requiresObservation": True},
    {"eventsSubmitted": -1, "requiresObservation": True},
    {"eventsSubmitted": 1, "requiresObservation": False},
    {"eventsSubmitted": 1, "requiresObservation": True, "success": True},
])
def test_input_result_cannot_claim_application_success(payload: dict[str, ThawedJsonValue]) -> None:
    with pytest.raises(DesktopError):
        decode_input_result({**payload, "effect": "unverifiable"})


@pytest.mark.parametrize("effect", ["confirmed", "mismatch", "unverifiable"])
def test_effect_requires_bound_operation_and_one_control_submission(effect: str) -> None:
    payload: dict[str, ThawedJsonValue] = {"eventsSubmitted": 1, "requiresObservation": True, "effect": effect}
    write = DesktopSetValue(0, "new")
    assert decode_input_result(payload, write).effect == effect
    if effect != "unverifiable":
        with pytest.raises(DesktopError):
            decode_input_result(payload, DesktopInvoke(0))
        with pytest.raises(DesktopError):
            decode_input_result(payload)
    for invalid in (0, 2):
        with pytest.raises(DesktopError):
            decode_input_result({**payload, "eventsSubmitted": invalid}, write)
    with pytest.raises(DesktopError):
        decode_input_result({**payload, "effect": "success"}, write)
    with pytest.raises(DesktopError):
        decode_input_result({"eventsSubmitted": 1, "requiresObservation": True}, write)


def test_input_handshake_requires_both_native_actions() -> None:
    payload: dict[str, ThawedJsonValue] = {
        "protocol": 1, "platform": "windows", "activityScope": "turn",
        "actions": ["list_windows", "observe", "validate_observation", "end_activity", "activate"],
        "coordinateSpace": "physical_screen_pixels", "captureSupported": True, "inputSupported": True,
        "controlActions": ["invoke", "set_value"],
    }
    with pytest.raises(DesktopError):
        decode_capabilities(payload)
    payload["actions"] = ["list_windows", "observe", "validate_observation", "end_activity", "activate", "input"]
    assert decode_capabilities(payload).input_supported
    degraded = decode_capabilities({**payload, "controlActions": []})
    assert degraded.input_supported and not degraded.control_actions
    with pytest.raises(DesktopError):
        decode_capabilities({**payload, "platform": "macos", "coordinateSpace": "logical_screen_points", "controlActions": []})
    for actions in (["invoke"], ["invoke", "invoke"], ["invoke", "unknown"]):
        with pytest.raises(DesktopError):
            decode_capabilities({**payload, "controlActions": actions})


def test_control_actions_require_safe_node_and_strict_observation_metadata() -> None:
    bounds: dict[str, ThawedJsonValue] = {"x": 0, "y": 0, "width": 30, "height": 40}
    node: dict[str, ThawedJsonValue] = {
        "index": 0, "parent": -1, "name": "button", "role": "Button", "automationId": "one",
        "enabled": True, "offscreen": False, "password": False, "focused": True, "actions": ["invoke"], "bounds": bounds,
    }
    payload: dict[str, ThawedJsonValue] = {
        "window": "w", "observation": "o", "capturedAt": "timestamp", "displayScale": 1,
        "coordinateSpace": "physical_screen_pixels", "bounds": bounds, "image": None,
        "tree": {"nodes": [node], "truncated": False, "error": None},
    }
    control = decode_observation(payload, "w").controls[0]
    assert control.focused and control.actions == ("invoke",)
    for changes in ({"focused": 1}, {"password": True}, {"offscreen": True}, {"enabled": False}, {"bounds": None},
                    {"actions": ["invoke", "set_value"]}, {"actions": ["click"]}, {"actions": [True]}):
        tree = {"nodes": [{**node, **changes}], "truncated": False, "error": None}
        with pytest.raises(DesktopError):
            decode_observation({**payload, "tree": tree}, "w")


@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf"), 10 ** 400])
def test_windows_rejects_invalid_dimensions(invalid: ThawedJsonValue) -> None:
    payload: dict[str, ThawedJsonValue] = {"windows": [{
        "window": "reference", "title": "Fixture", "pid": 123, "displayScale": 1,
        "minimized": False, "foreground": True, "bounds": {"x": -100, "y": 0, "width": invalid, "height": 100},
    }], "truncated": False}
    with pytest.raises(DesktopError):
        decode_windows(payload)
