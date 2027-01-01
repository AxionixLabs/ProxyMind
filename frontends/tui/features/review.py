# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import enum
import typing
from collections.abc import Coroutine
from dataclasses import replace

from agent.protocol.failures import failure_message
from frontends.tui.contracts.menu import (
    CLOSE_MENU_FOOTER_HINT,
    STANDARD_MENU_FOOTER_HINT,
    MenuColumnWidthMode,
    MenuEmptyAcceptAction,
    MenuFooterTone,
    MenuOption,
    MenuRefresh,
    MenuRequest,
    MenuRowDisplay,
    MenuTextInputMode,
)
from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewTarget,
    ReviewUncommittedTarget,
)

REVIEW_PRESET_VIEW_ID: typing.Final[str] = "review:preset"
REVIEW_BRANCH_VIEW_ID: typing.Final[str] = "review:base-branch"
REVIEW_COMMIT_VIEW_ID: typing.Final[str] = "review:commit"
REVIEW_CUSTOM_VIEW_ID: typing.Final[str] = "review:custom"
REVIEW_FAILURE_VIEW_ID: typing.Final[str] = "review:catalog-failure"


class ReviewBranchCatalogValue(typing.Protocol):
    """描述 Review 分支选择器需要的稳定目录值。"""

    current_branch: str | None
    branches: tuple[str, ...]


class ReviewCommitValue(typing.Protocol):
    """描述 Review 提交选择器需要的稳定提交摘要。"""

    sha: str
    subject: str


class WorkspaceReviewCatalogPort(typing.Protocol):
    """查询工作区 Review 分支和提交目录，不拥有菜单状态。"""

    async def branch_catalog(self, cwd: str) -> ReviewBranchCatalogValue:
        """返回当前分支和已排序的本地分支。"""
        ...

    async def recent_commits(
        self,
        cwd: str,
        *,
        limit: int = 100,
    ) -> tuple[ReviewCommitValue, ...]:
        """返回最近的不可变提交摘要。"""
        ...


class WorkspaceReviewPreparationPort(typing.Protocol):
    """把 Review 目标冻结为派生事实和规范客户端工作区。"""

    async def freeze(
        self,
        cwd: str,
        target: ReviewTarget,
    ) -> ReviewTarget:
        """返回完整校验后的审查目标。"""
        ...


ReviewMenuResult: typing.TypeAlias = ReviewTarget | None


class ReviewMenuRuntimePort(typing.Protocol):
    """运行时拥有根菜单和目录查询任务，控制器只提供请求与异步结果。"""

    async def select_menu(self, request: MenuRequest) -> ReviewMenuResult:
        """打开根菜单并返回唯一目标或取消结果。"""
        ...

    def start_background_task(
        self,
        coroutine: Coroutine[None, None, None],
        *,
        name: str,
    ) -> asyncio.Task[None]:
        """托管与 TUI 生命周期一致的目录查询任务。"""
        ...


class _ReviewNavigation(enum.Enum):
    """标识根预设菜单内部的子视图导航。"""

    BASE_BRANCH = "base_branch"
    COMMIT = "commit"
    CUSTOM = "custom"


class ReviewMenuController:
    """组装一次 Review 目标选择会话及其异步目录导航。"""

    def __init__(
        self,
        runtime: ReviewMenuRuntimePort,
        catalog: WorkspaceReviewCatalogPort,
        *,
        workspace: str,
    ) -> None:
        """绑定菜单运行时、只读目录端口和工作区。"""
        self._runtime = runtime
        self._catalog = catalog
        self._workspace = workspace

    async def choose(self, *, instructions: str = "") -> ReviewMenuResult:
        """按行内指令或预设菜单返回一个类型化 Review 目标。"""
        normalized = instructions.strip()
        if normalized:
            return ReviewCustomTarget(instructions=normalized)
        result = await self._runtime.select_menu(self._preset_request())
        return result if _is_review_target(result) else None

    def _preset_request(self) -> MenuRequest:
        """返回与 Codex 排列和文案一致的 Review 预设菜单。"""
        return MenuRequest(
            title="Select a review preset",
            compact_title="Review",
            view_id=REVIEW_PRESET_VIEW_ID,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            footer_tone=MenuFooterTone.SECONDARY,
            row_display=MenuRowDisplay.WRAPPED,
            column_width_mode=MenuColumnWidthMode.AUTO_VISIBLE,
            options=(
                self._catalog_option("branch"),
                MenuOption(
                    ReviewUncommittedTarget(),
                    "Review uncommitted changes",
                    compact_label="Uncommitted",
                ),
                self._catalog_option("commit"),
                MenuOption(
                    _ReviewNavigation.CUSTOM,
                    "Custom review instructions",
                    compact_label="Custom",
                    child_menu=self._custom_prompt,
                ),
            ),
        )

    @staticmethod
    def _custom_prompt() -> MenuRequest:
        """构造由共享菜单编辑器拥有的多行自定义指令视图。"""
        return MenuRequest(
            title="Custom review instructions",
            view_id=REVIEW_CUSTOM_VIEW_ID,
            surface_style="",
            surface_horizontal_inset=0,
            text_input_mode=MenuTextInputMode.MULTILINE,
            text_input_max_rows=8,
            text_input_result_factory=ReviewCustomTarget,
            text_input_gutter="▌",
            search_placeholder="Type instructions and press Enter",
            empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            show_option_gutter=False,
            separate_options=False,
        )

    def _catalog_option(self, kind: typing.Literal["branch", "commit"]) -> MenuOption:
        """目录选择器入栈后再启动与该视图身份绑定的查询。"""
        branch = kind == "branch"
        picker = MenuRequest(
            title="Select a base branch" if branch else "Select a commit to review",
            compact_title="Base branch" if branch else "Commit",
            view_id=REVIEW_BRANCH_VIEW_ID if branch else REVIEW_COMMIT_VIEW_ID,
            searchable=True,
            search_prompt_prefix="",
            search_placeholder="Type to search branches" if branch else "Type to search commits",
            search_empty_text="no matches",
            empty_accept_action=MenuEmptyAcceptAction.IGNORE,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            footer_tone=MenuFooterTone.SECONDARY,
            row_display=MenuRowDisplay.WRAPPED,
            column_width_mode=MenuColumnWidthMode.AUTO_VISIBLE,
        )

        def start_load(refresh: MenuRefresh) -> None:
            """仅在选择器已经接管按键时启动后台查询。"""
            self._runtime.start_background_task(
                self._load_catalog(picker, refresh),
                name=f"review {kind} catalog",
            )

        return MenuOption(
            _ReviewNavigation.BASE_BRANCH if branch else _ReviewNavigation.COMMIT,
            "Review against a base branch" if branch else "Review a commit",
            "(PR Style)" if branch else "",
            compact_label="Base branch" if branch else "Commit",
            child_menu=lambda: replace(picker, status="Loading…", search_empty_text="", on_open=start_load),
        )

    async def _load_catalog(self, picker: MenuRequest, refresh: MenuRefresh) -> None:
        """只更新发起查询的视图，关闭或重新打开后的迟到结果失效。"""
        try:
            if picker.view_id == REVIEW_BRANCH_VIEW_ID:
                catalog = await self._catalog.branch_catalog(self._workspace)
                current = catalog.current_branch or "(detached HEAD)"
                options = tuple(
                    MenuOption(
                        ReviewBaseBranchTarget(branch=branch),
                        f"{current} -> {branch}",
                        compact_label=branch,
                        search_value=branch,
                    )
                    for branch in catalog.branches
                )
            else:
                commits = await self._catalog.recent_commits(self._workspace, limit=100)
                options = tuple(
                    MenuOption(
                        ReviewCommitTarget(sha=commit.sha, title=commit.subject),
                        commit.subject,
                        search_value=f"{commit.subject} {commit.sha}",
                    )
                    for commit in commits
                )
            result = replace(picker, options=options)
        except Exception as error:
            result = MenuRequest(
                title="Unable to load review targets",
                view_id=REVIEW_FAILURE_VIEW_ID,
                body=(failure_message(error, "Review targets are unavailable."),),
                empty_accept_action=MenuEmptyAcceptAction.CANCEL,
                footer_hint=CLOSE_MENU_FOOTER_HINT,
                footer_tone=MenuFooterTone.SECONDARY,
            )
        refresh(result)


def _is_review_target(value: ReviewMenuResult) -> bool:
    """返回菜单结果是否为正式 Review 目标。"""
    return isinstance(value, (
        ReviewUncommittedTarget,
        ReviewBaseBranchTarget,
        ReviewCommitTarget,
        ReviewCustomTarget,
    ))


if __name__ == '__main__':
    pass
