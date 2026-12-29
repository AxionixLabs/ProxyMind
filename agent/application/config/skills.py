# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass
from pathlib import Path

from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class SkillSpec:
    """保存内核发现的技能元数据，供当前工作区的菜单和输入补全使用。"""

    name: str
    description: str
    source: str
    root: Path
    entry: Path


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


if __name__ == '__main__':
    pass
