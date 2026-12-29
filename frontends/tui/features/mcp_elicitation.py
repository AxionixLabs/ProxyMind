# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
)

from agent.domain.mcp_elicitation import (
    ElicitationField,
    ElicitationRequest,
    ElicitationResponse,
    FormValue,
)
from frontends.tui.contracts.menu import (
    STANDARD_MENU_FOOTER_HINT,
    MenuEmptyAcceptAction,
    MenuFooterCommand,
    MenuFooterHint,
    MenuOption,
    MenuPage,
    MenuRequest,
    MenuShortcutAction,
    MenuTextInputMode,
)

SelectMenu: typing.TypeAlias = typing.Callable[[MenuRequest], typing.Awaitable[str | None]]
_FORM_FOOTER = MenuFooterHint(commands=(
    MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to select"),
    MenuFooterCommand((MenuShortcutAction.CANCEL,), "to cancel"),
))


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
            options = (MenuOption("true", "Yes"), MenuOption("false", "No"))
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


async def _confirm_partial(count: int, select: SelectMenu) -> bool:
    """未回答的问题须由用户确认跳过，返回时定位到首个空题。"""
    summary = f"{count} unanswered question{'s' if count != 1 else ''}"
    return await select(MenuRequest(
        title="Submit with unanswered questions?", body=(summary,),
        compact_title="Submit anyway?", page=MenuPage("enter confirm | esc back"),
        options=(
            MenuOption("submit", "Proceed", f"Submit with {summary}"),
            MenuOption("back", "Go back", "Return to the first unanswered question"),
        ),
        footer_hint="Press enter to confirm or esc to go back",
    )) == "submit"


@dataclass(frozen=True, slots=True)
class _QuestionAnswer:
    """保留已确认答案的来源，自填文字可以与预设选项同名。"""

    value: str
    choice_index: int | None = None
    note: str = ""


@dataclass(slots=True)
class _Questions:
    """持有当前提问的高亮位置与已提交答案，切换问题不会自动勾选。"""

    fields: tuple[ElicitationField, ...]
    page: int = 0
    edit_index: int | None = None
    positions: dict[str, int] = field(default_factory=dict)
    answers: dict[str, _QuestionAnswer] = field(default_factory=dict)

    def move(self, step: int, selected: int) -> MenuRequest:
        """保留每题的光标，在同一个菜单中直接切换页面。"""
        self.positions[self.fields[self.page].name] = selected
        self.page = (self.page + step) % len(self.fields)
        return self.menu()

    def advance(self, answer: str) -> MenuRequest:
        """确认当前答案并直接接管下一题的按键，末题仍需单独处理漏答确认。"""
        self._record(answer)
        self.page += 1
        return self.menu()

    def menu(self, edit_index: int | None = None) -> MenuRequest:
        """把问题和选项描述按终端宽度折行，编辑备注时标出所选项。"""
        question = self.fields[self.page]
        key = question.name
        self.edit_index = edit_index
        count = len(self.fields)
        advance = self.advance if self.page + 1 < count else None
        compact_title = f"Question {self.page + 1}/{count}"
        title = f"{compact_title} ({count - len(self.answers)} unanswered)"
        submit = "enter to submit all" if count > 1 and self.page == count - 1 else "enter to submit answer"
        if edit_index is not None or not question.choices:
            body = (question.title,)
            previous = self.answers.get(key)
            initial = previous.value if previous is not None and previous.choice_index is None else ""
            placeholder = "Type your answer (optional)"
            if edit_index is not None:
                self.positions[key] = edit_index
                if edit_index < len(question.choices):
                    label = question.choices[edit_index][1]
                    body += (f"› {label}",)
                    placeholder = "Add notes"
                    initial = previous.note if previous is not None and previous.choice_index == edit_index else ""
            return MenuRequest(
                title=title, compact_title=compact_title, body=body,
                body_wrap=True, text_input_mode=MenuTextInputMode.MULTILINE, text_input_max_length=question.max_length,
                text_input_max_rows=4, text_input_allow_empty=True, text_input_preserve_whitespace=True,
                empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY, initial_query=initial,
                search_placeholder=placeholder,
                search_prompt_prefix="› ",
                page=MenuPage(
                    "enter save | esc back" if edit_index is not None else "enter save | esc cancel",
                    edit=(lambda _: self.menu()) if edit_index is not None else None,
                    advance=advance,
                ),
                footer_hint=f"tab or esc to go back | {submit}" if edit_index is not None else f"{submit} | esc to cancel",
            )
        descriptions = dict(question.choice_descriptions)
        options = tuple(
            MenuOption(f"choice:{i}", label, descriptions.get(value, ""))
            for i, (value, label) in enumerate(question.choices)
        )
        if question.allow_other:
            options += (MenuOption("other", "None of the above", "Enter your own answer", edit_on_select=True),)
        navigate = " | ←/→ to navigate questions" if count > 1 else ""
        return MenuRequest(
            title=title, compact_title=compact_title, body=(question.title,), body_wrap=True, options=options,
            selected=self.positions.get(key, 0),
            page=MenuPage(
                "tab note | enter | ←/→ | esc" if count > 1 else "tab note | enter | esc",
                edit=self.menu, move=self.move if count > 1 else None, advance=advance,
            ),
            footer_hint=f"tab to add notes | {submit}{navigate} | esc to cancel",
        )

    def _record(self, result: str) -> None:
        """按提交时的页面区分选项、备注与自填文本，重新确认同一项时保留备注。"""
        question = self.fields[self.page]
        key = question.name
        index = self.edit_index
        if not question.choices or index == len(question.choices):
            if result.strip():
                self.answers[key] = _QuestionAnswer(result)
            else:
                self.answers.pop(key, None)
            return
        if index is None:
            index = int(result.removeprefix("choice:"))
            self.positions[key] = index
            previous = self.answers.get(key)
            if previous is not None and previous.choice_index == index:
                return
            note = ""
        else:
            note = result.strip()
        self.answers[key] = _QuestionAnswer(question.choices[index][0], index, note)

    async def ask(self, select: SelectMenu) -> ElicitationResponse:
        """记录本题答案后进入下一题，末题提交时再次确认未答项。"""
        while self.fields:
            answer = await select(self.menu())
            if answer is None:
                return ElicitationResponse("cancel")
            self._record(answer)
            missing = [i for i, item in enumerate(self.fields) if item.name not in self.answers]
            if missing and not await _confirm_partial(len(missing), select):
                self.page = missing[0]
                continue
            return ElicitationResponse(
                "accept",
                tuple((key, saved.value) for key, saved in self.answers.items()),
                tuple((key, saved.note) for key, saved in self.answers.items() if saved.note),
            )
        return ElicitationResponse("cancel")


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
