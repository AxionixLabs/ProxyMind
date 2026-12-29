# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import os
import time
import typing

from agent.domain.execution_policy import (
    SandboxPermission,
    effective_sandbox_mode,
    normalize_sandbox_permission,
)
from agent.domain.permission_profiles import (
    PermissionProfile,
    normalize_permission_profile,
)
from agent.ports.process_tools import SHELL_COMMAND_DEFAULT_TIMEOUT_SEC
from infrastructure.platform.encoding import normalize_process_output_encoding
from infrastructure.platform.output_decoder import CapturedOutputDecoder
from infrastructure.platform.process_capture import (
    CapturedProcessResult,
    ProcessCapture,
)
from infrastructure.platform.process_sessions import (
    ProcessSessionManager,
    ProcessSessionSpec,
)
from infrastructure.platform.processes import wait_for_process
from infrastructure.platform.sandbox import (
    SandboxError,
    SandboxProcess,
    sandbox_backend_name,
)
from infrastructure.platform.sandbox_denials import classify_sandbox_denial
from infrastructure.platform.shell_runtime import ShellRuntimeResolver
from infrastructure.workspace.commands.sandbox_failures import map_sandbox_failure
from infrastructure.workspace.context import (
    WorkspaceComponent,
    WorkspaceContext,
)
from observability import (
    observe,
    observe_exception,
)


class ShellCommandExecutor(WorkspaceComponent):
    """提供受控 shell 执行能力。"""

    OUTPUT_LINE_MAX_CHARS = 1000
    LONG_TASK_TIMEOUT_SEC = 300
    LONG_TASK_OUTPUT_LIMIT = 12_000

    def __init__(self, core: WorkspaceContext, *, sessions: ProcessSessionManager) -> None:
        """保存工作区与受限命令使用的进程会话管理器。"""
        super().__init__(core)
        self._sessions = sessions

    async def shell_command(
        self,
        *,
        command: str,
        cwd: str,
        timeout_sec: int,
        output_encoding: str,
        cid: str,
        sid: str,
        run_id: str,
        environment_id: str,
        sandbox_mode: str,
        sandbox_permissions: SandboxPermission,
        additional_permissions: PermissionProfile | None,
    ) -> dict[str, typing.Any]:
        """按当前权限执行单条命令并返回受限长度的输出。"""
        cmd = str(command or "")
        if not cmd.strip():
            return self.fail_result("command_empty")
        try:
            permission = normalize_sandbox_permission(sandbox_permissions)
            sandbox_mode = effective_sandbox_mode(sandbox_mode, permission)
        except ValueError as exc:
            return self.fail_result(
                "sandbox_permissions_invalid",
                command=cmd,
                detail=str(exc),
            )
        if permission == "with_additional_permissions" and additional_permissions is None:
            return self.fail_result(
                "additional_permissions_required",
                command=cmd,
            )
        if permission != "with_additional_permissions" and additional_permissions is not None:
            return self.fail_result(
                "additional_permissions_unexpected",
                command=cmd,
            )
        if sandbox_mode not in {
            "danger-full-access",
            "read-only",
            "workspace-read",
            "workspace-write",
        }:
            return self.fail_result(
                "sandbox_mode_invalid",
                command=cmd,
                sandbox_mode=sandbox_mode,
            )

        try:
            normalized_output_encoding = normalize_process_output_encoding(output_encoding)
        except ValueError:
            return self.fail_result(
                "output_encoding_invalid",
                command=cmd,
                output_encoding=str(output_encoding or "")
            )

        workdir = self.resolve_path(cwd)
        if not workdir.is_dir():
            data = {
                "cwd": cwd,
                "command": cmd,
                "error": "cwd_not_directory"
            }
            return {
                "ok": False,
                "text": "shell_command cwd is not a directory",
                "attachments": [],
                "data": data,
                "logs": []
            }

        normalized_additional_permissions: PermissionProfile | None = None
        if additional_permissions is not None:
            try:
                normalized_additional_permissions = normalize_permission_profile(
                    additional_permissions,
                    cwd=workdir,
                )
            except ValueError as exc:
                return self.fail_result(
                    "additional_permissions_invalid",
                    command=cmd,
                    detail=str(exc),
                )

        effective_timeout = max(1, int(timeout_sec or SHELL_COMMAND_DEFAULT_TIMEOUT_SEC))
        long_task = effective_timeout >= self.LONG_TASK_TIMEOUT_SEC
        output_limit = self.LONG_TASK_OUTPUT_LIMIT if long_task else self.max_output_chars

        env = os.environ.copy()
        runtime = ShellRuntimeResolver.resolve(env=env)

        runtime_info = {
            "name": runtime.name,
            "syntax": runtime.syntax,
            "executable": runtime.executable,
            "source": runtime.source,
            "sandbox_mode": sandbox_mode,
            "sandbox_permissions": permission,
        }
        if normalized_additional_permissions is not None:
            runtime_info["additional_permissions"] = normalized_additional_permissions

        exec_cmd = list(runtime.prefix or [])
        exec_cmd.append(cmd)

        try:
            if sandbox_mode in {"read-only", "workspace-read", "workspace-write"}:
                capture = await self._run_sandbox_capture(
                    command=cmd,
                    args=tuple(exec_cmd),
                    cwd=str(workdir),
                    env=env,
                    timeout_sec=effective_timeout,
                    sandbox_mode=sandbox_mode,
                    additional_permissions=normalized_additional_permissions,
                    cid=cid,
                    sid=sid,
                    run_id=run_id,
                    environment_id=environment_id,
                )
            else:
                capture = await ProcessCapture.run_shell(
                    cmd,
                    shell=runtime.prefix or None,
                    cwd=str(workdir),
                    env=env,
                    timeout_sec=effective_timeout,
                    buffer_limit_bytes=max(output_limit * 2, output_limit + 4096)
                )
        except SandboxError as exc:
            failure = map_sandbox_failure(exc)
            return self.fail_result(
                failure.reason,
                tool="shell_command",
                command=cmd,
                cwd=self.relative_path(workdir),
                sandbox_mode=sandbox_mode,
                sandbox_permissions=permission,
                execution_backend=sandbox_backend_name(),
                backend_code=failure.backend_code,
                stage=failure.stage,
                retryable=failure.retryable,
                detail=failure.detail,
            )
        except Exception as exc:
            observe_exception(
                "shell_command.internal_error",
                exc,
                tool="shell_command",
                execution_backend=(
                    sandbox_backend_name()
                    if sandbox_mode in {
                        "read-only",
                        "workspace-read",
                        "workspace-write",
                    }
                    else "local"
                ),
            )
            return self.fail_result(
                "tool_internal_error",
                tool="shell_command",
                command=cmd,
                cwd=self.relative_path(workdir),
                sandbox_mode=sandbox_mode,
                execution_backend=(
                    sandbox_backend_name()
                    if sandbox_mode in {
                        "read-only",
                        "workspace-read",
                        "workspace-write",
                    }
                    else "local"
                ),
                exception_type=type(exc).__name__,
            )

        elapsed_ms = capture.elapsed_ms
        decoded_output = CapturedOutputDecoder(
            encoding=normalized_output_encoding,
            line_limit=self.OUTPUT_LINE_MAX_CHARS,
        ).decode(capture)
        detected_output_encodings_by_stream = {
            stream: list(encodings)
            for stream, encodings in decoded_output.stream_encodings.items()
        }

        raw_stdout = decoded_output.stdout
        raw_stderr = decoded_output.stderr
        out_text = self.clip_output(raw_stdout, max_chars=output_limit)
        err_text = self.clip_output(raw_stderr, max_chars=output_limit)
        exit_code = int(capture.exit_code or 0)
        ok = (exit_code == 0) and not capture.timed_out
        stdout_truncated = capture.stdout_dropped > 0 or len(raw_stdout) > output_limit
        stderr_truncated = capture.stderr_dropped > 0 or len(raw_stderr) > output_limit

        observe(
            "native_shell.complete",
            ok=ok,
            exit_code=exit_code,
            elapsed_ms=elapsed_ms,
            timed_out=capture.timed_out,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
        )

        data = {
            "command": cmd,
            "resolved_command": exec_cmd,
            "cwd": self.relative_path(workdir),
            **self.core.local_command_metadata(),
            "runtime": runtime_info,
            "runtime_name": runtime.name,
            "sandbox_mode": sandbox_mode,
            "sandbox_permissions": permission,
            "execution_backend": (
                sandbox_backend_name()
                if sandbox_mode in {"read-only", "workspace-read", "workspace-write"}
                else "local"
            ),
            "long_task": long_task,
            "timeout_sec": effective_timeout,
            "output_limit": output_limit,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "truncated": stdout_truncated or stderr_truncated,
            "exit_code": exit_code,
            "timed_out": capture.timed_out,
            "elapsed_ms": elapsed_ms,
            "output_encoding": normalized_output_encoding,
            "detected_output_encodings": list(decoded_output.encodings),
            "detected_output_encodings_by_stream": detected_output_encodings_by_stream,
            "output_encoding_ambiguous": decoded_output.ambiguous,
            "stdout": out_text,
            "stderr": err_text,
            "output_lines": list(decoded_output.output_lines)
        }

        if capture.execution_outcome_unknown:
            data["execution_outcome_unknown"] = True

        if not ok:
            if capture.execution_outcome_unknown:
                data["reason"] = "execution_outcome_unknown"
            elif denial_evidence := classify_sandbox_denial(
                backend=str(data["execution_backend"]),
                runtime_name=runtime.name,
                command=cmd,
                exit_code=exit_code,
                stderr=raw_stderr,
                timed_out=capture.timed_out,
                execution_outcome_unknown=capture.execution_outcome_unknown,
            ):
                data["reason"] = "sandbox_denied"
                data["evidence_source"] = denial_evidence.evidence_source
                data["evidence_code"] = denial_evidence.evidence_code
                data["stage"] = denial_evidence.stage
            else:
                data["reason"] = (
                    "command_timed_out"
                    if capture.timed_out
                    else "command_failed"
                )
            self.core.enrich_failure_facts(data)

        return {
            "ok": ok,
            "text": f"shell_command {'ok' if ok else 'failed'} exit_code={exit_code} elapsed_ms={elapsed_ms}",
            "attachments": [],
            "data": data,
            "logs": []
        }

    async def _run_sandbox_capture(
        self,
        *,
        command: str,
        args: tuple[str, ...],
        cwd: str,
        env: dict[str, str],
        timeout_sec: int,
        sandbox_mode: str,
        additional_permissions: PermissionProfile | None,
        cid: str,
        sid: str,
        run_id: str,
        environment_id: str,
    ) -> CapturedProcessResult:
        """通过 Eidos 沙箱执行一次命令并转换为统一捕获结果。"""
        started = time.perf_counter()
        session = await self._sessions.start(ProcessSessionSpec(
            command=command,
            args=args,
            cwd=cwd,
            display_cwd=self.relative_path(self.resolve_path(cwd)),
            runtime={
                "name": sandbox_backend_name(),
                "source": sandbox_backend_name(),
            },
            origin="tool",
            timeout_sec=max(1, int(timeout_sec)),
            idle_timeout_sec=max(1, int(timeout_sec)),
            owner_cid=str(cid or ""),
            owner_sid=str(sid or ""),
            owner_run_id=str(run_id or ""),
            environment_id=str(environment_id or "").strip() or "default",
            stdin_enabled=False,
            env=env,
            sandbox_mode=sandbox_mode,
            additional_permissions=additional_permissions,
        ))

        timed_out: bool = False
        try:
            await wait_for_process(session.process, max(1, int(timeout_sec)) * 1000)
            if session.process.returncode is None:
                timed_out = True
                await self._sessions.apply(session, control="kill")
                await wait_for_process(session.process, 1000)

            await self._sessions.finalize_if_exited(session)
            output = await self._sessions.byte_output_snapshot(session)
            if isinstance(session.process, SandboxProcess) and session.process.timed_out:
                timed_out = True

            exit_code = session.process.returncode
            if exit_code is None:
                exit_code = -1
            return CapturedProcessResult(
                exit_code=int(exit_code),
                stdout=output.stdout,
                stderr=output.stderr,
                output_records=output.output_records,
                stdout_dropped=output.stdout_dropped,
                stderr_dropped=output.stderr_dropped,
                timed_out=timed_out,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                execution_outcome_unknown=(
                    isinstance(session.process, SandboxProcess)
                    and session.process.execution_outcome_unknown
                ),
            )
        except asyncio.CancelledError:
            await self._sessions.apply(session, control="kill")
            raise
        finally:
            self._sessions.remove(session.session_id)


if __name__ == '__main__':
    pass
