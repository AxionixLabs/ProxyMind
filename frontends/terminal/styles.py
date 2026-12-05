# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

from agent.ports.presentation import TextStyle
from .semantic_styles import (
    ShellTokenRole,
    TerminalSemanticRole,
    semantic_text_style,
    shell_syntax_style,
)

TITLE_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
PREVIEW_STYLE = semantic_text_style(TerminalSemanticRole.SECONDARY)
PREVIEW_PATH_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
PREVIEW_LINE_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
PREVIEW_TEXT_STYLE = semantic_text_style(TerminalSemanticRole.SECONDARY)
PREVIEW_HUNK_STYLE = semantic_text_style(TerminalSemanticRole.ACCENT, bold=True)
PREVIEW_MORE_STYLE = semantic_text_style(TerminalSemanticRole.SECONDARY)
PREVIEW_COUNT_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
ERROR_STYLE = semantic_text_style(TerminalSemanticRole.FAILURE)
ERROR_PREVIEW_HEAD_STYLE = semantic_text_style(
    TerminalSemanticRole.FAILURE,
    dim=True,
)
ERROR_PREVIEW_LINE_STYLE = semantic_text_style(TerminalSemanticRole.ACCENT)
ERROR_PREVIEW_MESSAGE_STYLE = semantic_text_style(TerminalSemanticRole.FAILURE)
ERROR_PREVIEW_TEXT_STYLE = semantic_text_style(
    TerminalSemanticRole.FAILURE,
    dim=True,
)
SUCCESS_DOT_STYLE = semantic_text_style(TerminalSemanticRole.SUCCESS, bold=True)
ERROR_DOT_STYLE = semantic_text_style(TerminalSemanticRole.FAILURE)
TOOL_CALLING_DOT_STYLE = semantic_text_style(
    TerminalSemanticRole.ATTENTION,
    bold=True,
)
WAITING_DOT_STYLE = semantic_text_style(TerminalSemanticRole.SECONDARY)
UNCONFIRMED_DOT_STYLE = semantic_text_style(TerminalSemanticRole.ATTENTION)
DELTA_ADD_STYLE = semantic_text_style(TerminalSemanticRole.SUCCESS, bold=True)
DELTA_REMOVE_STYLE = semantic_text_style(TerminalSemanticRole.FAILURE, bold=True)
ACTION_EDIT_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
ACTION_RUN_STYLE = semantic_text_style(TerminalSemanticRole.PRIMARY, bold=True)
ACTION_TOOL_STYLE = semantic_text_style(TerminalSemanticRole.ACCENT, bold=True)
ACTION_TOOL_CALL_STYLE = TextStyle(bold=True)
ACTION_TERMINAL_STYLE = TextStyle(bold=True, dim=False)
COMMAND_STYLE = shell_syntax_style(ShellTokenRole.TEXT)
COMMAND_HEAD_STYLE = shell_syntax_style(ShellTokenRole.HEAD)
COMMAND_FLAG_STYLE = shell_syntax_style(ShellTokenRole.FLAG)
COMMAND_VARIABLE_STYLE = shell_syntax_style(ShellTokenRole.VARIABLE)
COMMAND_PATH_STYLE = shell_syntax_style(ShellTokenRole.PATH)
COMMAND_STRING_STYLE = shell_syntax_style(ShellTokenRole.STRING)
COMMAND_NUMBER_STYLE = shell_syntax_style(ShellTokenRole.NUMBER)
COMMAND_OPERATOR_STYLE = shell_syntax_style(ShellTokenRole.OPERATOR)
COMMAND_COMMENT_STYLE = shell_syntax_style(ShellTokenRole.COMMENT)


if __name__ == '__main__':
    pass
