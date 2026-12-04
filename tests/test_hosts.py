"""No tracked file names a host under ``cashctrl.com`` outside ``ALLOWED``.

CashCtrl serves each organisation from its own subdomain, which this repository keeps out
of every file like a key (``CLAUDE.md``, Never). The test reads every file git tracks and
fails on a host under ``cashctrl.com`` that ``ALLOWED`` does not hold, printing each match
with its file and line. It finds a host written plainly, JSON-escaped (any character as
``\\u00XX``, behind a doubled backslash too), percent-encoded (a dot as ``%2E``) and in any
letter case: each line is decoded (``_decoded``) before the pattern (``_HOST``) reads it.
It matches a pattern, reads no variable of an organisation and compares against no
organisation's value (sdk-core conventions §7, ADR-0030, decision 6). The maintainer's
decision of 2026-12-04 made it a test of the suite
(https://github.com/xippios/sdk-cashctrl/issues/115).

The neutral name ``cashctrl.com`` and a placeholder such as ``<subdomain>.cashctrl.com``
name no host under it, so they pass.
"""

import re
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

ALLOWED = {
    "demo.cashctrl.com": "the placeholder organisation's host, which fixtures replay",
    "app.cashctrl.com": "upstream's application and documentation",
    "myorg.cashctrl.com": "the example organisation of upstream's documentation, docs/upstream/",
    "acme.cashctrl.com": "the invented organisation of the README, the messages and the tests",
    "muster-ag.cashctrl.com": "invented by tests/test_registry.py",
    "fakesub.cashctrl.com": "invented by tests/test_seed_demo.py",
    "realsub.cashctrl.com": "invented by tests/test_record_fixture.py",
    "xn--bcher-kva.cashctrl.com": "invented by tests/test_record_fixture.py, an IDNA host",
    "xa-books.cashctrl.com": "invented by tests/test_tasks.py",
}
"""Each host under ``cashctrl.com`` that a tracked file may name, with the reason it may."""

_JSON_ESCAPE = re.compile(r"\\+u([0-9a-fA-F]{4})")
_PERCENT = re.compile(r"%([0-9a-fA-F]{2})")
_LABEL = r"[^\W_](?:(?:[^\W_]|-)*[^\W_])?"
_HOST = re.compile(rf"(?<![^\W_])(?:{_LABEL}\.)+cashctrl\.com(?![^\W_])")
"""A host of one label or more under ``cashctrl.com``, never inside a longer label.

A host may follow a dot or a hyphen, as in a cookie's ``Domain=.<host>`` or a certificate's
``*.<host>``, and precede a hyphen.
"""


def _decoded(line: str) -> str:
    """``line`` in lower case, its JSON escapes and percent-encodings decoded to the end.

    A percent-encoding behind a JSON escape, or the other way round, decodes in a later
    pass; every pass that changes the line shortens it, so the loop ends.
    """
    previous = None
    while line != previous:
        previous = line
        line = _JSON_ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), line)
        line = _PERCENT.sub(lambda match: chr(int(match.group(1), 16)), line)
    return line.lower()


def unknown_hosts(root: Path, names: Iterable[str]) -> list[str]:
    """Each host under ``cashctrl.com`` outside ``ALLOWED`` in the files ``names`` under ``root``.

    One ``<file>:<line>: <host>`` per match, the host decoded and in lower case.
    """
    found = []
    for name in names:
        path = root / name
        if not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            decoded = _decoded(line)
            if "cashctrl.com" not in decoded:
                continue
            for match in _HOST.finditer(decoded):
                if match.group() not in ALLOWED:
                    found.append(f"{name}:{number}: {match.group()}")
    return found


def _tracked_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return [name for name in listed.decode("utf-8").split("\0") if name]


def _json_escaped(host: str) -> str:
    return "".join(f"\\u{ord(char):04x}" for char in host)


FORMS: dict[str, Callable[[str], str]] = {
    "plain": lambda host: host,
    "json-escaped": _json_escaped,
    "json-escaped in a string": lambda host: _json_escaped(host).replace("\\", "\\\\"),
    "percent-encoded dots": lambda host: host.replace(".", "%2E"),
    "upper case": str.upper,
    "mixed case, percent-encoded": lambda host: host.title().replace(".", "%2e"),
    "after a dot, as a cookie's domain": lambda host: f".{host}",
    "after a wildcard, as a certificate's name": lambda host: f"*.{host}",
    "before a hyphen": lambda host: f"{host}-x",
}
"""The forms a host is written in, each built here so that this file names no host in it."""

INVENTED = "xq-leak-4417"
"""A subdomain no organisation holds, which the tests below build a host from."""


@pytest.mark.parametrize("form", FORMS)
def test_an_invented_host_fails_in_each_form_with_its_file_and_line(
    tmp_path: Path, form: str
) -> None:
    host = FORMS[form](f"{INVENTED}.cashctrl.com")
    (tmp_path / "notes.md").write_text(f"First line.\nSee https://{host}/api/v1 here.\n")
    assert unknown_hosts(tmp_path, ["notes.md"]) == [f"notes.md:2: {INVENTED}.cashctrl.com"]


def test_a_host_under_another_host_under_cashctrl_com_fails_whole(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(f'{{"url": "https:\\/\\/{INVENTED}.demo.cashctrl.com"}}\n')
    assert unknown_hosts(tmp_path, ["a.json"]) == [f"a.json:1: {INVENTED}.demo.cashctrl.com"]


@pytest.mark.parametrize("form", FORMS)
def test_every_allowed_host_passes_in_each_form(tmp_path: Path, form: str) -> None:
    lines = [f"https://{FORMS[form](host)}/api/v1" for host in ALLOWED]
    (tmp_path / "allowed.txt").write_text("\n".join(lines) + "\n")
    assert unknown_hosts(tmp_path, ["allowed.txt"]) == []


def test_the_neutral_name_and_a_placeholder_pass(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "CashCtrl (https://cashctrl.com) serves https://<subdomain>.cashctrl.com/api/v1,\n"
        "and {SUBDOMAIN}.cashctrl.com in a template; notcashctrl.com is another domain.\n"
    )
    assert unknown_hosts(tmp_path, ["README.md"]) == []


def test_no_tracked_file_names_a_host_outside_the_allowed_set() -> None:
    tracked = _tracked_files()
    assert "pyproject.toml" in tracked, "git listed no tracked file"
    found = unknown_hosts(ROOT, tracked)
    assert not found, (
        "a tracked file names a host under cashctrl.com outside ALLOWED in tests/test_hosts.py; "
        "replace it with demo.cashctrl.com, or add an invented host there with its reason:\n"
        + "\n".join(found)
    )
