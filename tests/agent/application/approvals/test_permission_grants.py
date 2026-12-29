# -*- coding: utf-8 -*-

from agent.stores.approvals.permissions import PermissionGrantStore


def _profile(path: str = "D:/workspace/out") -> dict[str, object]:
    return {
        "network": {"enabled": True},
        "file_system": {
            "entries": [{"path": path, "access": "write"}],
        },
    }


def test_turn_grant_is_limited_to_identity_environment_and_cwd() -> None:
    store = PermissionGrantStore()
    store.grant(
        scope="turn",
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=_profile(),
        requested_permissions=_profile(),
        strict_auto_review=True,
    )

    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions={"network": {"enabled": True}},
    ) is True
    assert store.strict_auto_review_enabled(
        cid="cid-1", sid="sid-1", turn_id="turn-1"
    ) is True
    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-2",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=_profile(),
    ) is False


def test_grant_intersection_drops_fields_outside_requested_profile() -> None:
    store = PermissionGrantStore()
    requested = {
        "file_system": {
            "entries": [{"path": "D:/workspace/out", "access": "read"}]
        }
    }
    store.grant(
        scope="turn",
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions={
            "file_system": {
                "entries": [{
                    "path": "D:/workspace/out",
                    "access": "read",
                    "missing_path_behavior": "skip",
                }]
            },
            "network": {"enabled": True},
        },
        requested_permissions=requested,
    )
    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=requested,
    ) is True
    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions={"network": {"enabled": True}},
    ) is False
    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="danger-full-access",
        cwd="D:/workspace",
        permissions=_profile(),
    ) is False


def test_session_grant_is_available_to_later_turns_but_not_other_session() -> None:
    store = PermissionGrantStore()
    store.grant(
        scope="session",
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-1",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=_profile(),
    )

    assert store.has_grant(
        cid="cid-1",
        sid="sid-1",
        turn_id="turn-2",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=_profile(),
    ) is True
    assert store.has_grant(
        cid="cid-1",
        sid="sid-2",
        turn_id="turn-2",
        environment_id="workspace-write",
        cwd="D:/workspace",
        permissions=_profile(),
    ) is False
