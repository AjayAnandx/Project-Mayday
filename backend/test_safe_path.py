import os
import pytest
from backend.core.safe_path import safe_join


def test_nested_ok(tmp_path):
    p = safe_join(tmp_path, "proj", "tasks", "t1.md")
    assert str(p) == os.path.realpath(tmp_path / "proj" / "tasks" / "t1.md")
    assert str(safe_join(tmp_path)) == os.path.realpath(tmp_path)


@pytest.mark.parametrize("bad", ["..\\..", "../x", "a/../../x", os.path.abspath(os.sep)])
def test_escape_rejected(tmp_path, bad):
    with pytest.raises(ValueError):
        safe_join(tmp_path / "base", bad)


def test_sibling_prefix_rejected(tmp_path):
    with pytest.raises(ValueError):
        safe_join(tmp_path / "proj", "..", "proj2", "f.txt")
