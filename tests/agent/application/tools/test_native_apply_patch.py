# -*- coding: utf-8 -*-

import pytest

from main import create_workspace_coding
from agent.domain.patches.parsing import PatchParser


def test_strict_patch_create_remains_supported(tmp_path) -> None:
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "*** Begin Patch\n"
        "*** Add File: strict.txt\n"
        "+strict\n"
        "*** End Patch\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert not (tmp_path / "strict.txt").exists()
    assert result["data"]["delta"]["changes"][0]["new_content"] == "strict\n"
    assert result["data"]["files"][0]["path"] == "strict.txt"


def test_preview_patch_returns_exact_delta_without_writing(tmp_path) -> None:
    target = tmp_path / "sample.txt"
    target.write_bytes(b"old\n")
    coding = create_workspace_coding(root=tmp_path, application_layout=None)

    result = coding.preview_patch(
        patch=(
            "*** Begin Patch\n"
            "*** Update File: sample.txt\n"
            "@@\n"
            "-old\n"
            "+new\n"
            "*** End Patch"
        )
    )

    assert result["ok"]
    assert result["data"]["files"][0]["path"] == "sample.txt"
    assert result["data"]["delta"]["changes"] == [{
        "path": "sample.txt",
        "action": "modify",
        "old_content": "old\n",
        "new_content": "new\n",
        "source_path": None,
        "overwritten_content": None,
        "hunks": [{
            "lines": [
                {
                    "kind": "remove",
                    "text": "old",
                    "old_line": 1,
                    "new_line": None,
                },
                {
                    "kind": "add",
                    "text": "new",
                    "old_line": None,
                    "new_line": 1,
                },
            ],
        }],
    }]
    assert target.read_bytes() == b"old\n"


def test_strict_patch_modify_and_delete_remain_supported(tmp_path) -> None:
    (tmp_path / "keep.txt").write_text("old\n", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("gone\n", encoding="utf-8")
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "*** Begin Patch\n"
        "*** Update File: keep.txt\n"
        "@@\n"
        "-old\n"
        "+new\n"
        "*** Delete File: gone.txt\n"
        "*** End Patch\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "old\n"
    assert result["data"]["delta"]["changes"][0]["new_content"] == "new\n"
    assert (tmp_path / "gone.txt").exists()
    assert result["data"]["delta"]["changes"][1]["action"] == "delete"


def test_strict_patch_rename_preserves_missing_final_newline(tmp_path) -> None:
    (tmp_path / "source.txt").write_bytes(b"old")
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "*** Begin Patch\n"
        "*** Update File: source.txt\n"
        "*** Move to: renamed.txt\n"
        "@@\n"
        "-old\n"
        "\\ No newline at end of file\n"
        "+new\n"
        "\\ No newline at end of file\n"
        "*** End Patch\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert (tmp_path / "source.txt").read_bytes() == b"old"
    assert not (tmp_path / "renamed.txt").exists()
    assert result["data"]["delta"]["changes"][0]["new_content"] == "new"


def test_git_diff_creates_file_and_preserves_missing_final_newline(tmp_path) -> None:
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "diff --git a/nested/hello.txt b/nested/hello.txt\n"
        "new file mode 100644\n"
        "index 0000000..1234567\n"
        "--- /dev/null\n"
        "+++ b/nested/hello.txt\n"
        "@@ -0,0 +1,2 @@\n"
        "+hello\n"
        "+world\n"
        "\\ No newline at end of file\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert not (tmp_path / "nested").exists()
    assert result["data"]["delta"]["changes"][0]["new_content"] == "hello\nworld"
    assert result["data"]["added_lines"] == 2


def test_plain_unified_diff_modifies_and_deletes_multiple_files(tmp_path) -> None:
    (tmp_path / "sample.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("remove\n", encoding="utf-8")
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "--- sample.txt\n"
        "+++ sample.txt\n"
        "@@ -1,3 +1,3 @@\n"
        " alpha\n"
        "-beta\n"
        "+BETA\n"
        " gamma\n"
        "--- gone.txt\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-remove\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert (tmp_path / "sample.txt").read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"
    assert result["data"]["delta"]["changes"][0]["new_content"] == "alpha\nBETA\ngamma\n"
    assert (tmp_path / "gone.txt").exists()
    assert result["data"]["delta"]["changes"][1]["action"] == "delete"
    assert result["data"]["file_count"] == 2
    assert result["data"]["files"][0]["path"] == "sample.txt"
    assert result["data"]["files"][1]["path"] == "gone.txt"


def test_git_diff_uses_declared_hunk_position(tmp_path) -> None:
    target = tmp_path / "repeated.txt"
    target.write_text("one\ntarget\none\ntarget\n", encoding="utf-8")
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "diff --git a/repeated.txt b/repeated.txt\n"
        "index 1234567..7654321 100644\n"
        "--- a/repeated.txt\n"
        "+++ b/repeated.txt\n"
        "@@ -3,2 +3,2 @@\n"
        " one\n"
        "-target\n"
        "+updated\n"
    )

    result = coding.preview_patch(patch=patch)

    assert result["ok"]
    assert target.read_text(encoding="utf-8") == "one\ntarget\none\ntarget\n"
    assert result["data"]["delta"]["changes"][0]["new_content"] == "one\ntarget\none\nupdated\n"


def test_unified_diff_rejects_bad_hunk_counts() -> None:
    parsed = PatchParser.parse_patch(
        "--- sample.txt\n"
        "+++ sample.txt\n"
        "@@ -1,2 +1 @@\n"
        "-alpha\n"
        "+beta\n"
    )

    assert not parsed["ok"]
    assert parsed["reason"] == "native_patch_hunk_count_mismatch"
    assert parsed["data"]["actual_old_count"] == 1


@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        (
            "diff --git a/file.bin b/file.bin\n"
            "Binary files a/file.bin and b/file.bin differ\n",
            "native_patch_unsupported_binary",
        ),
        (
            "diff --git a/file.txt b/file.txt\n"
            "old mode 100644\n"
            "new mode 100755\n",
            "native_patch_unsupported_metadata",
        ),
        (
            "diff --git \"a/file name.txt\" \"b/file name.txt\"\n",
            "native_patch_unsupported_quoted_path",
        ),
    ],
)
def test_git_diff_rejects_unsupported_forms(patch, reason) -> None:
    parsed = PatchParser.parse_patch(patch)

    assert not parsed["ok"]
    assert parsed["reason"] == reason


def test_unified_diff_keeps_workspace_path_guard(tmp_path) -> None:
    coding = create_workspace_coding(root=tmp_path, application_layout=None)
    patch = (
        "--- /dev/null\n"
        "+++ ../outside.txt\n"
        "@@ -0,0 +1 @@\n"
        "+outside\n"
    )

    result = coding.preview_patch(patch=patch)

    assert not result["ok"]
    assert result["data"]["reason"] == "path_outside_workspace"
    assert not (tmp_path.parent / "outside.txt").exists()
