import io

import pytest

from gemdelegate.errors import GemdelegateError
from gemdelegate.prompt import prepare_prompt


def test_prepare_prompt_prefixes_cwd_by_default(tmp_path):
    res = prepare_prompt("explain auth", cwd=tmp_path)
    assert res.repo_path == str(tmp_path.resolve())
    assert res.raw_prompt == "explain auth"
    assert res.final_prompt == f"@Gemdelegate  Repo path is: {tmp_path.resolve()}\nexplain auth"


def test_prepare_prompt_explicit_repo_path_and_no_prefix(tmp_path):
    target = tmp_path / "repo"
    target.mkdir()
    res = prepare_prompt("hello", repo_path=target, no_prefix=True)
    assert res.repo_path is None
    assert res.final_prompt == "hello"


def test_prepare_prompt_explicit_repo_path_with_prefix(tmp_path):
    target = tmp_path / "repo"
    target.mkdir()
    res = prepare_prompt("hello", repo_path=target, cwd=tmp_path)
    assert res.repo_path == str(target.resolve())
    assert res.final_prompt == f"@Gemdelegate  Repo path is: {target.resolve()}\nhello"


def test_prepare_prompt_from_file_and_stdin(tmp_path):
    pfile = tmp_path / "p.txt"
    pfile.write_text("  from file  \n", encoding="utf-8")
    res_file = prepare_prompt(None, prompt_file=pfile, cwd=tmp_path)
    assert res_file.raw_prompt == "from file"

    fake_stdin = io.StringIO("from stdin\n")
    res_stdin = prepare_prompt("-", cwd=tmp_path, stdin=fake_stdin)
    assert res_stdin.raw_prompt == "from stdin"


def test_prepare_prompt_from_piped_stdin_when_arg_omitted(tmp_path):
    fake_stdin = io.StringIO("  piped prompt  \n")
    res = prepare_prompt(None, cwd=tmp_path, stdin=fake_stdin)
    assert res.raw_prompt == "piped prompt"
    assert res.final_prompt == f"@Gemdelegate  Repo path is: {tmp_path.resolve()}\npiped prompt"


def test_prepare_prompt_rejects_empty_or_whitespace_without_blocking(tmp_path):
    empty_stdin = io.StringIO("   \n\t  ")
    with pytest.raises(GemdelegateError) as exc_info:
        prepare_prompt(None, cwd=tmp_path, no_input=True, stdin=empty_stdin)
    assert exc_info.value.code == "INVALID_INPUT"
    assert exc_info.value.exit_code == 2


def test_prepare_prompt_rejects_tty_without_prompt(tmp_path):
    class FakeTty(io.StringIO):
        def isatty(self) -> bool:
            return True

    with pytest.raises(GemdelegateError) as exc_info:
        prepare_prompt(None, cwd=tmp_path, no_input=True, stdin=FakeTty())
    assert exc_info.value.code == "INVALID_INPUT"
    assert exc_info.value.exit_code == 2

    with pytest.raises(GemdelegateError) as exc_info2:
        prepare_prompt(None, cwd=tmp_path, no_input=False, stdin=FakeTty())
    assert exc_info2.value.code == "INVALID_INPUT"
    assert exc_info2.value.exit_code == 2


def test_prepare_prompt_rejects_both_arg_and_file(tmp_path):
    pfile = tmp_path / "p.txt"
    pfile.write_text("hi", encoding="utf-8")
    with pytest.raises(GemdelegateError) as exc_info:
        prepare_prompt("inline", prompt_file=pfile, cwd=tmp_path)
    assert exc_info.value.code == "INVALID_INPUT"

    with pytest.raises(GemdelegateError) as exc_info2:
        prepare_prompt("-", prompt_file=pfile, cwd=tmp_path)
    assert exc_info2.value.code == "INVALID_INPUT"


def test_prepare_prompt_rejects_non_utf8_prompt_file(tmp_path):
    pfile = tmp_path / "bad.bin"
    pfile.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(GemdelegateError) as exc_info:
        prepare_prompt(None, prompt_file=pfile, cwd=tmp_path)
    assert exc_info.value.code == "INVALID_INPUT"


def test_prepare_prompt_rejects_missing_prompt_file(tmp_path):
    missing = tmp_path / "does_not_exist.txt"
    with pytest.raises(GemdelegateError) as exc_info:
        prepare_prompt(None, prompt_file=missing, cwd=tmp_path)
    assert exc_info.value.code == "INVALID_INPUT"
    assert exc_info.value.exit_code == 2
