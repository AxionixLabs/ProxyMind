# -*- coding: utf-8 -*-

from agent.stores.approvals.permissions import PermissionGrantStore
from infrastructure.config.execution_policy_manager import ExecPolicyManager
from agent.application.turns.context import AgentContext, TurnContext
from agent.application.approvals.local_policy import (
    local_exec_policy_requirement,
)
from agent.domain.policies import preset_permissions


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


def test_inline_permissions_require_command_approval_until_granted(tmp_path) -> None:
    context = TurnContext.create(
        agent=AgentContext.root("sid-1"),
        cid="cid-1",
        sid="sid-1",
        source="test",
        pref_config={"primary": {"model": "test"}},
        cwd=str(tmp_path),
        permissions=preset_permissions("auto"),
        permission_grants=PermissionGrantStore(),
    )
    arguments = {
        "command": "echo ready",
        "sandbox_permissions": "with_additional_permissions",
        "additional_permissions": {
            "file_system": {"read": ["outside.txt"]},
        },
    }
    requirement = local_exec_policy_requirement(
        ExecPolicyManager(workspace_root=tmp_path),
        context,
        tool="shell_command",
        arguments=arguments,
        call_id="call-inline",
    )
    assert requirement is not None
    assert requirement.state == "needs_approval"

    assert context.permission_grants is not None
    context.permission_grants.grant(
        scope="turn",
        cid=context.cid,
        sid=context.sid,
        turn_id=context.turn_id,
        environment_id="",
        cwd=str(tmp_path),
        permissions={
            "file_system": {"read": [str(tmp_path / "outside.txt")]},
        },
        requested_permissions={
            "file_system": {"read": [str(tmp_path / "outside.txt")]},
        },
    )
    granted = local_exec_policy_requirement(
        ExecPolicyManager(workspace_root=tmp_path),
        context,
        tool="shell_command",
        arguments=arguments,
        call_id="call-inline-granted",
    )
    assert granted is not None
    assert granted.state != "needs_approval"


def test_skill_script_reuses_the_regular_command_policy(tmp_path) -> None:
    """Skill scripts must not gain a separate approval or permission path."""
    context = TurnContext.create(
        agent=AgentContext.root("sid-skill"),
        cid="cid-skill",
        sid="sid-skill",
        source="test",
        pref_config={"primary": {"model": "test"}},
        cwd=str(tmp_path),
        permissions=preset_permissions("auto"),
    )
    script = tmp_path / "skills" / "review" / "scripts" / "run.sh"
    command = f'python "{script}"'
    manager = ExecPolicyManager(workspace_root=tmp_path)

    actual = local_exec_policy_requirement(
        manager,
        context,
        tool="shell_command",
        arguments={"command": command, "cwd": str(tmp_path)},
        call_id="call-skill",
    )
    expected = manager.create_exec_approval_requirement_for_command(
        command,
        approval_policy=context.permissions.approval_policy,
        sandbox_mode=context.permissions.sandbox_mode,
        cwd=str(tmp_path),
        tool="shell_command",
        amendment_id="local-rule-call-skill",
        sandbox_permissions="use_default",
        environment_id=None,
        tty=None,
        additional_permissions=None,
        policy_fingerprint=None,
        patch_scope=None,
    )

    assert actual == expected
