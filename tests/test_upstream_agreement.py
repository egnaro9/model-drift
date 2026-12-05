"""The store-agreement test may skip only when the archive is unreachable. An
archive that answers with garbage must fail it."""
import io
import urllib.error

import pytest

# Loaded by path, not as a package: the VAC replay runs this suite from a different
# directory, where `tests` is not importable as a package name.
import importlib.util
import pathlib

_spec = importlib.util.spec_from_file_location(
    "_md_test_board", pathlib.Path(__file__).with_name("test_board.py"))
TB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(TB)


class _R(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _serving(body):
    return lambda url, timeout=None: _R(body)


@pytest.mark.parametrize("body", [b"<html>502 Bad Gateway</html>", b"", b"{not json",
                                  b'{"error": "rate limited"}', b"[1, 2, 3]", b"null",
                                  b"\xff\xfe"])
def test_garbage_from_a_reachable_archive_fails(body):
    with pytest.raises(AssertionError):
        TB.fetch_upstream_runs("https://archive.test", opener=_serving(body))


@pytest.mark.parametrize("exc", [urllib.error.URLError("dns"), TimeoutError("t"),
                                 ConnectionResetError(104, "reset")])
def test_only_unreachability_is_a_skip(exc):
    def opener(url, timeout=None):
        raise exc
    with pytest.raises(TB.UpstreamUnreachable):
        TB.fetch_upstream_runs("https://archive.test", opener=opener)


def test_a_valid_archive_parses():
    rows = TB.fetch_upstream_runs("https://archive.test", opener=_serving(b'[{"name": "x"}]'))
    assert rows == [{"name": "x"}]
