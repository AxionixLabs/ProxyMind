# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import contextlib
import os
import tempfile
import tomllib
import typing
from collections.abc import (
    Callable,
    MutableMapping,
)
from pathlib import Path

import tomlkit
from tomlkit.items import (
    AoT,
    Comment,
    InlineTable,
    Null,
    Table,
    Whitespace,
)
from tomlkit.toml_document import TOMLDocument

from infrastructure.config.paths import default_config_home
from infrastructure.config.providers import (
    DEFAULT_PROVIDER_ID,
    DEFAULT_REASONING_EFFORT,
)
from metadata import const

ConfigBody = list[tuple[typing.Any, typing.Any]]

TableLocation = tuple[Table, ConfigBody | None]

DEFAULT_CONFIG_TEXT = f"""model = ""
model_reasoning_effort = "{DEFAULT_REASONING_EFFORT}"
model_provider = "{DEFAULT_PROVIDER_ID}"
project_root_markers = [".git"]
approvals_reviewer = "user"
network_access = "restricted"

[model_providers.{DEFAULT_PROVIDER_ID}]
name = "{DEFAULT_PROVIDER_ID}"
wire_api = "responses"
base_url = ""

[skills]
enabled = []
disabled = []

[features]
js_repl = true
computer = true
subagents = false
exec_permission_approvals = false
request_permissions_tool = false

[hooks]

[agents]
max_concurrent_threads_per_session = 4
max_depth = 1

[mcp_servers]

[projects]
"""


class ConfigStoreError(ValueError):
    """表示配置文档无法读取或写入。"""


def default_config_path() -> Path:
    """返回默认配置文件路径。"""
    return default_config_home() / "config.toml"


class ConfigStore(object):
    """保真读取并原子更新 TOML 配置文档。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()

    def ensure(self) -> Path:
        """确保默认配置文档存在。"""
        if not self.path.exists():
            self._write_text(DEFAULT_CONFIG_TEXT)
        return self.path

    def read_document(self, *, create: bool = True) -> TOMLDocument:
        """读取保留格式信息的 TOML 文档。"""
        target = self.ensure() if create else self.path
        try:
            text = target.read_text(encoding=const.CHARSET)
        except OSError as error:
            raise ConfigStoreError(
                f"config is not readable: {target}"
            ) from error

        try:
            return tomlkit.parse(text or DEFAULT_CONFIG_TEXT)
        except tomlkit.exceptions.ParseError as error:
            line, column = error.line, error.col
            raise ConfigStoreError(f"config is invalid: {target} (line {line}, column {column})") from error
        except (TypeError, ValueError) as error:
            raise ConfigStoreError(f"config is invalid: {target}") from error

    def read_raw(self, *, create: bool = True) -> dict[str, typing.Any]:
        """在 TOML 适配边界读取不丢失未知字段的动态配置字典。"""
        return dict(self.read_document(create=create).unwrap())

    def update(
        self,
        values: dict[tuple[str, ...], object],
        *,
        delete_paths: typing.Iterable[tuple[str, ...]] = (),
        validate: Callable[[dict[str, object]], None] | None = None
    ) -> dict[str, object]:
        """校验候选文档后更新指定点路径并保留其他格式。"""
        document = self.read_document()

        for path in delete_paths:
            self._delete_path(document, path)
        for path, value in values.items():
            self._set_path(document, path, value)

        candidate = dict(document.unwrap())
        if validate is not None:
            validate(candidate)

        compact = self._compact_model_tables(document)
        self._ensure_table_group_spacing(compact)
        text = tomlkit.dumps(compact)
        if compact is not document and document.body[-1][1] is document["profiles"]:
            text = text.rstrip("\n") + "\n"
        try:
            if tomllib.loads(text) != candidate:
                raise ConfigStoreError("config serialization changed the document")
        except tomllib.TOMLDecodeError as error:
            raise ConfigStoreError("config serialization produced invalid TOML") from error
        self._write_text(text)
        return candidate

    def delete(
        self,
        paths: typing.Iterable[tuple[str, ...]],
        *,
        validate: Callable[[dict[str, object]], None] | None = None
    ) -> dict[str, object]:
        """校验候选文档后删除指定点路径并保留其他格式。"""
        return self.update({}, delete_paths=paths, validate=validate)

    @staticmethod
    def _inline_model_entry(entry: Table | InlineTable) -> InlineTable:
        """重建单行配置，避免给已解析的内联表增删字段时遗留错误的分隔符。"""
        inline = tomlkit.inline_table()
        if entry:
            inline.append(None, tomlkit.ws(" "))
            inline.update(entry.unwrap())
            inline.append(None, tomlkit.ws(" "))
        return inline

    @staticmethod
    def _has_model_comments(table: Table) -> bool:
        """保留手写表头和字段注释，避免折叠时丢失说明。"""
        return bool(table.trivia.comment) or any(
            isinstance(item, Comment) or (key is not None and item.trivia.comment)
            for key, item in table.value.body
        )

    @classmethod
    def _compact_capabilities(cls, provider: Table) -> None:
        """将能力写为供应商内的点键，带版本号的模型名称始终作为单个键处理。"""
        models = provider.get("models")
        if not isinstance(models, MutableMapping) or not models:
            return
        entries = list(models.items())
        body = provider.value.body
        if all(isinstance(entry, InlineTable) for _, entry in entries) and any(
            key is not None and key.key == "models" and key.is_dotted() for key, _ in body
        ):
            for name, entry in entries:
                models[name] = cls._inline_model_entry(entry)
            return
        if isinstance(models, Table) and cls._has_model_comments(models):
            return
        if any(
            not isinstance(entry, (Table, InlineTable))
            or isinstance(entry, Table) and cls._has_model_comments(entry)
            for _, entry in entries
        ):
            return
        # 移除子表前的空行，保留容器中其他键的位置索引。
        for index, (key, _) in enumerate(body):
            if index and key is not None and key.key == "models" and isinstance(body[index - 1][1], Whitespace):
                body[index - 1] = None, Null()
        del provider["models"]
        for name, entry in entries:
            inline = cls._inline_model_entry(entry)
            inline.trivia.comment = entry.trivia.comment
            inline.trivia.comment_ws = entry.trivia.comment_ws
            provider.append(tomlkit.key(["models", name]), inline)

    @classmethod
    def _compact_model_tables(cls, document: TOMLDocument) -> TOMLDocument:
        """将命名预设集中到供应商前的单个表中，其余配置保持原顺序。"""
        profiles = document.get("profiles")
        if isinstance(profiles, Table):
            for name, entry in list(profiles.items()):
                if isinstance(entry, InlineTable) or (
                    isinstance(entry, Table) and not cls._has_model_comments(entry)
                ):
                    profiles[name] = cls._inline_model_entry(entry)
            if profiles.is_super_table() and all(isinstance(value, InlineTable) for value in profiles.values()):
                explicit = tomlkit.table(is_super_table=False)
                explicit.update(profiles)
                document["profiles"] = explicit
                profiles = explicit

        providers = document.get("model_providers")
        if not isinstance(providers, MutableMapping):
            return document
        for provider in providers.values():
            if isinstance(provider, Table):
                cls._compact_capabilities(provider)

        if not isinstance(profiles, Table) or not isinstance(providers, Table):
            return document
        keys = [key.key for key, _ in document.body if key is not None]
        if keys.index("profiles") < keys.index("model_providers"):
            return document
        ordered = tomlkit.document()
        for key, item in document.body:
            if item is profiles:
                continue
            if item is providers:
                ordered.append("profiles", profiles)
            ordered.append(key, item)
        profiles.trivia.indent = ""
        if providers.is_super_table():
            providers.trivia.indent = ""
        return ordered

    @staticmethod
    def _set_path(
        document: TOMLDocument,
        path: tuple[str, ...],
        value: object
    ) -> None:
        """在 TOML 文档中设置一个非空点路径。"""
        if not path or any(not component for component in path):
            raise ConfigStoreError("config path is empty")

        target: MutableMapping[str, typing.Any] = document
        for component in path[:-1]:
            child = target.get(component)
            if not isinstance(child, MutableMapping):
                child = tomlkit.table()
                target[component] = child
            target = child
        target[path[-1]] = tomlkit.item(value)

    @classmethod
    def _ensure_table_group_spacing(cls, document: TOMLDocument) -> None:
        """在相邻配置表之间保留一个空行。"""
        root_tables = [
            (index, item)
            for index, (key, item) in enumerate(document.body)
            if key is not None and isinstance(item, (AoT, Table))
        ]
        tables = [
            table
            for _index, item in root_tables
            for table in cls._rendered_tables(item, document.body)
        ]
        if root_tables and tables:
            cls._separate_first_table(
                document.body,
                root_tables[0][0],
                tables[0][0],
            )
        for (previous, _body), (following, body) in zip(
            tables,
            tables[1:],
        ):
            if cls._separate_boundary_comments(
                previous,
                following,
                body,
            ):
                continue
            last = next((item for _, item in reversed(previous.value.body) if not isinstance(item, Null)), None)
            if isinstance(last, Whitespace):
                continue
            if "\n" not in following.trivia.indent:
                following.trivia.indent = f"\n{following.trivia.indent}"

    @classmethod
    def _separate_first_table(
        cls,
        body: ConfigBody,
        table_index: int,
        table: Table
    ) -> None:
        """在顶层字段与第一个配置表之间保留一个空行。"""
        insert_at = table_index
        while (
            insert_at > 0
            and isinstance(body[insert_at - 1][1], Comment)
        ):
            insert_at -= 1
        if insert_at == 0:
            return
        if insert_at < table_index:
            cls._ensure_blank_line_at(body, insert_at)
            return
        if (
            not isinstance(body[insert_at - 1][1], Whitespace)
            and "\n" not in table.trivia.indent
        ):
            table.trivia.indent = f"\n{table.trivia.indent}"

    @classmethod
    def _rendered_tables(
        cls,
        item: object,
        body: ConfigBody | None
    ) -> typing.Iterator[TableLocation]:
        """按序返回配置组中实际输出的表及其所在容器。"""
        if isinstance(item, AoT):
            for table in item.body:
                yield table, None
                for child_key, child in table.value.body:
                    if child_key is not None and isinstance(
                        child,
                        (AoT, Table),
                    ):
                        yield from cls._rendered_tables(
                            child,
                            table.value.body,
                        )
            return
        if not isinstance(item, Table):
            return
        if not item.is_super_table():
            yield item, body
        for child_key, child in item.value.body:
            if child_key is not None and isinstance(child, (AoT, Table)):
                yield from cls._rendered_tables(child, item.value.body)

    @classmethod
    def _separate_boundary_comments(
        cls,
        previous: Table,
        following: Table,
        body: ConfigBody | None
    ) -> bool:
        """分隔相邻表之间的连续注释并识别已有空行。"""
        if body is not None:
            table_index = next(
                (
                    index
                    for index, (_key, item) in enumerate(body)
                    if item is following
                ),
                None,
            )
            if table_index:
                insert_at = table_index
                while (
                    insert_at > 0
                    and isinstance(body[insert_at - 1][1], Comment)
                ):
                    insert_at -= 1
                if insert_at < table_index:
                    cls._ensure_blank_line_at(body, insert_at)
                    return True
                if isinstance(body[insert_at - 1][1], Whitespace):
                    return True

        previous_body = previous.value.body
        if previous_body and isinstance(previous_body[-1][1], Comment):
            insert_at = len(previous_body)
            while (
                insert_at > 0
                and isinstance(previous_body[insert_at - 1][1], Comment)
            ):
                insert_at -= 1
            cls._ensure_blank_line_at(previous_body, insert_at)
            return True
        return False

    @staticmethod
    def _ensure_blank_line_at(body: ConfigBody, index: int) -> None:
        """在容器指定位置之前保留一个空行。"""
        following = body[index][1]
        if "\n" in following.trivia.indent:
            return
        if index == 0:
            following.trivia.indent = f"\n{following.trivia.indent}"
            return
        previous = body[index - 1][1]
        if isinstance(previous, Whitespace):
            return
        trail = previous.trivia.trail
        if trail.endswith("\n\n"):
            return
        previous.trivia.trail = (
            f"{trail}\n" if trail.endswith("\n") else f"{trail}\n\n"
        )

    @staticmethod
    def _delete_path(document: TOMLDocument, path: tuple[str, ...]) -> None:
        """从 TOML 文档中删除一个已经存在的点路径。"""
        if not path or any(not component for component in path):
            raise ConfigStoreError("config path is empty")

        target: MutableMapping[str, typing.Any] = document
        for component in path[:-1]:
            child = target.get(component)
            if not isinstance(child, MutableMapping):
                raise ConfigStoreError(
                    f"config path does not exist: {'.'.join(path)}"
                )
            target = child
        if path[-1] not in target:
            raise ConfigStoreError(
                f"config path does not exist: {'.'.join(path)}"
            )
        del target[path[-1]]

    def _write_text(self, text: str) -> None:
        """在同目录中原子替换配置文档。"""
        descriptor: int | None = None
        temporary_path: Path | None = None

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
            )
            temporary_path = Path(temporary)
            with os.fdopen(
                descriptor,
                "w",
                encoding=const.CHARSET,
                newline="\n",
            ) as stream:
                descriptor = None
                stream.write(text)
                if text and not text.endswith("\n"):
                    stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, self.path)
        except OSError as error:
            raise ConfigStoreError(
                f"config is not writable: {self.path}"
            ) from error
        finally:
            if descriptor is not None:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
            if temporary_path is not None:
                with contextlib.suppress(OSError):
                    temporary_path.unlink(missing_ok=True)


if __name__ == '__main__':
    pass
