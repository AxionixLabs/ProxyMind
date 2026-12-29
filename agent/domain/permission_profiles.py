# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import typing
from pathlib import Path

__all__ = (
    "PermissionProfile",
    "PermissionValue",
    "normalize_permission_profile",
    "normalize_working_directory",
)


PermissionScalar: typing.TypeAlias = None | bool | int | float | str
PermissionValue: typing.TypeAlias = (
    PermissionScalar
    | list["PermissionValue"]
    | dict[str, "PermissionValue"]
)
PermissionProfile: typing.TypeAlias = dict[str, PermissionValue]


def normalize_permission_profile(
    value: object,
    *,
    cwd: str | os.PathLike[str] | None,
) -> PermissionProfile:
    """校验并规范化权限申请及其中的工作区相对路径。"""
    if not isinstance(value, dict):
        raise ValueError("permissions must be an object")

    unknown = set(value).difference({"network", "file_system"})
    if unknown:
        raise ValueError(
            "permissions contains unsupported fields: "
            + ", ".join(sorted(str(item) for item in unknown))
        )

    result: PermissionProfile = {}
    network = value.get("network")
    if network is not None:
        if not isinstance(network, dict):
            raise ValueError("permissions.network must be an object")
        unknown_network = set(network).difference({"enabled"})
        if unknown_network:
            raise ValueError(
                "permissions.network contains unsupported fields: "
                + ", ".join(sorted(str(item) for item in unknown_network))
            )
        enabled = network.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("permissions.network.enabled must be boolean")
        if enabled is not None:
            result["network"] = {"enabled": enabled}

    file_system = value.get("file_system")
    if file_system is not None:
        if not isinstance(file_system, dict):
            raise ValueError("permissions.file_system must be an object")
        unknown_file_system = set(file_system).difference({
            "read",
            "write",
            "entries",
            "glob_scan_max_depth",
        })
        if unknown_file_system:
            raise ValueError(
                "permissions.file_system contains unsupported fields: "
                + ", ".join(sorted(str(item) for item in unknown_file_system))
            )

        normalized_file_system: dict[str, PermissionValue] = {}
        for access in ("read", "write"):
            paths = file_system.get(access)
            if paths is None:
                continue
            if not isinstance(paths, list):
                raise ValueError(f"permissions.file_system.{access} must be a list")
            normalized_paths: list[PermissionValue] = []
            for path in paths:
                if not isinstance(path, str) or not path.strip():
                    raise ValueError(
                        f"permissions.file_system.{access} must contain non-empty strings"
                    )
                normalized_path = _normalize_permission_path(path, cwd)
                if normalized_path not in normalized_paths:
                    normalized_paths.append(normalized_path)
            if normalized_paths:
                normalized_file_system[access] = normalized_paths

        entries = file_system.get("entries")
        if entries is not None:
            if not isinstance(entries, list):
                raise ValueError("permissions.file_system.entries must be a list")
            normalized_entries: list[PermissionValue] = []
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError(
                        "permissions.file_system.entries must contain objects"
                    )
                unsupported = set(entry).difference({
                    "path",
                    "access",
                    "missing_path_behavior",
                })
                if unsupported:
                    raise ValueError(
                        "permissions.file_system entry contains unsupported fields: "
                        + ", ".join(sorted(str(item) for item in unsupported))
                    )
                path = entry.get("path")
                access = str(entry.get("access") or "").strip().casefold()
                if access not in {"read", "write", "deny"}:
                    raise ValueError(
                        "permissions.file_system entry access must be read, write or deny"
                    )
                normalized_entry = _copy_object(
                    entry,
                    field_name="permissions.file_system entry",
                )
                normalized_entry["path"] = _normalize_permission_path(path, cwd)
                normalized_entry["access"] = access
                if normalized_entry not in normalized_entries:
                    normalized_entries.append(normalized_entry)
            if normalized_entries:
                normalized_file_system["entries"] = normalized_entries

        depth = file_system.get("glob_scan_max_depth")
        if depth is not None:
            if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
                raise ValueError(
                    "permissions.file_system.glob_scan_max_depth must be a positive integer"
                )
            normalized_file_system["glob_scan_max_depth"] = depth

        if normalized_file_system:
            result["file_system"] = normalized_file_system

    if not result:
        raise ValueError("permissions must contain at least one permission")
    return result


def normalize_working_directory(
    value: str | os.PathLike[str] | None,
) -> str:
    """将工作目录规范化为权限身份使用的稳定路径。"""
    raw = str(value or ".").strip()
    try:
        return str(Path(raw).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return raw


def _normalize_permission_path(
    value: object,
    cwd: str | os.PathLike[str] | None,
) -> PermissionValue:
    """将权限路径按当前工作目录转换为稳定表示。"""
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("permission path must be non-empty")
        if any(token in raw for token in ("*", "?", "[")):
            return raw
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path(normalize_working_directory(cwd)) / path
        try:
            return str(path.resolve())
        except (OSError, RuntimeError, ValueError):
            return str(path)
    if isinstance(value, dict):
        path_value = value.get("path") or value.get("pattern")
        path_kind = str(value.get("type") or value.get("kind") or "path").strip()
        if not isinstance(path_value, str) or not path_value.strip():
            raise ValueError("structured permission path must contain path or pattern")
        normalized = _copy_object(value, field_name="structured permission path")
        key = "pattern" if path_kind in {"glob_pattern", "glob"} else "path"
        normalized[key] = _normalize_permission_path(path_value, cwd)
        return normalized
    raise ValueError("permission path must be a string or object")


def _copy_object(value: dict[object, object], *, field_name: str) -> PermissionProfile:
    result: PermissionProfile = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{field_name} contains a non-string field")
        result[key] = _copy_value(item, field_name=f"{field_name}.{key}")
    return result


def _copy_value(value: object, *, field_name: str) -> PermissionValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [
            _copy_value(item, field_name=field_name)
            for item in value
        ]
    if isinstance(value, dict):
        return _copy_object(value, field_name=field_name)
    raise ValueError(f"{field_name} contains an unsupported value")


if __name__ == '__main__':
    pass
