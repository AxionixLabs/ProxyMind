# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing
from dataclasses import dataclass
from pathlib import Path

from agent.protocol.json_value import ThawedJsonValue

SKILL_SIGILS = frozenset(("$", "@"))
# 这些 token 属于 shell 参数展开，不应被 skill 菜单接管。
_COMMON_SHELL_VARIABLES = frozenset({
    "PATH", "HOME", "USER", "SHELL", "PWD", "TMPDIR", "TEMP", "TMP",
    "LANG", "TERM", "XDG_CONFIG_HOME",
})


@dataclass(frozen=True, slots=True)
class SkillSpec:
    """保存内核发现的技能元数据，供当前工作区的菜单和输入补全使用。"""

    name: str
    description: str
    source: str
    root: Path
    entry: Path


def is_shell_variable_token(token: str) -> bool:
    """判断 token 是否属于 shell 变量或位置参数语法。"""
    if not token.startswith("$"):
        return False
    name = token[1:]
    if not name:
        return False
    if name == "_" or name.startswith("-") or name[0].isdigit():
        return True
    # 仅排除大写的常见环境变量，保留 lowercase skill 名称（例如 `$home`）。
    return name.upper() == name and name in _COMMON_SHELL_VARIABLES


def has_plain_skill_reference(text: str) -> bool:
    """排除金额、环境变量和链接，避免普通消息依赖技能目录查询。"""
    if "$" not in text:
        return False
    for match in re.finditer(r"(?<![\w-])\$[\w.:-]+", text):
        if is_shell_variable_token(match[0].rstrip(".:")):
            continue
        if match.start() and text[match.start() - 1] == "[" and text.startswith("](", match.end()):
            continue
        return True
    return False


def iter_known_skill_tokens(
    text: str, *, skills: typing.Iterable[SkillSpec], offset: int = 0,
) -> typing.Iterator[tuple[int, int, str]]:
    """按相同的名称和边界规则识别编辑器与提交正文中的已知技能。"""
    if not any(sigil in text for sigil in SKILL_SIGILS):
        return
    names = {skill.name.lower() for skill in skills if skill.name}
    if not names:
        return
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    for match in re.finditer(rf"(?<![\w-])[$@]({alternatives})(?![\w-])", text, re.IGNORECASE):
        if not is_shell_variable_token(match[0]):
            yield offset + match.start(), offset + match.end(), match[1].lower()


@typing.runtime_checkable
class SkillCatalogReceiver(typing.Protocol):
    """接收内核刷新后的技能目录，交互前端只能替换当前工作区的补全快照。"""

    def refresh_skills(self, cwd: str, skills: tuple[SkillSpec, ...]) -> None:
        """在输入界面存活期间应用已按用户配置筛选的技能。"""
        ...


@dataclass(frozen=True, slots=True)
class SkillSelection:
    """统一内核和选择界面的名称过滤规则，禁用优先。"""

    enabled: frozenset[str]
    disabled: frozenset[str]

    @classmethod
    def parse(cls, settings: ThawedJsonValue) -> "SkillSelection":
        """只接受配置中有效的技能名称。"""
        table = settings if isinstance(settings, dict) else {}

        def names(key: str) -> frozenset[str]:
            """去除空名称并忽略大小写。"""
            values = table.get(key)
            if not isinstance(values, list):
                return frozenset()
            return frozenset(item.strip().casefold() for item in values if isinstance(item, str) and item.strip())

        return cls(names("enabled"), names("disabled"))

    def allows(self, name: str) -> bool:
        """判断技能能否进入下一轮和本地补全列表。"""
        key = name.strip().casefold()
        return key not in self.disabled and (not self.enabled or key in self.enabled)

    def selected(self, catalog: tuple[SkillSpec, ...]) -> tuple[SkillSpec, ...]:
        """按内核返回顺序筛选本次目录。"""
        return tuple(item for item in catalog if self.allows(item.name))

    def mentioned(self, message: str, catalog: tuple[SkillSpec, ...]) -> tuple[SkillSpec, ...]:
        """绑定普通美元符号引用，显式链接由内核处理，文件引用不参与匹配。"""
        enabled = self.selected(catalog)
        names = {
            name for start, end, name in iter_known_skill_tokens(message, skills=enabled)
            if message[start] == "$" and not (
                start > 0 and message[start - 1] == "[" and message.startswith("](", end)
            )
        }
        return tuple(item for item in enabled if item.name.lower() in names)


if __name__ == '__main__':
    pass
