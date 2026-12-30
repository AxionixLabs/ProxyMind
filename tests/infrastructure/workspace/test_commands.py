import pytest

from infrastructure.platform.process_sessions import ProcessSessionManager
from infrastructure.workspace.runtime import WorkspaceCoding


@pytest.mark.anyio
async def test_workspace_does_not_offer_model_commands(tmp_path) -> None:
    workspace = WorkspaceCoding(root=tmp_path, process_sessions=ProcessSessionManager())
    try:
        for name in ("user_shell", "shell_command", "exec_command", "write_stdin"):
            assert not hasattr(workspace, name)
    finally:
        await workspace.close()
