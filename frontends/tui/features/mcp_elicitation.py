# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
)
from enum import Enum

from prompt_toolkit.utils import get_cwidth

from agent.domain.mcp_elicitation import (
    OTHER_OPTION_LABEL,
    ElicitationField,
    ElicitationRequest,
    ElicitationResponse,
    FormValue,
)
from agent.ports.presentation import TextSpan
from frontends.terminal.text import sanitize_terminal_text
from frontends.terminal.text_layout import layout_styled_line
from frontends.tui.contracts.menu import (
    STANDARD_MENU_FOOTER_HINT,
    MenuEmptyAcceptAction,
    MenuFooterCommand,
    MenuFooterHint,
    MenuFooterTone,
    MenuOption,
    MenuPage,
    MenuRequest,
    MenuShortcutAction,
    MenuTextInputMode,
)
from frontends.tui.contracts.text import FragmentBlock
from frontends.tui.core.styles import (
    BODY_STYLE,
    BRIGHT_STYLE,
    MUTED_STYLE,
    TERMINAL_CYAN_STYLE,
    fragment_block,
)

SelectMenu: typing.TypeAlias = typing.Callable[[MenuRequest], typing.Awaitable[str | None]]
_FORM_FOOTER = MenuFooterHint(commands=(
    MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to select"),
    MenuFooterCommand((MenuShortcutAction.CANCEL,), "to cancel"),
))
_SUBMIT_FOOTER = MenuFooterHint(commands=(
    MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to submit"),
    MenuFooterCommand((MenuShortcutAction.CANCEL,), "to cancel"),
), prefix="", separator=" | ")


def _value_text(value: FormValue | None) -> str:
    """把表单局部值投影为可编辑文本，不写入会话或命令历史。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return ", ".join(value)
    return str(value)


async def _edit_field(field: ElicitationField, current: FormValue | None, select: SelectMenu) -> FormValue | None:
    """编辑一个普通字段，Escape 保留原值，无效输入留在本字段重试。"""
    error = ""
    text = _value_text(current)
    selected = set(current) if isinstance(current, tuple) else set()
    selected_index = 0
    if field.kind == "boolean" and isinstance(current, bool):
        selected_index = 0 if current else 1
    elif isinstance(current, str) and field.choices:
        selected_index = next(
            (index for index, (value, _label) in enumerate(field.choices) if value == current),
            0,
        )
    constraints = [f"Type: {field.kind}"]
    if field.kind == "string":
        constraints.append(f"Length: {field.min_length}–{field.max_length}")
    elif field.kind == "array":
        constraints.append(f"Selections: {field.min_items}–{field.max_items}")
    if field.minimum is not None:
        constraints.append(f"Minimum: {field.minimum:g}")
    if field.maximum is not None:
        constraints.append(f"Maximum: {field.maximum:g}")
    if field.format is not None:
        constraints.append(f"Format: {field.format}")
    if field.description:
        constraints.append(field.description)
    while True:
        if field.kind == "array":
            options = tuple(MenuOption(f"choice:{index}", f"{'[x]' if value in selected else '[ ]'} {label}")
                for index, (value, label) in enumerate(field.choices)) + (MenuOption("done", "Done"),)
        elif field.kind == "boolean":
            options = (MenuOption("true", "True"), MenuOption("false", "False"))
        elif field.choices:
            options = tuple(
                MenuOption(f"choice:{index}", label)
                for index, (_value, label) in enumerate(field.choices)
            )
        else:
            options = ()
        if options and not field.required:
            options += (MenuOption("unset", "Leave unset"),)
        result = await select(MenuRequest(
            title=field.title,
            body=tuple(constraints),
            status=error,
            options=options,
            selected=selected_index,
            text_input_mode=(
                MenuTextInputMode.NONE if options else MenuTextInputMode.MULTILINE if field.kind == "string" else MenuTextInputMode.SINGLE_LINE
            ),
            initial_query=text,
            text_input_max_length=4096,
            text_input_max_rows=4 if field.kind == "string" else 1,
            text_input_allow_empty=True,
            text_input_preserve_whitespace=field.kind == "string",
            empty_accept_action=MenuEmptyAcceptAction.CANCEL if options else MenuEmptyAcceptAction.SUBMIT_QUERY,
            search_placeholder="Enter a value",
            search_prompt_prefix="› ",
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            body_wrap=True,
        ))
        if result is None:
            return current
        if options and result == "unset":
            return None
        if field.kind == "array" and result.startswith("choice:"):
            selected_index = int(result.partition(":")[2])
            value = field.choices[selected_index][0]
            if value in selected:
                selected.remove(value)
            else:
                selected.add(value)
            error = ""
            continue
        try:
            value: FormValue
            if field.kind == "array":
                value = tuple(item for item, _label in field.choices if item in selected)
            elif field.kind == "boolean":
                value = result == "true"
            elif field.choices:
                value = field.choices[int(result.partition(":")[2])][0]
            elif not result and not field.required and field.kind != "string":
                return None
            elif field.kind == "integer":
                text = result
                value = int(result)
            elif field.kind == "number":
                text = result
                value = float(result)
            else:
                text = result
                value = result
            field.validate(value)
            return value
        except (ValueError, OverflowError):
            if field.minimum is not None and field.maximum is not None:
                error = f"Enter {field.minimum:g}–{field.maximum:g}"
            elif field.kind == "array":
                error = f"Select {field.min_items}–{field.max_items}"
            else:
                error = "Invalid value"


class QuestionAction(str, Enum):
    """区分主动中断、非阻塞超时和编辑器返回的普通文本。"""

    INTERRUPT = "interrupt"
    TIMEOUT = "timeout"


class QuestionInterrupted(Exception):
    """通知当前会话用户主动中断了提问所在的轮次。"""


def question_history(request: ElicitationRequest, response: ElicitationResponse, width: int | None) -> FragmentBlock:
    """展示已提交的公开回答，正文按列宽缩进，完整记录保留未折行的原文。"""
    fields = request.fields or ()
    spans: list[TextSpan] = []

    def append(prefix: str, *parts: TextSpan) -> None:
        """窄屏优先让出缩进，长答案的续行留出足够的文字空间。"""
        if width and prefix.startswith(" "):
            room = width - sum(get_cwidth(part.text) for part in parts)
            if len(prefix) > width // 2 or len(prefix.lstrip()) <= room < len(prefix):
                prefix = prefix.lstrip()
        indent = " " * get_cwidth(prefix)
        if width and len(indent) > width // 2:
            indent = "  "
        if spans:
            spans.append(TextSpan("\n"))
        if width and get_cwidth(prefix) + 2 > width:
            spans.extend(layout_styled_line(
                [TextSpan(prefix.rstrip(), MUTED_STYLE)], terminal_width=width, measure_width=get_cwidth,
            ))
            spans.append(TextSpan("\n"))
            prefix = indent = ""
        spans.extend(layout_styled_line(
            parts, first_prefix=TextSpan(prefix, MUTED_STYLE), continuation_prefix=TextSpan(indent),
            terminal_width=width, measure_width=get_cwidth,
        ))

    def answer(label: str, text: str) -> None:
        """保留手动输入的换行，按第一行的标签对齐后续行。"""
        for index, line in enumerate(sanitize_terminal_text(text).split("\n")):
            append(" " * len(label) if index else label, TextSpan(line, TERMINAL_CYAN_STYLE))

    append("• ", TextSpan("Questions", BRIGHT_STYLE), TextSpan(f" {len(response.content)}/{len(fields)} answered", MUTED_STYLE))
    for question in fields:
        option, note = response.question_answer(question)
        prompt = TextSpan(sanitize_terminal_text(question.title), BODY_STYLE)
        if option is None and not note:
            append("  • ", prompt, TextSpan(" (unanswered)", MUTED_STYLE))
            continue
        append("  • ", prompt)
        if option is not None:
            answer("    answer: ", option)
        if note:
            answer("    note: " if question.choices else "    answer: ", note)
    return fragment_block(*spans)


async def _confirm_partial(count: int, select: SelectMenu) -> bool | None:
    """未回答的问题须由用户确认跳过，返回时定位到首个空题。"""
    summary = f"{count} unanswered question{'s' if count != 1 else ''}"
    result = await select(MenuRequest(
        title="Submit with unanswered questions?", body=(summary,),
        compact_title="Submit anyway?", page=MenuPage("enter confirm | esc back", confirmation=True, interacted=True),
        cancel_value=QuestionAction.INTERRUPT,
        options=(
            MenuOption("submit", "Proceed", f"Submit with {summary}"),
            MenuOption("back", "Go back", "Return to the first unanswered question"),
        ),
        footer_hint=MenuFooterHint(commands=(
            MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to confirm"),
            MenuFooterCommand((MenuShortcutAction.CANCEL,), "to go back"),
        )),
        footer_tone=MenuFooterTone.KEY_EMPHASIS,
    ))
    if result is QuestionAction.INTERRUPT:
        raise QuestionInterrupted
    return None if result is None else result == "submit"


@dataclass(slots=True)
class _QuestionDraft:
    """按题保存高亮和草稿，只有显式确认的内容才能进入回执。"""

    selected: int | None = 0
    text: str = ""
    notes_visible: bool = False
    committed: bool = False
    clipped: bool = False


@dataclass(slots=True)
class _Questions:
    """持有一次提问的各题状态，切题和提交共用当前菜单视图。"""

    fields: tuple[ElicitationField, ...]
    page: int = 0
    drafts: list[_QuestionDraft] = field(init=False)
    interacted: bool = False
    focus_notes: bool = False

    def __post_init__(self) -> None:
        """选项默认高亮第一行，自由题直接进入编辑。"""
        self.drafts = [_QuestionDraft(notes_visible=not item.choices) for item in self.fields]
        if self.fields:
            self._focus(0)

    def _focus(self, index: int) -> None:
        """在选项间翻题时仍可左右导航，只有正在编辑的题目接管文本键。"""
        self.page = index
        self.focus_notes = not self.fields[index].choices or (self.focus_notes and self.drafts[index].notes_visible)

    def move(self, step: int) -> MenuRequest:
        """只切换题目，原题的草稿和确认状态分别保留。"""
        self._focus((self.page + step) % len(self.fields))
        return self.menu()

    def advance(self, answer: str) -> MenuRequest:
        """在同一视图内提交并切题，让同批到达的按键落到新题。"""
        self._record(answer)
        return self.move(1)

    def revise(self, selected: int | None, commit: bool) -> MenuRequest:
        """改选撤销旧确认，清空选择同时丢弃备注。"""
        draft = self.drafts[self.page]
        if selected is None:
            self.drafts[self.page] = _QuestionDraft(selected=None)
            self.focus_notes = False
        else:
            draft.selected = selected
            draft.committed = commit
        return self.menu()

    def edit(self, selected: int) -> MenuRequest:
        """在当前高亮项进入编辑，保留切题前的草稿。"""
        draft = self.drafts[self.page]
        if draft.selected != selected:
            draft.committed = False
        draft.selected = selected
        draft.notes_visible = self.focus_notes = True
        return self.menu()

    def close_editor(self, preserve: bool) -> MenuRequest:
        """清除备注并退回选项，仅在空框退格时保留原确认。"""
        draft = self.drafts[self.page]
        self.drafts[self.page] = _QuestionDraft(selected=draft.selected, committed=preserve and draft.committed)
        self.focus_notes = False
        return self.menu()

    def save_draft(self, text: str, clipped: bool) -> MenuRequest | None:
        """同步编辑内容，只有撤销原确认时才需重绘题头。"""
        draft = self.drafts[self.page]
        changed = draft.text != text
        draft.text = text
        draft.clipped = clipped
        if changed and draft.committed:
            draft.committed = False
            return self.menu()
        return None

    def menu(self) -> MenuRequest:
        """只呈现当前题，编辑内容从该题草稿恢复。"""
        return self._menu(self.page, self.drafts[self.page])

    def measure_pages(self) -> typing.Iterator[MenuRequest]:
        """提供同组各题未展开时的布局，测量过程不切换当前题。"""
        for index, question in enumerate(self.fields):
            if question.choices:
                yield self._menu(index, _QuestionDraft())

    def _menu(self, index: int, draft: _QuestionDraft) -> MenuRequest:
        """把同一题的选项、备注、进度和快捷键投影到同一张卡片。"""
        question = self.fields[index]
        count = len(self.fields)
        last = index + 1 == count
        missing = sum(not item.committed for item in self.drafts)
        compact_title = f"Question {index + 1}/{count}"
        title = f"{compact_title} ({missing} unanswered)" if missing else compact_title
        descriptions = dict(question.choice_descriptions)
        options = tuple(
            MenuOption(f"choice:{i}", label, descriptions.get(value, ""))
            for i, (value, label) in enumerate(question.choices)
        )
        if options and question.allow_other:
            options += (MenuOption("other", OTHER_OPTION_LABEL, "Optionally, add details in notes (tab)", edit_on_select=True),)
        submit = "to submit all" if count > 1 and last else "to submit answer"
        hints = [MenuFooterCommand((MenuShortcutAction.ACCEPT,), submit)]
        compact = ["enter"]
        if options and draft.notes_visible:
            hints.insert(0, MenuFooterCommand((MenuShortcutAction.CANCEL,), "to clear notes", ("tab",)))
            compact.append("esc clear")
            if not self.focus_notes and count > 1:
                hints.append(MenuFooterCommand((), "to navigate questions", ("←/→",)))
                compact.append("←/→")
        else:
            if options and draft.selected is not None:
                hints.insert(0, MenuFooterCommand((), "to add notes", ("tab",)))
                compact.insert(0, "tab note")
            if count > 1:
                hints.append(
                    MenuFooterCommand((), "to navigate questions", ("←/→",)) if options
                    else MenuFooterCommand((), "change question", ("ctrl+p / ctrl+n",))
                )
                compact.append("←/→" if options else "^p/^n")
            hints.append(MenuFooterCommand((MenuShortcutAction.CANCEL,), "to interrupt"))
            compact.append("esc")
        return MenuRequest(
            title=title, compact_title=compact_title, body=(question.title,), body_wrap=True, options=options,
            selected=draft.selected or 0, cancel_value=QuestionAction.INTERRUPT,
            text_input_mode=MenuTextInputMode.MULTILINE if draft.notes_visible else MenuTextInputMode.NONE,
            text_input_max_length=question.max_length, text_input_max_rows=4, text_input_allow_empty=True,
            text_input_preserve_whitespace=True, empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
            initial_query=draft.text, search_placeholder="Add notes" if options else "Type your answer (optional)",
            search_prompt_prefix="› ",
            page=MenuPage(
                " | ".join(compact), edit=self.edit if options else None,
                close_editor=self.close_editor if options and draft.notes_visible else None,
                preview_notes=draft.notes_visible and not self.focus_notes,
                move=self.move if count > 1 else None, advance=None if last else self.advance,
                revise=self.revise if options else None, draft=self.save_draft,
                measure_pages=self.measure_pages if count > 1 and options else None,
                answered=draft.committed, selection_cleared=draft.selected is None, input_clipped=draft.clipped,
                interacted=self.interacted,
            ),
            footer_hint=MenuFooterHint(tuple(hints), prefix="", separator=" | "),
            footer_tone=MenuFooterTone.KEY_EMPHASIS,
        )

    def _record(self, result: str) -> None:
        """编辑态始终按原文接收，保留与选项标识同名的用户输入。"""
        question = self.fields[self.page]
        draft = self.drafts[self.page]
        if self.focus_notes:
            draft.text = result
        elif result == "other":
            draft.selected = len(question.choices)
        elif result:
            draft.selected = int(result.removeprefix("choice:"))
        draft.committed = draft.selected is not None if question.choices else bool(result.strip())

    def _response(self) -> ElicitationResponse:
        """按题目原序分离预设选项、附加备注和自填内容。"""
        content: list[tuple[str, str]] = []
        notes: list[tuple[str, str]] = []
        other: list[str] = []
        for question, draft in zip(self.fields, self.drafts, strict=True):
            if not draft.committed:
                continue
            index = draft.selected
            if question.choices and index is not None and index < len(question.choices):
                content.append((question.name, question.choices[index][0]))
                if draft.text.strip():
                    notes.append((question.name, draft.text.strip()))
            else:
                content.append((question.name, draft.text))
                if question.choices:
                    other.append(question.name)
        return ElicitationResponse("accept", tuple(content), tuple(notes), tuple(other))

    async def ask(self, select: SelectMenu) -> ElicitationResponse:
        """末题提交前确认漏答，主动中断和自动过期均不回传草稿。"""
        while self.fields:
            answer = await select(self.menu())
            if answer is QuestionAction.INTERRUPT:
                raise QuestionInterrupted
            if answer is QuestionAction.TIMEOUT:
                return ElicitationResponse("decline")
            if answer is None:
                return ElicitationResponse("cancel")
            self.interacted = True
            self._record(answer)
            missing = [i for i, draft in enumerate(self.drafts) if not draft.committed]
            if missing:
                proceed = await _confirm_partial(len(missing), select)
                if proceed is None:
                    return ElicitationResponse("cancel")
                if not proceed:
                    self._focus(missing[0])
                    continue
            return self._response()
        return ElicitationResponse("cancel")


async def _single_choice(
    request: ElicitationRequest, question: ElicitationField, select: SelectMenu,
) -> ElicitationResponse:
    """单项必答选择直接提交，布尔否值、拒绝提供信息和取消分别回传。"""
    sky = request.server == "cua_repl" and question.name in {"allow", "scope"}
    values: dict[str, FormValue]
    if question.kind == "boolean":
        values = {"true": True, "false": False}
        options = (
            MenuOption("true", "Allow" if sky else "True"),
            MenuOption("false", "Deny" if sky else "False"),
        )
    else:
        values = {f"choice:{index}": value for index, (value, _) in enumerate(question.choices)}
        summaries = dict(question.choice_descriptions) if sky else {}
        options = tuple(
            MenuOption(key, label, compact_label=summaries.get(value, ""))
            for key, (value, label) in zip(values, question.choices, strict=True)
        )
    if not sky or question.kind != "boolean":
        options += (MenuOption("decline", "Deny" if sky else "Decline"),)
    selected = next((index for index, value in enumerate(values.values()) if value == question.default), 0)
    title = "Sky · Approval required" if sky else f"MCP · {request.server} · {question.title}"
    compact_title = f"Sky · {question.title}" if sky and question.title else title
    source = f"Agent {request.invocation.agent_id}"
    lines: tuple[str, ...]
    if sky:
        heading = f"{source} · {question.description}" if question.description else source
        lines = (heading, *request.message.splitlines())
    else:
        lines = (source, request.message, question.description)
    body = tuple(line for line in lines if line)
    decision = await select(MenuRequest(
        title=title, compact_title=compact_title, body=body, body_wrap=True, compact_body=request.message,
        options=options, selected=selected, footer_hint=_SUBMIT_FOOTER, footer_tone=MenuFooterTone.KEY_EMPHASIS,
    ))
    if decision == "decline":
        return ElicitationResponse("decline")
    if decision not in values:
        return ElicitationResponse("cancel")
    response = ElicitationResponse("accept", ((question.name, values[decision]),))
    request.validate_response(response)
    return response


async def present_elicitation(request: ElicitationRequest, select: SelectMenu) -> ElicitationResponse:
    """展示来源、可修改的最终答案或目标域名，提交、拒绝与取消分别产生终态。"""
    if request.origin == "user_input":
        return await _Questions(request.fields or ()).ask(select)
    source = f"Requested by {request.server} · Agent {request.invocation.agent_id}"
    if request.url is not None:
        decision = await select(MenuRequest(
            title=f"MCP · {request.server} · Open a website",
            compact_title=f"URL · {request.server}",
            status=request.url_host or "",
            body=(source, request.message, request.url),
            body_wrap=True,
            options=(
                MenuOption("accept", "Open URL", "Open this address in your browser"), MenuOption("decline", "Decline"), MenuOption("cancel", "Cancel")
            ),
            footer_hint=_FORM_FOOTER,
        ))
        return ElicitationResponse("accept" if decision == "accept" else "decline" if decision == "decline" else "cancel")
    fields = request.fields or ()
    if len(fields) == 1 and fields[0].required and (
        fields[0].kind == "boolean" or (fields[0].kind == "string" and fields[0].choices)
    ):
        return await _single_choice(request, fields[0], select)
    values = {field.name: field.default for field in fields if field.default is not None}
    error = ""
    selected = 0
    while True:
        decision = await select(MenuRequest(
            title=f"MCP · {request.server} · Review information",
            compact_title=f"MCP · {request.server}",
            body=(source, request.message), compact_body="" if error else request.message,
            body_wrap=True,
            options=tuple(MenuOption(f"field:{index}", field.title + (" *" if field.required else ""),
                (_value_text(values[field.name])[:160] or '""') if field.name in values else "(unset)") for index, field in enumerate(fields))
                + (MenuOption("accept", "Submit", "Send these values to this MCP server"),
                    MenuOption("decline", "Decline"), MenuOption("cancel", "Cancel")),
            status=error, selected=selected,
            footer_hint=_FORM_FOOTER,
        ))
        if decision is None or decision == "cancel":
            return ElicitationResponse("cancel")
        if decision == "decline":
            return ElicitationResponse("decline")
        if decision == "accept":
            response = ElicitationResponse("accept", tuple(values.items()))
            try:
                request.validate_response(response)
            except ValueError:
                selected = next((index for index, field in enumerate(fields)
                                 if field.required and field.name not in values), 0)
                error = "Required"
                continue
            return response
        selected = int(decision.partition(":")[2])
        field = fields[selected]
        value = await _edit_field(field, values.get(field.name), select)
        if value is None:
            values.pop(field.name, None)
        else:
            values[field.name] = value
        error = ""


if __name__ == '__main__':
    pass
