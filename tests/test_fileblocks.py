from anticlaude.fileblocks import (
    FileBlock,
    apply_file_blocks,
    parse_file_blocks,
    sanitize_rel_path,
)


def test_parse_preferred_path_attribute():
    text = (
        "PLAN: do things\n\n"
        "```python path=app/main.py\nprint('hi')\n```\n"
        "trailer prose that must be ignored\n"
        "```text path=notes/readme.md\nhello\n```\n"
    )
    blocks = parse_file_blocks(text)
    assert [b.path for b in blocks] == ["app/main.py", "notes/readme.md"]
    assert blocks[0].lang == "python"
    assert blocks[0].content == "print('hi')"


def test_parse_bare_path_as_language_token():
    text = "```app/main.py\nprint('x')\n```"
    blocks = parse_file_blocks(text)
    assert len(blocks) == 1
    assert blocks[0].path == "app/main.py"


def test_parse_path_equals_without_lang():
    text = "```path=src/util.py\nx = 1\n```"
    blocks = parse_file_blocks(text)
    assert blocks[0].path == "src/util.py"


def test_parse_inner_comment_fallback():
    text = "```python\n# file: app/inner.py\nprint('x')\n```"
    blocks = parse_file_blocks(text)
    assert [b.path for b in blocks] == ["app/inner.py"]


def test_parse_ignores_plain_code_fences():
    text = "Here is an example:\n```python\nprint('not a file')\n```\ndone"
    assert parse_file_blocks(text) == []


def test_parse_unclosed_fence_still_parses():
    text = "```python path=a/b.py\nx = 1\n"
    blocks = parse_file_blocks(text)
    assert blocks[0].content == "x = 1"


def test_parse_duplicate_path_last_wins():
    text = (
        "```python path=a.py\none\n```\n"
        "```python path=a.py\ntwo\n```\n"
    )
    blocks = parse_file_blocks(text)
    assert len(blocks) == 1
    assert blocks[0].content == "two"


def test_sanitize_rejects_traversal_and_absolute():
    assert sanitize_rel_path("../escape.py") is None
    assert sanitize_rel_path("app/../../escape.py") is None
    assert sanitize_rel_path("/etc/passwd") is None
    assert sanitize_rel_path("C:\\Windows\\evil.py") is None
    assert sanitize_rel_path("https://x/y.py") is None
    assert sanitize_rel_path("") is None
    assert sanitize_rel_path("app/") is None


def test_sanitize_normalizes():
    assert sanitize_rel_path("./app/main.py") == "app/main.py"
    assert sanitize_rel_path("app\\main.py") == "app/main.py"
    assert sanitize_rel_path('"app/main.py"') == "app/main.py"
    assert sanitize_rel_path(".env") == ".env"


def test_apply_writes_and_skips(tmp_path):
    blocks = [
        FileBlock(path="ok/one.txt", content="1"),
        FileBlock(path="ok/two.txt", content="2"),
        FileBlock(path="../outside.txt", content="no"),
        FileBlock(path="/abs.txt", content="no"),
        FileBlock(path="pic.png", content="no"),
    ]
    written, skipped = apply_file_blocks(tmp_path, blocks)
    assert written == ["ok/one.txt", "ok/two.txt"]
    assert len(skipped) == 3
    assert (tmp_path / "ok/one.txt").read_text() == "1"
    assert not (tmp_path.parent / "outside.txt").exists()


def test_apply_rejects_symlink_escape(tmp_path):
    outside = tmp_path.parent / "outside-target.txt"
    outside.write_text("original", encoding="utf-8")
    link_dir = tmp_path / "link"
    link_dir.mkdir()
    (link_dir / "door").symlink_to(tmp_path.parent, target_is_directory=True)
    blocks = [FileBlock(path="link/door/escaped.txt", content="pwned")]
    written, skipped = apply_file_blocks(tmp_path, blocks)
    assert written == []
    assert len(skipped) == 1
    assert not (tmp_path.parent / "escaped.txt").exists()
