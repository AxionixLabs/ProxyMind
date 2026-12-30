# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====


def parse_shell_escape(value: str) -> str | None:
    """仅识别用户在终端显式输入的前缀，命令语法由内核解释。"""
    if not value.startswith("!"):
        return None
    return value[1:].strip()


if __name__ == '__main__':
    pass
