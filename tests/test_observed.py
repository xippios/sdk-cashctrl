"""``docs/upstream/OBSERVED.md`` as committed: what CashCtrl does that the snapshot never states.

sdk-core's conventions §3 keep these notes in one file written by hand, which the capture
script neither writes nor checks and ``FETCHED.md`` lists in a row of its own, and give
each note its evidence: the probe that showed it, its date, its operation and its sample, a
recording under ``tests/fixtures/``, or its request where the probe kept no answer. A note
here is a ``###`` section, and its last paragraph, ``Probe:``, names them. Core's family
check holds the row, the label and the date of each probe and the files the notes cite
(sdk-core ADR-0044); this module holds the rest of the evidence. The package's
own text, ``CLAUDE.md``, ``README.md``, ``docs/demo-org.md``, ``docs/write-tools.md``,
every module under ``src/xippios/cashctrl/`` and every test module but this one, keeps what
its reader needs and no probe: the probes stand in ``OBSERVED.md`` alone.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "docs" / "upstream"
OBSERVED = UPSTREAM / "OBSERVED.md"
DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")
CITED = re.compile(r"`((?:tests|docs|src|scripts)/[^`\s]+\.[a-z]+)`")
OPERATION = re.compile(r"`(GET|POST) ([a-z][a-z0-9_/]*(?:\.[a-z]+)?)(?:\?[^`\s]*)?`")
NOT_KEPT = "kept no answer"
ENDPOINT_BLOCK = re.compile(
    r"^#### Endpoint\n\n(?P<fence>`{3,})\n(?P<method>[A-Z]+) /api/v1/(?P<path>\S+)\n(?P=fence)$",
    re.MULTILINE,
)
PROBE = re.compile(
    r"\b(?:observed|observation|verified|verification|seen|probed|compared|answered|refused"
    r"|recorded since)\b(?:(?!\.\s).){0,60}?\b20\d\d-\d\d-\d\d\b"
    r"|(?<![`\"'])\b20\d\d-\d\d-\d\d\b(?![`\"'])(?:(?!\.\s).){0,25}?"
    r"\b(?:observed|seen|answered|answers|refused|refuses|rejected|rejects|returned|returns)\b"
    r"|\bobserved in [A-Z][a-z]+ 20\d\d\b"
    r"|\((?:observed|verified)\b",
    re.IGNORECASE,
)
"""A probe in prose: what upstream did, was seen, compared, answered or refused, with its date
before or after the verb, or a citation ``(observed``. A fixture's provenance, recorded on a
date, is none, nor a date in quotes or a code span, a value sent or compared."""
RULES = [
    ROOT / "CLAUDE.md",
    ROOT / "README.md",
    ROOT / "docs" / "demo-org.md",
    ROOT / "docs" / "write-tools.md",
]
"""The package's documents, which point to ``OBSERVED.md`` and keep no probe."""
SCRIPTS = [ROOT / "scripts" / "record_fixture.py"]
"""The scripts whose text states what upstream does, which keep no probe either."""
TESTS = sorted(path for path in (ROOT / "tests").glob("*.py") if path.name != Path(__file__).name)
"""The test modules but this one, which names the probes' words: their docstrings and comments
say what upstream answers and keep no probe either; a finding goes to ``OBSERVED.md``."""
WRAPPED = re.compile(r'\A"""``(GET|POST) /api/v1/([^`\s]+)``')
"""A wrapper module's first line: the operation it wraps."""


def text() -> str:
    return OBSERVED.read_text(encoding="utf-8")


def notes() -> dict[str, list[str]]:
    """Each note's heading and its paragraphs, each paragraph's lines joined by a space.

    A ``##`` heading groups notes and is none itself.
    """
    parts = re.split(r"^(##|###) (.+)$", text(), flags=re.MULTILINE)
    return {
        heading: [" ".join(block.split()) for block in body.split("\n\n") if block.strip()]
        for level, heading, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True)
        if level == "###"
    }


def documented() -> set[tuple[str, str]]:
    """Each method and path the snapshot's Endpoint blocks document."""
    found: set[tuple[str, str]] = set()
    for page in sorted(UPSTREAM.glob("*.md")):
        for block in ENDPOINT_BLOCK.finditer(page.read_text(encoding="utf-8")):
            found.add((block["method"], block["path"]))
    return found


def test_every_note_ends_with_its_probe() -> None:
    """An operation of the snapshot, and a recording or a request; the label and date are core's."""
    found = notes()
    assert len(found) >= 20
    for heading, paragraphs in found.items():
        probe = paragraphs[-1]
        assert OPERATION.search(probe), heading
        assert "`tests/fixtures/" in probe or NOT_KEPT in probe, heading


def test_every_probe_a_note_names_has_its_own_date() -> None:
    """A recording's day, from its ``recorded_at``, is a date of its ``Probe:`` paragraph,
    and a probe that kept no answer has a date in its own sentence."""
    for heading, paragraphs in notes().items():
        probe = paragraphs[-1]
        for path in CITED.findall(probe):
            if path.startswith("tests/fixtures/"):
                recorded = json.loads((ROOT / path).read_text("utf-8"))["recorded_at"]
                assert recorded[:10] in DATE.findall(probe), f"{heading}: {path}"
        for sentence in re.split(r"(?<=\.) (?=[A-Z])", probe):
            if NOT_KEPT in sentence:
                assert DATE.search(sentence), f"{heading}: {sentence}"
                assert OPERATION.search(sentence), f"{heading}: {sentence}"


def test_every_operation_is_one_the_snapshot_documents() -> None:
    named = {(method, path) for method, path in OPERATION.findall(text())}
    assert named
    assert sorted(named - documented()) == []


def test_the_documents_point_to_the_notes() -> None:
    for path in RULES:
        assert "docs/upstream/OBSERVED.md" in path.read_text(encoding="utf-8"), path.name


@pytest.mark.parametrize(
    ("text", "probe"),
    [
        ("Typed from observation on 2026-10-27, the entry a seeded order booked", True),
        ("``PAIN`` was refused on 2026-10-29 for a date in the past", True),
        ("every ``.json`` answer recorded since 2026-10-23 is JSON", True),
        ("the tree lacks ``full_name`` (compared on 2026-10-27)", True),
        ("Two organisations answered on 2026-10-23", True),
        ("HTTP 404 (observed 2026-11-17)", True),
        ("``PAIN`` for the order 26 on 2026-10-29: refused, the fields named", True),
        ("read after the order's delete on 2026-11-17: upstream answers that it is gone", True),
        (
            "Recorded on 2026-10-26: an entry an order booked sends ``attachmentCount`` ``null``",
            False,
        ),
        (
            "the seeded orders booked two (``journal_list/order_booked``, recorded on 2026-10-26)",
            False,
        ),
        ("date_added: The date of the entry, e.g. ``2026-10-24``.", False),
    ],
)
def test_a_probe_in_prose_is_told_from_a_date(text: str, probe: bool) -> None:
    """The wordings a dated note took, its date before or after the verb, and three a date may
    stand in: a fixture's provenance, twice, and an input."""
    assert bool(PROBE.search(text)) is probe


def test_the_package_keeps_no_probe() -> None:
    """A probe, kept or not, stands in ``OBSERVED.md`` alone; the rule it backs stays."""
    sources = sorted((ROOT / "src" / "xippios" / "cashctrl").rglob("*.py"))
    found = {
        str(path.relative_to(ROOT)): [match[0] for match in PROBE.finditer(" ".join(text.split()))]
        for path in [*RULES, *SCRIPTS, *TESTS, *sources]
        if (text := path.read_text(encoding="utf-8"))
    }
    assert {path: probes for path, probes in found.items() if probes} == {}


def test_every_wrapper_that_points_to_the_notes_has_its_note() -> None:
    """A wrapper whose docstring points to ``OBSERVED.md`` wraps an operation a probe names.

    So a pointer to a note that does not exist fails, and so does a wrapper that states
    its answer's shape without the pointer.
    """
    probed = {
        (method, path)
        for paragraphs in notes().values()
        for method, path in OPERATION.findall(paragraphs[-1])
    }
    missing, unpointed = [], []
    for module in sorted((ROOT / "src" / "xippios" / "cashctrl" / "api").glob("*.py")):
        source = module.read_text(encoding="utf-8")
        wrapped = WRAPPED.match(source)
        if wrapped is None:
            continue
        points = "docs/upstream/OBSERVED.md" in source
        if points and (wrapped[1], wrapped[2]) not in probed:
            missing.append(module.name)
        if not points and re.search(r"\bIts answer\b|\{\"total\": \d", source):
            unpointed.append(module.name)
    assert (missing, unpointed) == ([], [])


UNRECORDED = re.compile(r"\bassumed\b|\btaken to be\b", re.IGNORECASE)
"""How a wrapper's docstring calls an answer that nothing recorded."""


def test_no_wrapper_calls_its_recorded_unknown_id_answer_assumed() -> None:
    """A wrapper whose operation has a recording of an unknown id states that answer as seen.

    Its docstring calls no answer assumed or taken to be, and a recording it names exists
    (https://github.com/xippios/sdk-cashctrl/issues/193).
    """
    recorded = sorted(
        folder.name
        for folder in (ROOT / "tests" / "fixtures").iterdir()
        if any(folder.glob("unknown*.json"))
    )
    modules = ROOT / "src" / "xippios" / "cashctrl" / "api"
    assumed, absent = [], []
    for name in recorded:
        source = " ".join((modules / f"{name}.py").read_text(encoding="utf-8").split())
        if UNRECORDED.search(source):
            assumed.append(name)
        absent += [cited for cited in CITED.findall(source) if not (ROOT / cited).is_file()]
    assert "order_document_read" in recorded
    assert (assumed, absent) == ([], [])
