# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import ast
import json
import os
import threading
from collections.abc import Iterable
from pathlib import Path

from agent.domain.approvals import (
    ManagedNetworkRule,
    NetworkDecision,
    NetworkProtocol,
)
from infrastructure.config.paths import default_config_home
from metadata import const


def _network_allow(statement: ast.stmt) -> ManagedNetworkRule | None:
    """仅解析显式网络允许规则，不执行文件内容或解释命令规则。"""
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return None
    call = statement.value
    if not isinstance(call.func, ast.Name) or call.func.id != "network_rule" or call.args:
        return None
    fields: dict[str, str | int | None] = {}
    for item in call.keywords:
        if item.arg not in {"host", "protocol", "port", "decision", "justification"} or item.arg in fields:
            return None
        if not isinstance(item.value, ast.Constant):
            return None
        value = item.value.value
        if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int))):
            return None
        fields[item.arg] = value
    host, protocol, port = fields.get("host"), fields.get("protocol"), fields.get("port")
    if fields.get("decision") != "allow" or not isinstance(host, str) or not isinstance(protocol, str):
        return None
    if port is not None and not isinstance(port, int):
        return None
    try:
        return ManagedNetworkRule(host.strip(), NetworkProtocol(protocol), NetworkDecision.ALLOW, port)
    except ValueError:
        return None


class NetworkRuleStore:
    """为宿主受管代理读取和追加网络授权，保留文件中的其他配置。"""

    def __init__(
        self, workspace_root: str | Path, *, rules_paths: Iterable[Path] | None = None,
        writable_rules_path: Path | None = None,
    ) -> None:
        """根据工作区和配置目录加载网络规则。"""
        self.workspace_root = Path(workspace_root).resolve()
        self.writable_rules_path = writable_rules_path or default_config_home() / "rules" / "default.rules"
        self._write_lock = threading.Lock()
        self.rules: list[ManagedNetworkRule] = []
        for path in self._discover_rules_paths() if rules_paths is None else rules_paths:
            try:
                statements = ast.parse(path.read_text(encoding=const.CHARSET)).body
            except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
                continue
            for statement in statements:
                rule = _network_allow(statement)
                if rule is not None and rule not in self.rules:
                    self.rules.append(rule)

    def persist_network_rule(self, rule: ManagedNetworkRule) -> Path:
        """仅追加用户已确认的网络允许规则。"""
        if rule.decision is not NetworkDecision.ALLOW:
            raise ValueError("only allow rules can be persisted at runtime")
        host = rule.host.strip()
        with self._write_lock:
            if any(existing.host.casefold().rstrip(".") == host.casefold().rstrip(".")
                   and existing.protocol == rule.protocol and existing.port == rule.port for existing in self.rules):
                return self.writable_rules_path
            target = self.writable_rules_path
            target.parent.mkdir(parents=True, exist_ok=True)
            suffix = f", port={rule.port}" if rule.port is not None else ""
            entry = (
                f'network_rule(host={json.dumps(host, ensure_ascii=False)}, '
                f'protocol="{rule.protocol.value}", decision="allow"{suffix})\n'
            )
            with target.open("a+b") as stream:
                if stream.tell():
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        entry = "\n" + entry
                stream.write(entry.encode(const.CHARSET))
            self.rules.append(rule)
        return self.writable_rules_path

    @staticmethod
    def _rule_files(directories: Iterable[Path]) -> list[Path]:
        """依次收集去重后的规则文件。"""
        files: list[Path] = []
        seen: set[Path] = set()
        for directory in directories:
            for path in sorted(directory.glob("*.rules")):
                resolved = path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(resolved)
        return files

    def _discover_rules_paths(self) -> tuple[Path, ...]:
        """沿用配置、工作区及指定规则目录的加载顺序。"""
        directories: list[Path] = []
        seen_directories: set[Path] = set()

        def add_directory(directory_path: Path) -> None:
            """添加有效且尚未读取的目录。"""
            target = directory_path.expanduser().resolve()
            if target not in seen_directories and target.is_dir():
                seen_directories.add(target)
                directories.append(target)

        add_directory(default_config_home() / "rules")

        ancestors = [self.workspace_root, *self.workspace_root.parents]
        for ancestor in reversed(ancestors):
            add_directory(ancestor / f".{const.APP_NAME}" / "rules")

        requirement_value = (
            os.environ.get(f"{const.APP_NAME.upper()}_REQUIREMENTS_RULES")
            or ""
        )
        requirement_files: list[Path] = []
        for raw_path in requirement_value.split(os.pathsep):
            if raw_path.strip():
                requirement_path = Path(raw_path).expanduser()
                if requirement_path.is_file():
                    requirement_files.append(requirement_path.resolve())
                    continue
                add_directory(requirement_path)
        discovered = self._rule_files(directories)
        for requirement_path in requirement_files:
            if requirement_path not in discovered:
                discovered.append(requirement_path)
        return tuple(discovered)


if __name__ == '__main__':
    pass
