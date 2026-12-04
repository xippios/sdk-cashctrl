"""The fixture recorder records the demo organisation only and never writes its host or key.

It also holds to its policies: GET only for a path the snapshot in docs/upstream/ documents
as a GET, and POST for the write tools' operations only, an order write only for orders
marked xippios-live, read first; .json paths, and of nine file paths the refusals alone; no
e-mail address, in the request body neither. The demo organisation is synthetic, so every
module and every amount may be recorded. The key as given and binary bodies are core's
``Scrub``; the host, the encoded forms, the JSON-decoded verify and the rest are the
recorder's own (``TenantScrub``, sdk-core ADR-0042, decision 3), whose tests below follow
core's at sdk-core ``cb8ecdf`` (``tests/testing/test_scrub.py``, ``test_fixtures.py``,
``test_record_replay.py``).
"""

import base64
import importlib.util
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
import respx
from xippios.core import AsyncClient, ClientConfig
from xippios.core.testing import (
    REDACTED,
    Fixture,
    Scrub,
    fixture_from_response,
    load_fixture,
    response_from_fixture,
)

from xippios.cashctrl._client import DEMO, TENANTS, client_for

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "record_fixture.py"
REAL = "realsub"
KEY = "Qz7k-key-for-the-test"  # pragma: allowlist secret
TOKEN_OF_KEY = base64.b64encode(f"{KEY}:".encode()).decode()


@pytest.fixture
def placeholder_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys are resolved as the recorder resolves them: core's pin is lifted.

    The pin is the plugin's placeholder key (sdk-core ADR-0035, decision 3).

    ``--wrong-key`` must send its own key, and the scrub must see the one in the
    environment. The shell's demo key is removed; ``recorder`` sets a made-up one.
    """
    monkeypatch.delenv(TENANTS.var(DEMO, "API_KEY"), raising=False)


def load_recorder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("record_fixture", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    module = load_recorder()
    monkeypatch.setattr(module, "FIXTURES", tmp_path / "tests" / "fixtures")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv(TENANTS.var(DEMO, "SUBDOMAIN"), REAL)
    monkeypatch.setenv(TENANTS.var(DEMO, "API_KEY"), KEY)
    return module


def test_fixture_directory_follows_the_endpoint() -> None:
    recorder = load_recorder()
    assert recorder.fixture_endpoint("account/read.json") == "account_read"
    assert recorder.fixture_endpoint("account/bank/list.json") == "account_bank_list"
    assert recorder.fixture_endpoint("order/document/read.pdf") == "order_document_read_pdf"
    assert recorder.fixture_endpoint("report/element/download.xlsx") == (
        "report_element_download_xlsx"
    ), "a file path's directory is its wrapper's, the extension its last word"


def test_the_demo_host_becomes_the_replay_host(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """NOT RECORDED: a refusal composed in the shape journal_delete/already_deleted recorded, it
    and its Location header naming the organisation's host, which no scrubbed recording keeps
    (conventions §10, kind 2).
    """
    monkeypatch.setenv(TENANTS.list_var, "xa")  # ignored: the recorder sees demo only
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/read.json")
    route.mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "message": f"see https://{REAL.upper()}.cashctrl.com/x"},
            headers={"Location": f"https://{REAL}.cashctrl.com/"},
        )
    )
    assert recorder.main(["account/read.json", "unknown_id", "id=999999999"]) == 0
    sent = route.calls.last.request
    assert sent.url.params["id"] == "999999999"
    assert sent.headers["Authorization"].startswith("Basic ")
    written = tmp_path / "tests" / "fixtures" / "account_read" / "unknown_id.json"
    text = written.read_text()
    assert REAL not in text.lower()
    assert "https://demo.cashctrl.com/api/v1/account/read.json?id=999999999" in text
    assert "https://demo.cashctrl.com/x" in json.loads(text)["response"]["body"]
    out = capsys.readouterr().out
    assert out == "200 https://demo.cashctrl.com/api/v1/account/read.json?id=999999999\n"


def test_wrong_key_never_sends_the_real_key(
    recorder: ModuleType, respx_mock: respx.MockRouter
) -> None:
    """``account_list/wrong_key``'s recorded 401, served at the organisation's host, a state
    upstream answers alike behind one gateway (conventions §10, kind 3)."""
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    wrong_key = load_fixture(FIXTURES / "account_list" / "wrong_key.json")
    route.mock(return_value=response_from_fixture(wrong_key))
    assert recorder.main(["account/list.json", "wrong_key", "--wrong-key"]) == 0
    token = base64.b64encode(f"{recorder.WRONG_KEY}:".encode()).decode()
    assert route.calls.last.request.headers["Authorization"] == f"Basic {token}"


def test_a_5xx_is_recorded_after_one_request(
    recorder: ModuleType, respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """A GET that the package's client would retry is sent once and recorded as it came.

    The recorder sends through the demo organisation's own client with core's ``send_once``,
    which never retries, so it builds no client of its own (sdk-core ADR-0066, decision 3).

    NOT RECORDED: the documented 503 of error-handling.md, composed as CashCtrl's status pages
    were recorded, a line that starts CashCtrl - under text/plain (conventions §10, kind 2).
    """
    assert client_for(DEMO).config.retry.max_attempts > 1, "the package's own client retries"
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            503,
            text="CashCtrl - 503 Service Unavailable",
            headers={"content-type": "text/plain;charset=utf-8"},
        )
    )
    assert recorder.main(["account/list.json", "unavailable"]) == 0
    assert route.call_count == 1
    written = tmp_path / "tests" / "fixtures" / "account_list" / "unavailable.json"
    assert json.loads(written.read_text())["response"]["status"] == 503


def test_a_3xx_is_refused_at_every_path_and_nothing_is_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A redirect is no final answer: core refuses it after the one request, at a .json path too.

    The refusal is core's on every path (sdk-core ADR-0066, decision 4), where the recorder's
    own reached its nine file paths alone.

    NOT RECORDED: a redirect of no shape upstream was seen to send, composed to show the
    refusal (conventions §10, kind 5).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(return_value=httpx.Response(302, headers={"Location": "/login"}))
    assert recorder.main(["account/list.json", "moved"]) == 1
    assert route.call_count == 1
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out.startswith("not written tests/fixtures/account_list/moved.json: GET ")
    assert "answered HTTP 302 Found, no final answer of its operation" in out
    assert REAL not in out.lower()


@pytest.mark.parametrize("leak", [REAL, REAL.upper()])
def test_the_bare_subdomain_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    leak: str,
) -> None:
    """The subdomain without ``.cashctrl.com`` is no host to core: the final check refuses it.

    NOT RECORDED: a list composed in the shape the account lists were recorded, its record
    naming the subdomain, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(200, json={"total": 1, "data": [{"name": f"{leak} ltd"}]})
    )
    assert recorder.main(["account/list.json", "leaky"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "account_list").exists()
    out = capsys.readouterr().out
    assert "not written" in out
    assert "CASHCTRL_DEMO_SUBDOMAIN" in out
    assert REAL not in out.lower()


@pytest.mark.parametrize("leak", [KEY, TOKEN_OF_KEY], ids=["key", "basic-auth-token"])
def test_the_key_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    leak: str,
) -> None:
    """Core's ``Scrub`` redacts the key and its token; the fixture goes to review.

    Nothing of the key is left to refuse, but upstream should never send it back.

    NOT RECORDED: a record of no shape upstream sends, it and an X-Echo header echoing the key,
    which the recorder leaves to core's Scrub, whose redaction the test shows (conventions §10,
    kind 5).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(200, json={"name": f"{leak} ltd"}, headers={"X-Echo": leak})
    )
    assert recorder.main(["account/list.json", "leaky"]) == 1, "review"
    text = (tmp_path / "tests" / "fixtures" / "account_list" / "leaky.json").read_text()
    assert KEY not in text
    assert TOKEN_OF_KEY not in text
    fixture = json.loads(text)
    assert json.loads(fixture["response"]["body"]) == {"name": "REDACTED ltd"}
    assert ["x-echo", "REDACTED"] in fixture["response"]["headers"]
    out = capsys.readouterr().out
    assert "review tests/fixtures/account_list/leaky.json before committing:" in out
    assert "the response carried the value of CASHCTRL_DEMO_API_KEY" in out
    assert leak not in out


def test_a_response_without_the_key_needs_no_key_review(
    recorder: ModuleType, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    """The review note is about the response: upstream's own ``REDACTED`` does not trigger it.

    NOT RECORDED: a list composed in the shape the account lists were recorded, its record named
    with a REDACTED of upstream's own (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(200, json={"total": 1, "data": [{"name": "REDACTED ltd"}]})
    )
    assert recorder.main(["account/list.json", "clean"]) == 0
    assert "CASHCTRL_DEMO_API_KEY" not in capsys.readouterr().out


NESTED_KEY = "".join(f"\\u0025{ord(char):02X}" for char in KEY)
"""The invented key percent-encoded, each ``%`` behind a JSON escape, as a JSON body writes it."""


def test_core_scrub_alone_takes_a_percent_encoding_behind_a_json_escape(
    recorder: ModuleType,
) -> None:
    """Core's ``Scrub`` replaces the form itself (sdk-core ADR-0066, decision 11), no step given.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    request = httpx.Request("GET", f"https://{HOST}/api/v1/account/list.json")
    response = httpx.Response(
        200,
        content=f'{{"total": 1, "data": [{{"name": "{NESTED_KEY}"}}]}}'.encode(),
        request=request,
    )
    fixture = fixture_from_response(response, scrub=recorder.scrub(KEY))
    assert fixture.response.body is not None
    assert json.loads(fixture.response.body) == {"total": 1, "data": [{"name": REDACTED}]}


def test_the_step_keeps_no_search_of_a_secret_of_its_own(recorder: ModuleType) -> None:
    """Core's verify searches every place decoded to the end, so the step takes no secrets."""
    assert "secrets" not in inspect.signature(recorder.TenantScrub).parameters


def test_a_key_percent_encoded_behind_a_json_escape_is_written_redacted_for_review(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The form behind two encodings is core's to replace: written ``REDACTED``, for review.

    NOT RECORDED: a list composed in the shape the account lists were recorded, carrying the
    invented key in that form, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200, content=f'{{"total": 1, "data": [{{"name": "{NESTED_KEY}"}}]}}'.encode()
        )
    )
    assert recorder.main(["account/list.json", "nested_key"]) == 1, "review"
    text = (tmp_path / "tests" / "fixtures" / "account_list" / "nested_key.json").read_text()
    assert KEY[1:] not in text
    assert json.loads(json.loads(text)["response"]["body"]) == {
        "total": 1,
        "data": [{"name": REDACTED}],
    }
    out = capsys.readouterr().out
    assert "the response carried the value of CASHCTRL_DEMO_API_KEY" in out
    assert KEY[1:] not in out


def test_a_key_behind_a_json_escape_is_written_redacted_for_review(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Behind a JSON escape the key is core's to scrub: it is written ``REDACTED``, for review.

    Core's ``Scrub`` takes a secret behind a JSON escape too (sdk-core ADR-0066, decision 11),
    so no form of the key reaches the file, and the recorder sends the answer to review.

    NOT RECORDED: a list composed in the shape the account lists were recorded, carrying the key
    behind a JSON escape, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    escaped = "\\u" + f"{ord(KEY[0]):04x}" + KEY[1:]
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200, content=f'{{"total": 1, "data": [{{"name": "{escaped}"}}]}}'.encode()
        )
    )
    assert recorder.main(["account/list.json", "escaped_key"]) == 1, "review"
    text = (tmp_path / "tests" / "fixtures" / "account_list" / "escaped_key.json").read_text()
    assert KEY[1:] not in text
    assert json.loads(json.loads(text)["response"]["body"]) == {
        "total": 1,
        "data": [{"name": REDACTED}],
    }
    out = capsys.readouterr().out
    assert "the response carried the value of CASHCTRL_DEMO_API_KEY" in out
    assert KEY[1:] not in out


def test_nothing_unscrubbed_touches_disk(
    recorder: ModuleType, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NOT RECORDED: a refusal composed in the shape account_read/missing_id recorded, it and its
    Location header naming the host, which no scrubbed recording keeps (conventions §10, kind
    2).
    """
    writes: list[str] = []
    write_text = Path.write_text

    def spy(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        writes.append(data)
        return write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy)
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/read.json")
    route.mock(
        return_value=httpx.Response(
            200,
            json={
                "success": False,
                "errorMessage": f"see https://{REAL}.cashctrl.com/",
                "data": None,
            },
            headers={"Location": f"https://{REAL}.cashctrl.com/"},
        )
    )
    assert recorder.main(["account/read.json", "one_write", "id=1"]) == 0
    assert len(writes) == 1, "one write, of the scrubbed fixture"
    assert REAL not in writes[0].lower()
    assert "https://demo.cashctrl.com/api/v1/account/read.json?id=1" in writes[0]


def test_a_binary_body_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """NOT RECORDED: a body of no shape upstream sends at a .json path, a PDF's bytes, which the
    recorder leaves to core's Scrub, whose refusal of a body that is not UTF-8 text the test
    shows (conventions §10, kind 5).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200, content=b"%PDF-1.7 \xff\xfe", headers={"content-type": "application/pdf"}
        )
    )
    assert recorder.main(["account/list.json", "export"]) == 1
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out == (
        "not written tests/fixtures/account_list/export.json: "
        "exports are out of scope for fixtures; a binary body cannot be scrubbed; the "
        "recording is refused unless Scrub(allow_binary=True) stores it base64, flagged\n"
    ), "core's neutral refusal, after the recorder's reason"
    assert REAL not in out


def test_key_like_names_need_a_review(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """NOT RECORDED: a list composed in the shape the account lists were recorded, with key-like
    names in its record and a header, which no recording holds (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200,
            json={"total": 1, "data": [{"accessToken": "abc"}]},
            headers={"X-Csrf-Token": "abc"},
        )
    )
    assert recorder.main(["account/list.json", "suspicious"]) == 1
    assert (tmp_path / "tests" / "fixtures" / "account_list" / "suspicious.json").exists()
    out = capsys.readouterr().out
    assert "header 'x-csrf-token'" in out
    assert "response body mentions 'token'" in out
    assert "abc" not in out


def test_arguments_are_checked() -> None:
    recorder = load_recorder()
    with pytest.raises(SystemExit):
        recorder.parse_args(["account/read.json", "Bad-Case"])
    with pytest.raises(SystemExit):
        recorder.parse_args(["https://x/account/read.json", "case"])
    with pytest.raises(SystemExit):
        recorder.parse_args(["account/read.json", "case", "id"])
    args = recorder.parse_args(["/api/v1/account/read.json", "case", "id=1", "q=a=b"])
    assert args.endpoint == "account/read.json"
    assert args.params == {"id": "1", "q": "a=b"}
    assert args.method == "GET"
    assert recorder.parse_args(["journal/create.json", "c", "--method", "POST"]).method == "POST"
    with pytest.raises(SystemExit):  # lifted with the amount refusal: the demo is synthetic
        recorder.parse_args(["account/list.json", "case", "--allow-amounts"])


# The recorder's policies.


def test_e_mail_addresses_become_the_placeholder(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """NOT RECORDED: a list composed in the shape the account lists were recorded, carrying e-mail
    addresses in its record and a header, which no scrubbed recording keeps (conventions §10,
    kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    body = {
        "total": 1,
        "data": [
            {
                "createdBy": "Jane.Doe+books@corp.example",
                "lastUpdatedBy": "SYSTEM",
                "notes": (
                    "<p>ask\nhans.muster@beispiel.example or <a href='mailto:x@y.example'>x</a></p>"
                ),
            }
        ],
    }
    route.mock(
        return_value=httpx.Response(200, json=body, headers={"X-Contact": "ops@corp.example"})
    )
    assert recorder.main(["account/list.json", "with_users", "query=jane@corp.example"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "account_list" / "with_users.json").read_text()
    for gone in ("Jane.Doe", "hans.muster", "beispiel", "corp.example", "x@y.example", "jane"):
        assert gone not in text
    fixture = json.loads(text)
    assert fixture["request"]["url"].endswith("?query=user%40example.com")
    assert ["x-contact", "user@example.com"] in fixture["response"]["headers"]
    (record,) = json.loads(fixture["response"]["body"])["data"]
    assert record["createdBy"] == "user@example.com"
    assert record["lastUpdatedBy"] == "SYSTEM"
    assert record["notes"] == (
        "<p>ask\nuser@example.com or <a href='mailto:user@example.com'>x</a></p>"
    ), "the body is still the JSON upstream sent, escapes intact"
    assert "jane" not in capsys.readouterr().out.lower()


def test_an_address_the_scrub_cannot_reach_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An escape right before the address: the raw text is left alone, the decoded body still shows
    the address, so the final check refuses the write. NOT RECORDED: a list composed in the
    shape the account lists were recorded, carrying an address behind an escape, which no
    scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200, content=b'{"total": 1, "data": [{"notes": "\\u00e9mile@corp.example"}]}'
        )
    )
    assert recorder.main(["account/list.json", "escaped"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "account_list").exists()
    out = capsys.readouterr().out
    assert "not written" in out
    assert "an e-mail address other than user@example.com" in out
    assert "corp.example" not in out


def test_the_check_names_an_address_but_never_shows_it(recorder: ModuleType) -> None:
    def fixture(url: str, headers: list[list[str]], body: str) -> str:
        return json.dumps({"request": {"url": url}, "response": {"headers": headers, "body": body}})

    clean = fixture(
        "https://demo.cashctrl.com/api/v1/x.json?q=user%40example.com",
        [["x-user", "user@example.com"]],
        '{"createdBy": "user@example.com", "lastUpdatedBy": "SYSTEM"}',
    )
    assert recorder.check(clean, REAL, KEY) == ([], [])
    for leaky in (
        fixture("https://demo.cashctrl.com/api/v1/x.json?q=a%40b.example", [], "{}"),
        fixture("https://demo.cashctrl.com/", [["x-user", "a@b.example"]], "{}"),
        fixture("https://demo.cashctrl.com/", [], '{"createdBy": "a@b.example"}'),
        fixture("https://demo.cashctrl.com/", [], "plain text from a@b.example"),
    ):
        leaks, _ = recorder.check(leaky, REAL, KEY)
        assert leaks == ["an e-mail address other than user@example.com"]


@pytest.mark.parametrize("method", ["PUT", "DELETE", "patch"])
def test_only_get_and_post_are_recorded(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    method: str,
) -> None:
    assert recorder.main(["account/create.json", "write", "--method", method]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out.startswith(
        f"not recorded: only GET, and POST for the write tools' operations, is recorded, "
        f"not {method.upper()}"
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "journal/list.json",
        "journal/read.json",
        "journal/update_attachments.json",
        "journal/update_recurrence.json",
        "order/continue.json",
        "order/continue_as.json",
        "order/payment/download",
        "fiscalperiod/switch.json",
        "person/categorize.json",
        "journal/create",
        "order/document/mail.json",
        "order/document/update.json",
        "account/create.json",
        "fiscalperiod/delete.json",
        "person/category/create.json",
        "order/category/delete.json",
        "order/document/read.pdf",
        "report/element/download.pdf",
        "report/element/download.xlsx",
        "report/collection/download.pdf",
        "report/collection/download.xlsx",
    ],
)
def test_a_post_is_recorded_for_the_fourteen_write_paths_only(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    assert recorder.main([endpoint, "write", "--method", "POST", "id=1"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out.startswith(
        "not recorded: a POST is recorded only for one of the fourteen write paths"
    )
    assert out.rstrip().endswith(f"not {endpoint}")


FOURTEEN = [
    "journal/create.json",
    "journal/update.json",
    "journal/delete.json",
    "person/create.json",
    "person/update.json",
    "person/delete.json",
    "order/create.json",
    "order/update.json",
    "order/delete.json",
    "order/update_status.json",
    "order/payment/create.json",
    "order/bookentry/create.json",
    "order/bookentry/update.json",
    "order/bookentry/delete.json",
]


@pytest.mark.parametrize("endpoint", FOURTEEN)
def test_the_fourteen_write_paths_may_be_posted(recorder: ModuleType, endpoint: str) -> None:
    assert frozenset(FOURTEEN) == recorder.WRITE_PATHS
    assert recorder.refusal("POST", endpoint) is None
    assert recorder.refusal("post", endpoint) is None


@pytest.mark.parametrize("endpoint", FOURTEEN)
def test_a_get_to_a_write_path_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    """A write is recorded as a POST or not at all.

    A GET to a write path is refused, as https://github.com/xippios/sdk-cashctrl/pull/21
    decided; any other path the snapshot documents as a POST is refused by the tests below.
    """
    assert recorder.main([endpoint, "get", "ids=26"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out == (
        f"not recorded: {endpoint} is a write: it is recorded with --method POST or not at all\n"
    )


# A GET only where the snapshot documents a GET (https://github.com/xippios/sdk-cashctrl/issues/27).

SNAPSHOT = Path(__file__).resolve().parents[1] / "docs" / "upstream"
ONLY_A_GET = "a GET is recorded only for a path the snapshot documents as a GET alone"


def endpoint_block(method: str, path: str, fence: str = "```") -> str:
    """One operation's ``#### Endpoint`` block, as ``scripts/refresh_upstream.py`` writes it."""
    return f"#### Endpoint\n\n{fence}\n{method} /api/v1/{path}\n{fence}\n"


def test_the_documented_method_comes_from_each_endpoint_block(tmp_path: Path) -> None:
    """Only an ``#### Endpoint`` block counts: a curl example or a loose line does not."""
    recorder = load_recorder()
    (tmp_path / "thing.md").write_text(
        "### List things\n\n"
        + endpoint_block("GET", "thing/list.json")
        + "\n#### Example\n\n```\ncurl -X POST https://x.example/api/v1/thing/list.json\n```\n\n"
        + endpoint_block("POST", "thing/create.json", fence="````")
        + "\nGET /api/v1/thing/create.json\n",
        encoding="utf-8",
    )
    (tmp_path / "other.md").write_text(
        endpoint_block("POST", "other/both.json") + "\n" + endpoint_block("GET", "other/both.json"),
        encoding="utf-8",
    )
    assert recorder.documented_methods(tmp_path) == {
        "thing/list.json": frozenset({"GET"}),
        "thing/create.json": frozenset({"POST"}),
        "other/both.json": frozenset({"GET", "POST"}),
    }


def test_every_endpoint_block_of_the_snapshot_is_read() -> None:
    """One path per block, none left unread; the fourteen write paths are POSTs upstream."""
    recorder = load_recorder()
    assert recorder.UPSTREAM == SNAPSHOT
    documented = recorder.documented_methods(SNAPSHOT)
    blocks = sum(
        len(re.findall(r"(?m)^#### Endpoint$", path.read_text(encoding="utf-8")))
        for path in SNAPSHOT.glob("*.md")
    )
    assert blocks > 300
    assert len(documented) == blocks
    assert set(documented.values()) == {frozenset({"GET"}), frozenset({"POST"})}
    for endpoint in FOURTEEN:
        assert documented[endpoint] == frozenset({"POST"}), endpoint


def test_every_committed_fixture_was_recorded_with_its_documented_method() -> None:
    documented = load_recorder().documented_methods(SNAPSHOT)
    fixtures = sorted((Path(__file__).parent / "fixtures").glob("*/*.json"))
    assert fixtures
    for path in fixtures:
        request = json.loads(path.read_text(encoding="utf-8"))["request"]
        endpoint = httpx.URL(request["url"]).path.removeprefix("/api/v1/")
        assert documented.get(endpoint) == frozenset({request["method"]}), path.name


@pytest.mark.parametrize(
    "endpoint",
    [
        "account/create.json",
        "account/update.json",
        "order/document/update.json",
        "order/continue.json",
        "fiscalperiod/switch.json",
        "journal/update_attachments.json",
        "person/categorize.json",
        "order/document/mail.json",
    ],
)
@pytest.mark.parametrize("method", [[], ["--method", "get"]])
def test_a_get_to_a_path_the_snapshot_documents_as_a_post_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    method: list[str],
) -> None:
    """Whether upstream acts on a GET to a POST path is unverified, so none is sent."""
    assert recorder.main([endpoint, "get", *method, "id=1"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out == (
        f"not recorded: docs/upstream/ documents {endpoint} as POST: {ONLY_A_GET}\n"
    )


@pytest.mark.parametrize(
    "endpoint", ["order/continue_as.json", "account/unknown/list.json", "journal/read_all.json"]
)
def test_a_get_to_a_path_the_snapshot_does_not_document_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    """Fails closed: a path without an Endpoint block has no method the recorder can trust."""
    assert recorder.main([endpoint, "get"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out == (
        f"not recorded: {endpoint} is not in docs/upstream/: {ONLY_A_GET}\n"
    )


def test_the_refusal_follows_the_snapshot_not_a_list(
    recorder: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A refreshed snapshot moves the refusal with it; two methods for one path refuse a GET."""
    snapshot = tmp_path / "upstream"
    snapshot.mkdir()
    (snapshot / "account.md").write_text(
        "\n".join(
            (
                endpoint_block("POST", "account/list.json"),
                endpoint_block("GET", "account/create.json"),
                endpoint_block("GET", "account/read.json"),
                endpoint_block("POST", "account/read.json"),
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(recorder, "UPSTREAM", snapshot)
    assert recorder.refusal("GET", "account/create.json") is None
    assert recorder.refusal("GET", "account/list.json") == (
        f"docs/upstream/ documents account/list.json as POST: {ONLY_A_GET}"
    )
    assert recorder.refusal("GET", "account/read.json") == (
        f"docs/upstream/ documents account/read.json as GET and POST: {ONLY_A_GET}"
    )
    assert recorder.refusal("GET", "currency/list.json") == (
        f"currency/list.json is not in docs/upstream/: {ONLY_A_GET}"
    )


@pytest.mark.parametrize("endpoint", ["journal/create.json", "person/create.json"])
def test_a_create_without_the_marker_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    assert recorder.main([endpoint, "ok", "--method", "POST", "title=Barverkauf"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out.startswith(
        "not recorded: a create.json is recorded only for a record marked xippios-live"
    )
    assert recorder.unmarked("POST", endpoint, {"company": "xippios-live AG"}) is None
    assert recorder.unmarked("POST", "journal/update.json", {"id": "51"}) is None
    assert recorder.unmarked("POST", "order/update.json", {"id": "8"}) is None
    # A payment has no text to mark, and a book entry carries its order's marker
    # (https://github.com/xippios/sdk-cashctrl/issues/44): their orders are read instead.
    assert recorder.unmarked("POST", "order/payment/create.json", {"orderIds": "21"}) is None
    booking = {"accountId": "3", "orderIds": "21", "description": "Zahlung"}
    assert recorder.unmarked("POST", "order/bookentry/create.json", booking) is None
    assert recorder.ORDER_WRITES == {
        "order/update_status.json": "ids",
        "order/payment/create.json": "orderIds",
        "order/bookentry/create.json": "orderIds",
    }
    assert recorder.BOOK_ENTRY_WRITES == {
        "order/bookentry/update.json": "id",
        "order/bookentry/delete.json": "ids",
    }


# The order writes: every order named is read first and must be marked, failing closed
# (https://github.com/xippios/sdk-cashctrl/pull/21). The reads are answered by respx with
# recorded order reads changed in memory.

ORDER_READ = f"https://{REAL}.cashctrl.com/api/v1/order/read.json"
ORDER_WRITE_CASES = [
    ("order/update_status.json", "ids", ["statusId=16"]),
    ("order/payment/create.json", "orderIds", ["date=2026-10-24", "type=PAIN"]),
    ("order/bookentry/create.json", "orderIds", ["accountId=3", "amount=50.00"]),
]
"""Each order write, the field naming its orders, and the rest of its pairs."""


STATUS_PAGE = load_fixture(
    Path(__file__).parent / "fixtures" / "account_list" / "wrong_key.json"
).response
"""CashCtrl's recorded 401 page, ``account_list/wrong_key``, which two tests serve at HTTP 200."""


def recorded_text(endpoint: str, case: str) -> str:
    """The body of the recorded answer ``<endpoint>/<case>``, as written."""
    return load_fixture(
        Path(__file__).parent / "fixtures" / endpoint / f"{case}.json"
    ).response.body


def recorded_body(endpoint: str, case: str) -> Any:
    """The decoded body of the recorded answer ``<endpoint>/<case>``, to change in memory."""
    return json.loads(recorded_text(endpoint, case))


def with_next(link: str) -> Any:
    """``account_list/only_active_finanz`` with its first account given ``next``, in memory."""
    body = recorded_body("account_list", "only_active_finanz")
    body["data"][0]["next"] = link
    return body


def order_answer(order_id: int, *, nr: str, description: str | None) -> dict[str, Any]:
    """The recorded read of the marked order 20 (``order_read/for_update``), given another
    id, ``nr`` and ``description``: a read changed in memory (conventions §10, kind 4)."""
    path = Path(__file__).parent / "fixtures" / "order_read" / "for_update.json"
    body: dict[str, Any] = json.loads(json.loads(path.read_text())["response"]["body"])
    body["data"].update(id=order_id, nr=nr, description=description)
    return body


def serve_orders(respx_mock: respx.MockRouter, *answers: tuple[int, Any]) -> list[respx.Route]:
    """One ``order/read.json`` route per order id, answering ``httpx.Response`` or JSON."""
    routes = []
    for order_id, answer in answers:
        route = respx_mock.get(ORDER_READ, params={"id": str(order_id)})
        response = (
            answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)
        )
        routes.append(route.mock(return_value=response))
    return routes


@pytest.mark.parametrize(("endpoint", "field", "pairs"), ORDER_WRITE_CASES)
@pytest.mark.parametrize(
    "marked",
    [
        {"nr": "xippios-live", "description": "xippios-live test"},
        {"nr": "xippios-live", "description": None},
        {"nr": "EK-2026-901", "description": "xippios-live test"},
    ],
    ids=["nr and description", "nr", "description"],
)
def test_an_order_write_on_marked_orders_reads_them_then_sends_it(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    field: str,
    pairs: list[str],
    marked: dict[str, Any],
) -> None:
    """NOT RECORDED: each order's read is the recorded one changed in memory by order_answer
    (conventions §10, kind 4), and the write's success is composed in the shape the writes
    were recorded answering (kind 2)."""
    reads = serve_orders(
        respx_mock, (21, order_answer(21, **marked)), (22, order_answer(22, **marked))
    )
    write = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}").mock(
        return_value=httpx.Response(200, json={"success": True, "message": "ok"})
    )
    argv = [endpoint, "ok", "--method", "POST", f"{field}=21,22", *pairs]
    assert recorder.main(argv) == 0
    assert [route.call_count for route in reads] == [1, 1], "one read per order, no more"
    assert write.call_count == 1
    assert [call.request.method for call in respx_mock.calls] == ["GET", "GET", "POST"]
    assert write.calls.last.request.content.decode().startswith(f"{field}=21%2C22&")
    written = tmp_path / "tests" / "fixtures" / recorder.fixture_endpoint(endpoint) / "ok.json"
    fixture = json.loads(written.read_text())
    assert fixture["request"]["url"] == f"https://demo.cashctrl.com/api/v1/{endpoint}"
    assert "order/read.json" not in written.read_text(), "the reads are never recorded"
    out = capsys.readouterr().out
    assert "order/delete.json for the marked orders it named" in out
    assert ("no delete of a payment" in out) is (endpoint == "order/payment/create.json")
    books = endpoint == "order/bookentry/create.json"
    assert (
        "record or run order/bookentry/delete.json for the entry it booked, then" in out
    ) is books


@pytest.mark.parametrize(("endpoint", "field", "pairs"), ORDER_WRITE_CASES)
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            order_answer(22, nr="EK-2026-001", description="Wareneinkauf Büromöbel"),
            "order 22 carries no marker",
        ),
        (
            order_answer(22, nr="xippios-live-2", description="xippios live"),
            "order 22 carries no marker",
        ),
        (
            httpx.Response(
                200,
                json={"success": False, "errorMessage": "This order does not exist.", "data": None},
            ),
            r"order 22 could not be read \(HTTP 200\)",
        ),
        (
            httpx.Response(
                500,
                text="CashCtrl - 500 Internal Server Error",
                headers={"content-type": "text/plain;charset=utf-8"},
            ),
            r"order 22 could not be read \(HTTP 500\)",
        ),
        (
            httpx.Response(200, headers=list(STATUS_PAGE.headers), text=STATUS_PAGE.body),
            r"order 22 could not be read",
        ),
        (order_answer(23, nr="xippios-live", description=None), r"order 22 could not be read"),
    ],
    ids=["unmarked", "near miss", "unknown order", "server error", "not json", "another id"],
)
def test_an_order_write_naming_an_unmarked_or_unreadable_order_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    field: str,
    pairs: list[str],
    answer: Any,
    reason: str,
) -> None:
    """Fail closed: the first order is marked, the second is not or cannot be read.

    NOT RECORDED: the reads are the recorded read changed in memory by order_answer (conventions
    §10, kind 4), a refusal composed in the shape account_read/unknown_id recorded and the
    documented 500 composed as CashCtrl's status pages were recorded (kind 2), and CashCtrl's
    recorded 401 page served at HTTP 200, a form upstream was not seen to send (kind 4).
    """
    marked = order_answer(21, nr="xippios-live", description="xippios-live test")
    reads = serve_orders(respx_mock, (21, marked), (22, answer))
    write = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    argv = [endpoint, "refused", "--method", "POST", f"{field}=21,22", *pairs]
    assert recorder.main(argv) == 1
    assert [route.call_count for route in reads] == [1, 1]
    assert not write.called, "nothing is sent to the write path"
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert re.match(
        rf"not recorded: {re.escape(endpoint)} is recorded only for orders marked "
        rf"xippios-live: {reason}",
        out,
    ), out
    assert "demo organisation changed" not in out
    assert "Büromöbel" not in out, "no answer is printed"
    assert "does not exist" not in out, "no answer is printed"


@pytest.mark.parametrize(("endpoint", "field", "pairs"), ORDER_WRITE_CASES)
@pytest.mark.parametrize("ids", [None, "", "0", "21,", "21;22", "abc", "-1", "2.5"])
def test_an_order_write_without_order_ids_is_refused_before_any_request(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    field: str,
    pairs: list[str],
    ids: str | None,
) -> None:
    named = [] if ids is None else [f"{field}={ids}"]
    assert recorder.main([endpoint, "refused", "--method", "POST", *named, *pairs]) == 1
    assert not respx_mock.calls, "no read and no write"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out.startswith(
        f"not recorded: {endpoint} is recorded only for orders marked xippios-live: {field} "
        "must name the orders"
    )


def test_the_order_ids_and_the_marker_are_read_as_the_live_tests_read_them(
    recorder: ModuleType,
) -> None:
    assert recorder.order_ids("20") == [20]
    assert recorder.order_ids("20,21") == [20, 21]
    assert recorder.order_ids("20, 21") == [20, 21]
    for wrong in ("", "0", "20,", ",20", "x", "-3", "1e3", "\uff12\uff10"):
        assert recorder.order_ids(wrong) is None, wrong
    assert recorder.marked_order({"nr": "xippios-live", "description": None})
    assert recorder.marked_order({"nr": None, "description": "a xippios-live order"})
    assert not recorder.marked_order({"nr": "xippios-live-1", "description": "xippios live"})
    assert not recorder.marked_order({"nr": None, "description": None})
    assert not recorder.marked_order(None)
    assert not recorder.marked_order(["xippios-live"])


# The book entry writes: an update or a delete names entries, not orders, so each entry is
# read for its order, and that order must be marked
# (https://github.com/xippios/sdk-cashctrl/issues/44). The entry reads are answered with
# the recorded read of a seeded entry changed in memory.

ENTRY_READ = f"https://{REAL}.cashctrl.com/api/v1/order/bookentry/read.json"
BOOK_ENTRY_CASES = [
    ("order/bookentry/update.json", "id", "31", ["accountId=3", "amount=60.00"]),
    ("order/bookentry/delete.json", "ids", "31,32", []),
]
"""Each book entry write, the field naming its entries, their ids and the rest of its pairs."""


def entry_answer(entry_id: int, order_id: object) -> dict[str, Any]:
    """The recorded read of the seeded entry 5 (``order_bookentry_read/generated``), given
    another id and order: a read changed in memory (conventions §10, kind 4)."""
    path = Path(__file__).parent / "fixtures" / "order_bookentry_read" / "generated.json"
    body: dict[str, Any] = json.loads(json.loads(path.read_text())["response"]["body"])
    body["data"].update(id=entry_id, orderId=order_id)
    return body


def serve_entries(respx_mock: respx.MockRouter, *answers: tuple[int, Any]) -> list[respx.Route]:
    """One ``order/bookentry/read.json`` route per entry id, answering a response or JSON."""
    routes = []
    for entry_id, answer in answers:
        route = respx_mock.get(ENTRY_READ, params={"id": str(entry_id)})
        response = (
            answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)
        )
        routes.append(route.mock(return_value=response))
    return routes


@pytest.mark.parametrize(("endpoint", "field", "ids", "pairs"), BOOK_ENTRY_CASES)
def test_a_book_entry_write_reads_each_entry_and_its_order_then_sends_it(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    field: str,
    ids: str,
    pairs: list[str],
) -> None:
    """NOT RECORDED: the reads are the recorded ones changed in memory by entry_answer and
    order_answer (conventions §10, kind 4), and the write's success is composed in the shape
    the writes were recorded answering (kind 2)."""
    named = [int(entry_id) for entry_id in ids.split(",")]
    entries = serve_entries(
        respx_mock, *((entry_id, entry_answer(entry_id, 21)) for entry_id in named)
    )
    (order,) = serve_orders(respx_mock, (21, order_answer(21, nr="xippios-live", description=None)))
    write = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}").mock(
        return_value=httpx.Response(200, json={"success": True, "message": "ok"})
    )
    argv = [endpoint, "ok", "--method", "POST", f"{field}={ids}", *pairs]
    assert recorder.main(argv) == 0
    assert [route.call_count for route in entries] == [1] * len(named), "one read per entry"
    assert order.call_count == len(named), "and one read of its order"
    assert write.call_count == 1
    assert [call.request.method for call in respx_mock.calls] == ["GET", "GET"] * len(named) + [
        "POST"
    ]
    written = tmp_path / "tests" / "fixtures" / recorder.fixture_endpoint(endpoint) / "ok.json"
    assert "read.json" not in written.read_text(), "the reads are never recorded"
    out = capsys.readouterr().out
    assert f"the demo organisation changed: POST {endpoint} was sent;" in out


@pytest.mark.parametrize(("endpoint", "field", "ids", "pairs"), BOOK_ENTRY_CASES)
@pytest.mark.parametrize(
    ("entry", "order", "reason"),
    [
        (
            entry_answer(31, 22),
            order_answer(22, nr="EK-2026-001", description="Wareneinkauf Büromöbel"),
            "order 22 of book entry 31 carries no marker",
        ),
        (
            entry_answer(31, 22),
            httpx.Response(
                200, json={"success": False, "errorMessage": "Unknown order.", "data": None}
            ),
            r"order 22 of book entry 31 could not be read \(HTTP 200\)",
        ),
        (entry_answer(31, None), None, "book entry 31 names no order"),
        (entry_answer(31, "22"), None, "book entry 31 names no order"),
        (entry_answer(31, True), None, "book entry 31 names no order"),
        (
            httpx.Response(200, json={"success": False, "message": "This entry does not exist."}),
            None,
            r"book entry 31 could not be read \(HTTP 200\)",
        ),
        (
            httpx.Response(
                500,
                text="CashCtrl - 500 Internal Server Error",
                headers={"content-type": "text/plain;charset=utf-8"},
            ),
            None,
            r"book entry 31 could not be read \(HTTP 500\)",
        ),
        (
            httpx.Response(200, headers=list(STATUS_PAGE.headers), text=STATUS_PAGE.body),
            None,
            "book entry 31 could not be read",
        ),
        (entry_answer(33, 21), None, "book entry 31 could not be read"),
    ],
    ids=[
        "unmarked order",
        "unreadable order",
        "no order",
        "order as text",
        "order as a flag",
        "unknown entry",
        "server error",
        "not json",
        "another id",
    ],
)
def test_a_book_entry_write_on_an_unmarked_or_unreadable_entry_is_refused(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    field: str,
    ids: str,
    pairs: list[str],
    entry: Any,
    order: Any,
    reason: str,
) -> None:
    """Fail closed: the entry 31 cannot be read, names no order, or its order is unmarked.

    NOT RECORDED: the reads are the recorded ones changed in memory by entry_answer and
    order_answer (conventions §10, kind 4), refusals composed in the shapes
    account_read/unknown_id and journal_delete/already_deleted recorded and the documented 500
    composed as CashCtrl's status pages were recorded (kind 2), and CashCtrl's recorded 401 page
    served at HTTP 200, a form upstream was not seen to send (kind 4).
    """
    entries = serve_entries(respx_mock, (31, entry))
    if order is not None:
        serve_orders(respx_mock, (22, order))
    write = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    argv = [endpoint, "refused", "--method", "POST", f"{field}={ids}", *pairs]
    assert recorder.main(argv) == 1
    assert entries[0].call_count == 1
    assert not write.called, "nothing is sent to the write path"
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert re.match(
        rf"not recorded: {re.escape(endpoint)} is recorded only for orders marked "
        rf"xippios-live: {reason}",
        out,
    ), out
    assert "demo organisation changed" not in out
    assert "Büromöbel" not in out, "no answer is printed"
    assert "does not exist" not in out, "no answer is printed"


@pytest.mark.parametrize(
    ("endpoint", "argument", "needed"),
    [
        ("order/bookentry/update.json", None, "id must name one book entry"),
        ("order/bookentry/update.json", "id=31,32", "id must name one book entry"),
        ("order/bookentry/update.json", "id=0", "id must name one book entry"),
        ("order/bookentry/update.json", "ids=31", "id must name one book entry"),
        ("order/bookentry/delete.json", None, "ids must name the book entries"),
        ("order/bookentry/delete.json", "ids=31,", "ids must name the book entries"),
        ("order/bookentry/delete.json", "ids=abc", "ids must name the book entries"),
    ],
)
def test_a_book_entry_write_without_entry_ids_is_refused_before_any_request(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    argument: str | None,
    needed: str,
) -> None:
    named = [] if argument is None else [argument]
    assert recorder.main([endpoint, "refused", "--method", "POST", *named, "accountId=3"]) == 1
    assert not respx_mock.calls, "no read and no write"
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out.startswith(
        f"not recorded: {endpoint} is recorded only for orders marked xippios-live: {needed}"
    )


def test_a_write_is_recorded_with_its_form_body(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pairs go as a form body, in their order, as the write tools send theirs.

    NOT RECORDED: the write's answer, composed in the shape journal_create/ok recorded
    (conventions §10, kind 2).
    """
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/journal/create.json")
    answer = {"success": True, "insertId": 52, "message": "Buchung gespeichert"}
    route.mock(return_value=httpx.Response(200, json=answer))
    pairs = ["title=xippios-live fixture", "amount=100.00", "debitId=3", "notes=a&b=c"]
    assert recorder.main(["journal/create.json", "ok", "--method", "POST", *pairs]) == 0
    sent = route.calls.last.request
    assert sent.url.query == b"", "no query: the pairs are the form body"
    assert sent.headers["Content-Type"] == "application/x-www-form-urlencoded; charset=UTF-8"
    assert sent.content == b"title=xippios-live+fixture&amount=100.00&debitId=3&notes=a%26b%3Dc"
    written = tmp_path / "tests" / "fixtures" / "journal_create" / "ok.json"
    fixture = json.loads(written.read_text())
    assert fixture["request"]["method"] == "POST"
    assert fixture["request"]["url"] == "https://demo.cashctrl.com/api/v1/journal/create.json"
    assert fixture["request"]["body"] == sent.content.decode()
    assert fixture["request"]["content_type"] == (
        "application/x-www-form-urlencoded; charset=UTF-8"
    )
    out = capsys.readouterr().out
    assert "the demo organisation changed: POST journal/create.json was sent;" in out
    assert "upstream answered insertId 52;" in out
    assert "record or run the matching delete.json" in out
    assert "Buchung" not in out, "nothing of the answer but the insertId is printed"


def test_a_write_without_insert_id_still_says_the_organisation_changed(
    recorder: ModuleType, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/journal/delete.json")
    route.mock(
        return_value=response_from_fixture(load_fixture(FIXTURES / "journal_delete" / "ok.json"))
    )
    assert recorder.main(["journal/delete.json", "ok", "--method", "POST", "ids=52"]) == 0
    assert route.calls.last.request.content == b"ids=52"
    out = capsys.readouterr().out
    assert "the demo organisation changed: POST journal/delete.json was sent; record" in out
    assert "insertId" not in out


def test_the_request_body_is_scrubbed_like_the_rest(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    """An e-mail address, the demo host and the key in a form body never reach the file.

    NOT RECORDED: the write's answer, composed in the shape the writes were recorded answering
    (conventions §10, kind 2).
    """
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/person/create.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "insertId": 13}))
    contacts = '[{"type":"EMAIL_WORK","address":"jane@corp.example"}]'
    pairs = [
        "company=xippios-live Fixture GmbH",
        f"contacts={contacts}",
        f"notes=see https://{REAL}.cashctrl.com and {KEY}",
    ]
    assert recorder.main(["person/create.json", "ok", "--method", "POST", *pairs]) == 0
    text = (tmp_path / "tests" / "fixtures" / "person_create" / "ok.json").read_text()
    for gone in ("jane", "corp.example", REAL, KEY):
        assert gone not in text
    body = json.loads(text)["request"]["body"]
    assert "user%40example.com" in body
    assert "demo.cashctrl.com" in body
    assert "REDACTED" in body


def test_a_form_body_keeps_its_percent_escapes_around_an_address(recorder: ModuleType) -> None:
    """The local part never takes in an escape: ``%22user%40...`` keeps its ``%22``.

    Found when ``person_create/ok`` was first recorded on 2026-10-24: the scrub read
    ``%5B%7B%22address%22%3A%22user`` as the local part and wrote ``contacts=user%40...``,
    a body other than the one sent. Only the address changes now.
    """
    contacts = '[{"address":"user@example.com","type":"EMAIL_WORK"}]'
    other = '[{"address":"jane.doe@corp.example","type":"EMAIL_WORK"}]'
    body = urlencode({"contacts": contacts, "x": other, "q": "jane@corp.example"})
    expected = urlencode({"contacts": contacts, "x": contacts, "q": "user@example.com"})
    assert recorder.scrub_text(body) == expected


@pytest.mark.parametrize(
    ("body", "leak"),
    [
        ("title=a%40b.example", "an e-mail address other than user@example.com"),
        (
            "items=%5B%7B%22description%22%3A%22jo%40corp.example%22%7D%5D",
            "an e-mail address other than user@example.com",
        ),
        ("createdBy=API%3AZZZZ", "an API user tag other than API:REDACTED"),
        (f"notes={REAL}", f"the value of {TENANTS.var(DEMO, 'SUBDOMAIN')}"),
        ("token=abc", "a value other than null or REDACTED under token"),
        ("ssn=756.0000.0000.00", "a value other than null or REDACTED under ssn"),
        (
            "bankAccounts=%5B%7B%22iban%22%3A%22CH00TEST%22%2C%22type%22%3A%22DEFAULT%22%7D%5D",
            "a value other than null or REDACTED under iban",
        ),
    ],
    ids=["address", "address-in-json", "api-tag", "subdomain", "token-field", "ssn", "iban"],
)
def test_the_final_check_covers_the_request_body(
    recorder: ModuleType, body: str, leak: str
) -> None:
    text = json.dumps(
        {
            "request": {"url": "https://demo.cashctrl.com/api/v1/x/create.json", "body": body},
            "response": {"headers": [], "body": "{}"},
        }
    )
    leaks, _ = recorder.check(text, REAL, KEY)
    assert leak in leaks


def test_a_key_like_word_in_the_request_body_goes_to_review(recorder: ModuleType) -> None:
    text = json.dumps(
        {
            "request": {"url": "https://demo.cashctrl.com/", "body": "notes=password+reset"},
            "response": {"headers": [], "body": "{}"},
        }
    )
    assert recorder.check(text, REAL, KEY) == ([], ["request body mentions 'password'"])


def test_get_may_be_spelt_in_lower_case(recorder: ModuleType, respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/currency/list.json")
    route.mock(
        return_value=response_from_fixture(
            load_fixture(FIXTURES / "currency_list" / "default.json")
        )
    )
    assert recorder.main(["currency/list.json", "empty", "--method", "get"]) == 0
    assert route.calls.last.request.method == "GET"


@pytest.mark.parametrize(
    "endpoint",
    [
        "account/balance",
        "account/costcenter/balance",
        "fiscalperiod/result",
        "setting/get",
        "currency/exchangerate",
        "account/list.pdf",
        "account/list.xlsx",
        "account/list.csv",
        "person/list.vcf",
    ],
)
def test_only_json_endpoints_are_recorded(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    assert recorder.main([endpoint, "not_json", "id=1"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out.startswith(
        f"not recorded: only .json endpoints and nine file paths are recorded, not {endpoint}: "
    )
    assert "a bare number or a document" in out


FIXTURES = Path(__file__).parent / "fixtures"
FILE_REFUSALS = {
    "report/element/download.pdf": ("report_element_download_pdf", "elementId"),
    "report/element/download.xlsx": ("report_element_download_xlsx", "elementId"),
    "report/collection/download.pdf": ("report_collection_download_pdf", "collectionId"),
    "report/collection/download.xlsx": ("report_collection_download_xlsx", "collectionId"),
    "order/document/read.pdf": ("order_document_read_pdf", "ids"),
    "report/element/download.csv": ("report_element_download_csv", "elementId"),
    "report/element/download.xml": ("report_element_download_xml", "elementId"),
    "report/collection/download.csv": ("report_collection_download_csv", "collectionId"),
    "order/document/read.zip": ("order_document_read_zip", "ids"),
}
"""The nine file paths whose refusal is recorded, their wrappers' fixture directories and ids."""
UNRECORDED_FILE_PATHS = frozenset(
    {
        "order/document/read.zip",
        "report/element/download.csv",
        "report/element/download.xml",
        "report/collection/download.csv",
    }
)
"""The four of them whose own 404 is not recorded yet, added beside the five
(https://github.com/xippios/sdk-cashctrl/issues/75): ``recorded_404`` composes theirs."""
JSON_UTF8 = "application/json;charset=utf-8"


def recorded_404(endpoint: str) -> httpx.Response:
    """The 404 recorded at ``endpoint`` for an id no record has, as upstream sent it.

    NOT RECORDED at the paths of ``UNRECORDED_FILE_PATHS``: the 404 that
    ``error-handling.md`` documents, composed in the shape the five recorded ones share,
    plain text (conventions §10, kind 2).
    """
    directory, _ = FILE_REFUSALS[endpoint]
    if endpoint in UNRECORDED_FILE_PATHS:
        return httpx.Response(
            404,
            content=b"CashCtrl - 404 Not Found",
            headers={"content-type": "text/plain;charset=utf-8"},
        )
    return response_from_fixture(load_fixture(FIXTURES / directory / "unknown_id.json"))


def recorded_404_changed(
    endpoint: str, *, status: int, content_type: str, binary: bool = False, **headers: str
) -> httpx.Response:
    """NOT RECORDED: ``endpoint``'s recorded 404 changed in memory (conventions §10, kind 4).

    Served at another status or under another content type, with a header added, and for
    a binary body its first byte made no UTF-8: a form upstream was not seen to send at
    these paths, which reaches the recorder's branches as an answer of that form would.
    """
    answer = recorded_404(endpoint)
    content = (b"\xff" + answer.content[1:]) if binary else answer.content
    kept = [
        (name, value)
        for name, value in answer.headers.multi_items()
        if name.lower() not in ("content-type", "content-length")
    ]
    added = [(name.replace("_", "-"), value) for name, value in headers.items()]
    return httpx.Response(
        status, headers=[*kept, *added, ("content-type", content_type)], content=content
    )


def test_the_file_paths_are_named_in_one_constant() -> None:
    """The maintainer's decision of 2026-11-21, five, and the four formats beside them: nine,
    and no other; a path's 404 is composed until its own is recorded."""
    assert frozenset(FILE_REFUSALS) == load_recorder().FILE_PATHS
    assert len(FILE_REFUSALS) == 9
    for endpoint, (directory, _) in FILE_REFUSALS.items():
        recorded = (FIXTURES / directory / "unknown_id.json").is_file()
        assert recorded is (endpoint not in UNRECORDED_FILE_PATHS), endpoint


@pytest.mark.parametrize("endpoint", sorted(FILE_REFUSALS))
def test_a_file_path_records_the_404_of_an_unknown_id(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    """Each path's own recorded 404 is an error with a text body: written in its wrapper's dir."""
    directory, name = FILE_REFUSALS[endpoint]
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    route.mock(return_value=recorded_404(endpoint))
    assert recorder.main([endpoint, "unknown_id", f"{name}=999999999"]) == 0
    assert route.call_count == 1
    assert route.calls.last.request.url.params[name] == "999999999"
    written = tmp_path / "tests" / "fixtures" / directory / "unknown_id.json"
    recorded = json.loads(written.read_text())
    assert recorded["response"]["status"] == 404
    assert recorded["response"]["body"] == "CashCtrl - 404 Not Found"
    url = f"https://demo.cashctrl.com/api/v1/{endpoint}?{name}=999999999"
    assert capsys.readouterr().out == f"404 {url}\n"


@pytest.mark.parametrize("endpoint", sorted(FILE_REFUSALS))
def test_a_text_error_under_a_files_content_type_is_written(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter, endpoint: str
) -> None:
    """A 404 labelled as a PDF whose body is text is still an error answer, and is written."""
    directory, name = FILE_REFUSALS[endpoint]
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    route.mock(
        return_value=recorded_404_changed(endpoint, status=404, content_type="application/pdf")
    )
    assert recorder.main([endpoint, "labelled", f"{name}=1"]) == 0
    assert (tmp_path / "tests" / "fixtures" / directory / "labelled.json").is_file()


@pytest.mark.parametrize("endpoint", sorted(FILE_REFUSALS))
def test_a_file_paths_refusal_at_http_200_is_recorded(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter, endpoint: str
) -> None:
    """CashCtrl's refusal, ``success`` false, is no file either, whatever path answers it.

    NOT RECORDED: CashCtrl's documented refusal, composed in the shape
    ``account_read/missing_id`` recorded (conventions §10, kind 2).
    """
    directory, name = FILE_REFUSALS[endpoint]
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    refusal = b'{"success":false,"errorMessage":"No.","data":null}'
    route.mock(
        return_value=httpx.Response(200, content=refusal, headers={"content-type": JSON_UTF8})
    )
    assert recorder.main([endpoint, "refused", f"{name}=1"]) == 0
    assert (tmp_path / "tests" / "fixtures" / directory / "refused.json").is_file()


ANSWERS_NOT_WRITTEN: dict[str, Callable[[str], httpx.Response]] = {
    # The path's recorded 404 changed in memory (``recorded_404_changed``, kind 4).
    "binary-pdf": lambda endpoint: recorded_404_changed(
        endpoint, status=200, content_type="application/pdf;charset=UTF-8", binary=True
    ),
    "binary-xlsx": lambda endpoint: recorded_404_changed(
        endpoint, status=200, content_type="application/vnd.ms-excel", binary=True
    ),
    "text-pdf": lambda endpoint: recorded_404_changed(
        endpoint, status=200, content_type="application/pdf"
    ),
    "text-labelled-json": lambda endpoint: recorded_404_changed(
        endpoint, status=200, content_type=JSON_UTF8
    ),
    "redirect": lambda endpoint: recorded_404_changed(
        endpoint, status=302, content_type="text/plain;charset=utf-8", location="/"
    ),
    "binary-404-pdf": lambda endpoint: recorded_404_changed(
        endpoint, status=404, content_type="application/pdf", binary=True
    ),
    # NOT RECORDED: shapes recorded at ``.json`` operations, a read's and a list's, composed
    # (conventions §10, kind 2): JSON that is no refusal.
    "json-success": lambda _: httpx.Response(
        200, content=b'{"success":true,"data":{"id":1}}', headers={"content-type": JSON_UTF8}
    ),
    # NOT RECORDED: a list's recorded shape, composed (conventions §10, kind 2).
    "json-list": lambda _: httpx.Response(
        200, content=b'{"total":0,"data":[]}', headers={"content-type": "application/json"}
    ),
}
"""Answers a file path never writes: a file, JSON that is no refusal, a 3xx, a binary 404."""


@pytest.mark.parametrize("kind", sorted(ANSWERS_NOT_WRITTEN))
@pytest.mark.parametrize("endpoint", sorted(FILE_REFUSALS))
def test_a_file_path_writes_no_answer_but_an_error_or_a_refusal(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    kind: str,
) -> None:
    """Only an error of HTTP 4xx or 5xx with a text body, or the refusal at HTTP 2xx.

    Any other answer spends its one request and is never written, whatever its content
    type says: a file, a file whose bytes happen to be text, JSON that is no refusal, a
    redirect, an error whose body is binary.
    """
    _, name = FILE_REFUSALS[endpoint]
    answer = ANSWERS_NOT_WRITTEN[kind](endpoint)
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
    route.mock(return_value=answer)
    assert recorder.main([endpoint, "not_kept", f"{name}=1"]) == 1
    assert route.call_count == 1
    assert not (tmp_path / "tests" / "fixtures").exists()
    out = capsys.readouterr().out
    assert out.startswith("not written tests/fixtures/")
    content_type = answer.headers["content-type"]
    if answer.is_redirect:  # core's refusal of a 3xx comes first, on every path (ADR-0066)
        assert f"GET /api/v1/{endpoint} answered HTTP 302 Found, no final answer" in out
    else:
        assert (
            f"{endpoint} answered HTTP {answer.status_code} ({content_type}), which a file path"
            in out
        )
    assert REAL not in out


@pytest.mark.parametrize(
    "endpoint",
    [
        "report/collection/download.xml",
        "report/collection/download_annualreport.pdf",
        "order/document/read.xlsx",
        "person/list.vcf",
        "journal/list.pdf",
    ],
)
def test_any_other_file_path_is_still_refused(
    recorder: ModuleType,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
) -> None:
    assert recorder.main([endpoint, "not_json", "id=1"]) == 1
    assert not respx_mock.calls, "refused before any request"
    assert capsys.readouterr().out.startswith(
        f"not recorded: only .json endpoints and nine file paths are recorded, not {endpoint}: "
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "account/list.json",
        "account/bank/list.json",
        "currency/list.json",
        "fiscalperiod/list.json",
        "tax/list.json",
        "person/list.json",
        "order/list.json",
        "journal/list.json",
        "location/list.json",
        "history/list.json",
        "setting/read.json",
    ],
)
def test_every_json_get_of_any_module_may_be_recorded(recorder: ModuleType, endpoint: str) -> None:
    """The demo organisation is synthetic: no module is refused, ``account/bank/`` included."""
    assert recorder.refusal("GET", endpoint) is None
    for gone in ("ALLOWED_MODULES", "REFUSED_PATHS", "AMOUNT_KEY", "body_amounts"):
        assert not hasattr(recorder, gone), f"{gone} went with the provisional policies"


def test_amounts_are_recorded(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    """Non-zero amounts are recorded as sent: the demo organisation's books are invented.

    NOT RECORDED: lists composed in the shapes the account and journal lists were recorded, with
    the amounts the recorder keeps (conventions §10, kind 2).
    """
    record = {"id": 7, "openingAmount": 100000, "endAmount": "4850.00", "targetMax": 12.5}
    entry = {"id": 3, "amount": 4800.0, "debitId": 4, "creditId": 9}
    for endpoint, body in (
        ("account/list.json", {"total": 1, "data": [record]}),
        ("journal/list.json", {"total": 1, "data": [entry]}),
    ):
        route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/{endpoint}")
        route.mock(return_value=httpx.Response(200, json=body))
        assert recorder.main([endpoint, "with_amounts"]) == 0
        directory = recorder.fixture_endpoint(endpoint)
        written = tmp_path / "tests" / "fixtures" / directory / "with_amounts.json"
        assert json.loads(json.loads(written.read_text())["response"]["body"]) == body


@pytest.mark.parametrize(
    "written",
    [
        "jane&#64;corp.example",
        "jane&#064;corp.example",
        "jane&#x40;corp.example",
        "jane&#X40;corp.example",
        "jane&commat;corp.example",
    ],
)
def test_html_entities_count_as_at(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter, written: str
) -> None:
    """NOT RECORDED: a read composed in the shape the account reads were recorded, carrying an
    address written with HTML entities, which no scrubbed recording keeps (conventions §10, kind
    2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/account/read.json")
    notes = f"<p>Questions to <a href='mailto:{written}'>{written}</a></p>"
    route.mock(return_value=httpx.Response(200, json={"success": True, "data": {"notes": notes}}))
    assert recorder.main(["account/read.json", "html", "id=1"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "account_read" / "html.json").read_text()
    assert "jane" not in text
    assert "corp.example" not in text
    data = json.loads(json.loads(text)["response"]["body"])["data"]
    assert data["notes"] == (
        "<p>Questions to <a href='mailto:user@example.com'>user@example.com</a></p>"
    )
    leaks, _ = recorder.check(
        json.dumps({"request": {"url": ""}, "response": {"headers": [], "body": notes}}),
        REAL,
        KEY,
    )
    assert leaks == ["an e-mail address other than user@example.com"], "and in the final check"


OWN = f"API:{KEY[:4]}"
"""The tag CashCtrl gives the recorder's own API user: ``API:`` and the key's first four."""


def fixture_text(url: str = "", headers: list[list[str]] | None = None, body: str = "{}") -> str:
    """A serialised fixture as ``check`` reads it."""
    response = {"headers": headers or [], "body": body}
    return json.dumps({"request": {"url": url}, "response": response})


def test_api_user_tags_become_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """In ``createdBy`` and ``lastUpdatedBy``, in any case, also right after a JSON escape.

    NOT RECORDED: a list composed in the shape the lists were recorded, its record carrying live
    API user tags, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    record = {
        "id": 2,
        "createdBy": OWN,
        "lastUpdatedBy": "api:zq7x",  # another API user's key, in lower case
        "notes": "first line\nAPI:Ab12 wrote this",  # raw JSON: \n, then the tag
        "custom": "SYSTEM",
    }
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/fiscalperiod/list.json")
    route.mock(return_value=httpx.Response(200, json={"total": 1, "data": [record]}))
    assert recorder.main(["fiscalperiod/list.json", "api_users"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "fiscalperiod_list" / "api_users.json").read_text()
    for gone in (KEY[:4], "zq7x", "Ab12"):
        assert gone not in text
    (written,) = json.loads(json.loads(text)["response"]["body"])["data"]
    assert (written["createdBy"], written["lastUpdatedBy"]) == ("API:REDACTED", "API:REDACTED")
    assert written["notes"] == "first line\nAPI:REDACTED wrote this", "still the JSON sent"
    assert written["custom"] == "SYSTEM"
    assert KEY[:4] not in capsys.readouterr().out


@pytest.mark.parametrize(
    "content",
    [
        # glued to a word: the scrub leaves it
        b'{"total": 1, "data": [{"notes": "xAPI:Ab12"}]}',
        ('{"total": 1, "data": [{"notes": "x' + OWN + '"}]}').encode(),
        # only the decoded string shows the marker
        b'{"total": 1, "data": [{"createdBy": "\\u0041PI:Ab12"}]}',
        ('{"total": 1, "data": [{"createdBy": "\\u0041PI:' + KEY[:4] + '"}]}').encode(),
    ],
    ids=["glued", "own-glued", "escaped-marker", "own-escaped-marker"],
)
def test_a_tag_the_scrub_cannot_reach_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
) -> None:
    """NOT RECORDED: a list composed in the shape the fiscal period lists were recorded, carrying a
    tag the scrub cannot reach, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/fiscalperiod/list.json")
    route.mock(return_value=httpx.Response(200, content=content))
    assert recorder.main(["fiscalperiod/list.json", "unreachable"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "fiscalperiod_list").exists()
    out = capsys.readouterr().out
    assert "an API user tag other than API:REDACTED" in out
    for hidden in ("Ab12", KEY[:4]):
        assert hidden not in out


@pytest.mark.parametrize(
    "text",
    [
        fixture_text(body=json.dumps({"createdBy": "API:Zq7x"})),
        fixture_text(body=json.dumps({"createdBy": "api:zq7x"})),
        fixture_text(body=json.dumps({"lastUpdatedBy": "Api:Zq7x"})),
        fixture_text(body=json.dumps({"notes": "xAPI:Ab12"})),
        fixture_text(body=json.dumps({"notes": "line\nAPI:Ab12"})),
        fixture_text(body=json.dumps({"createdBy": OWN})),
        fixture_text(body=json.dumps({"createdBy": OWN.lower()})),
        fixture_text(headers=[["x-user", "API:Zq7x"]]),
        fixture_text(url="https://demo.cashctrl.com/api/v1/x.json?q=API:Zq7x"),
    ],
    ids=[
        "body",
        "lower-case",
        "mixed-case",
        "glued",
        "after-escape",
        "own",
        "own-lower-case",
        "header",
        "url",
    ],
)
def test_the_check_refuses_any_tag_in_any_case_and_position(
    recorder: ModuleType, text: str
) -> None:
    leaks, _ = recorder.check(text, REAL, KEY)
    assert "an API user tag other than API:REDACTED" in leaks
    for hidden in ("Zq7x", "zq7x", "Ab12", KEY[:4], KEY[:4].lower()):
        assert all(hidden not in leak for leak in leaks)


@pytest.mark.parametrize(
    "written",
    [f"API%3A{KEY[:4]}", f"API: {KEY[:4]}", f"API&#58;{KEY[:4]}", f"api&colon;{KEY[:4]}"],
    ids=["url-encoded", "space", "decimal-entity", "named-entity"],
)
def test_the_own_tag_is_found_where_the_general_pattern_is_not(
    recorder: ModuleType, written: str
) -> None:
    """The deciding branch here is the key's own tag: the general pattern needs ``API:``."""
    text = fixture_text(body=json.dumps({"createdBy": written}))
    assert recorder.API_USER_ANYWHERE.search(text) is None
    leaks, _ = recorder.check(text, REAL, KEY)
    assert "an API user tag other than API:REDACTED" in leaks
    other, _ = recorder.check(text, REAL, "Wv3m-another-key")  # pragma: allowlist secret
    assert other == [], "without the key's own prefix nothing decides"


def test_a_bare_key_prefix_is_refused_as_a_possible_prefix(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Four characters alone may be a coincidence; nothing is written all the same.

    NOT RECORDED: a list composed in the shape the fiscal period lists were recorded, carrying
    the key's first four characters, which no scrubbed recording keeps (conventions §10, kind
    2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/fiscalperiod/list.json")
    route.mock(
        return_value=httpx.Response(
            200, json={"total": 1, "data": [{"notes": f"ref {KEY[:4]} only"}]}
        )
    )
    assert recorder.main(["fiscalperiod/list.json", "bare_prefix"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "fiscalperiod_list").exists()
    out = capsys.readouterr().out
    assert "possible key prefix" in out
    assert "an API user tag" not in out
    assert KEY[:4] not in out
    leaks, _ = recorder.check(fixture_text(body=json.dumps({"n": KEY[:4]})), REAL, KEY)
    assert len(leaks) == 1
    assert leaks[0].startswith("a possible key prefix: ")


def test_the_scrubbed_tag_and_other_api_words_pass(recorder: ModuleType) -> None:
    body = json.dumps({"createdBy": "API:REDACTED", "notes": "the API: see the docs; api:"})
    assert recorder.check(fixture_text(body=body), REAL, KEY) == ([], [])


TOKEN = "AbCd" * 8  # the shape of the observed order hash: 32 characters, both cases


def test_token_like_fields_become_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``hash`` (seen in ``order/read.json``) by its name, at any depth; nothing else.

    ``hashtag`` keeps its value: it is no token-like name, and as a key-like word it goes
    to review.

    NOT RECORDED: a read composed in the shape order_read was recorded, with token-like fields
    no scrubbed recording keeps (conventions §10, kind 2).
    """
    order = {
        "id": 3,
        "hash": TOKEN,
        "hashtag": "kept",
        "items": [{"id": 6, "HASH": "Zx" * 16, "name": "Bürostuhl"}],
        "fileId": None,
    }
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/order/read.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "data": order}))
    assert recorder.main(["order/read.json", "by_id", "id=3"]) == 1, "hashtag: review"
    text = (tmp_path / "tests" / "fixtures" / "order_read" / "by_id.json").read_text()
    assert TOKEN not in text
    assert "Zx" * 16 not in text
    written = json.loads(json.loads(text)["response"]["body"])["data"]
    assert (written["hash"], written["items"][0]["HASH"]) == ("REDACTED", "REDACTED")
    assert (written["hashtag"], written["items"][0]["name"], written["fileId"]) == (
        "kept",
        "Bürostuhl",
        None,
    ), "only the token-like values change"
    out = capsys.readouterr().out
    assert "response body mentions 'hash'" in out, "hashtag, not the settled hash fields"
    assert TOKEN not in out


def test_other_token_like_fields_are_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``token``, ``secret`` and ``apiKey`` were never seen; scrubbed, they need no review.

    NOT RECORDED: person_read/by_id changed in memory, its record given token-like fields, a
    form upstream was not seen to send (conventions §10, kind 4); the written form is that
    recording with them redacted.
    """
    tokens = {
        "token": "t-value",
        "secret": "s-value",  # pragma: allowlist secret
        "apiKey": "k-value",  # pragma: allowlist secret
        "api_key": None,
    }
    body = recorded_body("person_read", "by_id")
    body["data"].update(tokens)
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/person/read.json")
    route.mock(return_value=httpx.Response(200, json=body))
    assert recorder.main(["person/read.json", "tokens", "id=3"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "person_read" / "tokens.json").read_text()
    written = json.loads(json.loads(text)["response"]["body"])
    expected = recorded_body("person_read", "by_id")
    expected["data"].update(
        token="REDACTED",
        secret="REDACTED",  # pragma: allowlist secret
        apiKey="REDACTED",  # pragma: allowlist secret
        api_key=None,
    )
    assert written == expected
    out = capsys.readouterr().out
    assert "review" not in out, "a settled token-like field is no mention to review"
    assert "value" not in out.replace("REDACTED", "")


def test_personal_identifiers_become_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``ssn`` and ``iban`` by name, at any depth; scrubbed, they need no review.

    They are the documented personal identifiers (sdk-core ADR-0017).

    NOT RECORDED: a read composed in the shape person_read was recorded, carrying an ssn and an
    iban, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    person = {
        "id": 3,
        "ssn": "756.0000.0000.00",
        "iban": "CH00TEST",
        "bankAccounts": [{"iban": "CH00TEST", "type": "DEFAULT"}],
        "title": None,
    }
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/person/read.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "data": person}))
    assert recorder.main(["person/read.json", "identifiers", "id=3"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "person_read" / "identifiers.json").read_text()
    assert "756.0000" not in text
    assert "CH00TEST" not in text
    written = json.loads(json.loads(text)["response"]["body"])["data"]
    assert (written["ssn"], written["iban"], written["bankAccounts"]) == (
        "REDACTED",
        "REDACTED",
        [{"iban": "REDACTED", "type": "DEFAULT"}],
    )
    assert "review" not in capsys.readouterr().out


def test_a_locations_qr_iban_becomes_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The organisation's QR-IBAN (``location/list.json``, sdk-core ADR-0017), in its spellings.

    NOT RECORDED: a list composed in the shape location_list was recorded, carrying an IBAN,
    which no scrubbed recording keeps (conventions §10, kind 2).
    """
    location = {
        "id": 1,
        "iban": "CH00TEST",
        "qrIban": "CH00QRTEST",
        "QR_IBAN": "CH00QRTEST",
        "qr-iban": "CH00QRTEST",
        "orgName": "Muster Handel AG Demo",
    }
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/location/list.json")
    route.mock(return_value=httpx.Response(200, json={"total": 1, "data": [location]}))
    assert recorder.main(["location/list.json", "identifiers"]) == 0
    text = (tmp_path / "tests" / "fixtures" / "location_list" / "identifiers.json").read_text()
    assert "CH00" not in text
    (written,) = json.loads(json.loads(text)["response"]["body"])["data"]
    assert [written[name] for name in ("iban", "qrIban", "QR_IBAN", "qr-iban")] == ["REDACTED"] * 4
    assert written["orgName"] == "Muster Handel AG Demo"
    assert "review" not in capsys.readouterr().out


def test_every_field_ending_in_iban_becomes_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An order document's ``orgIban``, ``orgQrIban`` and ``recipientIban``, by one name rule.

    ``order/document/read.json`` sends them, only seen ``null`` in demo; the answer is
    set in memory here, not a fixture. Every name that ends in ``iban`` is rewritten.

    NOT RECORDED: a read composed in the shape order_document_read was recorded, carrying each
    IBAN, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    document = {
        "id": 3,
        "orgIban": "CH00ORGTEST",
        "orgQrIban": "CH00QRTEST",
        "recipientIban": "CH00RECIPIENT",
        "recipient": {"bank": {"payeeIban": "CH00NESTED"}},
        "bank.iban": "CH00DOTTED",
        "payee iban": "CH00SPACED",
        "orgName": "Muster Handel AG Demo",
    }
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/order/document/read.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "data": document}))
    assert recorder.main(["order/document/read.json", "ibans", "id=3"]) == 0
    path = tmp_path / "tests" / "fixtures" / "order_document_read" / "ibans.json"
    text = path.read_text()
    assert "CH00" not in text
    written = json.loads(json.loads(text)["response"]["body"])["data"]
    assert [written[name] for name in ("orgIban", "orgQrIban", "recipientIban")] == ["REDACTED"] * 3
    assert written["recipient"]["bank"]["payeeIban"] == "REDACTED"
    assert (written["bank.iban"], written["payee iban"]) == ("REDACTED", "REDACTED")
    assert written["orgName"] == "Muster Handel AG Demo"
    assert "review" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (b'{"success": true, "data": {"org\\u0049ban": "CH00ORGTEST"}}', "orgIban"),
        (
            json.dumps({"success": True, "data": {"recipientIban": ["CH00RECIPIENT"]}}).encode(),
            "recipientIban",
        ),
        (json.dumps({"success": True, "data": {"bank.iban": 7731}}).encode(), "bank.iban"),
    ],
    ids=["escaped-name", "array", "dotted-name-number"],
)
def test_a_compound_iban_the_scrub_cannot_reach_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    name: str,
) -> None:
    """A value that survives the rewrite under a name ending in ``iban`` writes nothing.

    NOT RECORDED: a read composed in the shape order_document_read was recorded, carrying an
    IBAN the scrub cannot reach, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/order/document/read.json")
    route.mock(return_value=httpx.Response(200, content=content))
    assert recorder.main(["order/document/read.json", "unreachable", "id=3"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "order_document_read").exists()
    out = capsys.readouterr().out
    assert f"a value other than null or REDACTED under {name}" in out
    assert "CH00" not in out


def test_the_recorder_and_the_tasks_share_one_identifier_rule(recorder: ModuleType) -> None:
    """``models.is_identifier_key`` decides for both, ``ssn`` whole.

    https://github.com/xippios/sdk-cashctrl/pull/21 gave the recorder's checks and the
    report drop this one predicate.

    The text given to the scrub is an input of the test, not an answer from CashCtrl.
    """
    from xippios.cashctrl import models

    assert recorder.is_identifier_key is models.is_identifier_key
    for name in ("ssn", "SSN", "iban", "qrIban", "qr-iban", "orgIban", "bank.iban", "a iban"):
        assert recorder.secret_name(name), name
    for name in ("ssnLabel", "x-ssn", "ibanCount", "publicHash", "orgName"):
        assert not recorder.secret_name(name), name
    assert recorder.scrub_token_fields('{"bank.iban": "CH00", "a iban": "CH11"}') == (
        '{"bank.iban": "REDACTED", "a iban": "REDACTED"}'
    )


def test_an_iban_inside_a_form_fields_json_value_becomes_redacted(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A person write with a bank account is recorded: its ``iban`` reads ``REDACTED``.

    ``bankAccounts`` is a form field whose value is JSON, so the raw-text scrub, which reads
    JSON, never reached the percent-encoded ``iban`` and the final check refused the write.
    The field is decoded, scrubbed and encoded again as it was sent; the other fields keep
    their bytes. The request the recorder sent carried the value; the file does not.

    NOT RECORDED: the write's answer, composed in the shape the writes were recorded answering
    (conventions §10, kind 2).
    """
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/person/create.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "insertId": 15}))
    accounts = json.dumps([{"iban": "CH00 TEST 1", "type": "DEFAULT", "notes": "Lohn & Spesen"}])
    pairs = ["company=xippios-live AG", f"bankAccounts={accounts}", "notes=a&b=c"]
    assert recorder.main(["person/create.json", "ok", "--method", "POST", *pairs]) == 0
    assert b"CH00+TEST+1" in route.calls.last.request.content, "upstream receives the value"
    text = (tmp_path / "tests" / "fixtures" / "person_create" / "ok.json").read_text()
    assert "CH00" not in text
    redacted = json.dumps([{"iban": "REDACTED", "type": "DEFAULT", "notes": "Lohn & Spesen"}])
    assert json.loads(text)["request"]["body"] == urlencode(
        {"company": "xippios-live AG", "bankAccounts": redacted, "notes": "a&b=c"}
    )
    assert "review" not in capsys.readouterr().out


def test_the_form_scrub_rewrites_identifiers_inside_json_values_alone(
    recorder: ModuleType,
) -> None:
    """Each JSON value is scrubbed as a JSON body is, its key in any case and at any depth.

    A field that is no JSON, or JSON without an identifier, keeps its bytes as sent, its
    percent escapes too; every value replaced is noted for core's search of the fixture.
    Each form body here is an input of the test, not an answer from CashCtrl.
    """
    nested = json.dumps({"bank": [{"IBAN": "CH11"}, {"qrIban": "CH22", "bic": "POFICHBEXXX"}]})
    plain = '[{"type":"MAIN","city":"Zürich"}]'
    body = (
        "company=xippios-live+AG&addresses="
        + urlencode({"": plain})[1:]
        + "&bankAccounts="
        + urlencode({"": nested})[1:]
        + "&recipientIban=CH33&notes=%5Bnot+json"
    )
    replaced: list[str] = []
    scrubbed = recorder.scrub_form_json(body, replaced)
    expected = json.dumps(
        {"bank": [{"IBAN": "REDACTED"}, {"qrIban": "REDACTED", "bic": "POFICHBEXXX"}]}
    )
    assert scrubbed == body.replace(urlencode({"": nested})[1:], urlencode({"": expected})[1:])
    assert {"CH11", "CH22"} <= set(replaced)
    assert "CH33" in scrubbed, "a plain field is the final check's to refuse, not rewritten"
    assert recorder.scrub_form_json("ids=52", []) == "ids=52"
    assert recorder.scrub_form_json("", []) == ""


def test_an_identifier_the_form_scrub_cannot_reach_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A number under ``iban`` in a JSON value is no text the scrub rewrites: nothing is written.

    NOT RECORDED: the write's answer, composed in the shape the writes were recorded answering
    (conventions §10, kind 2).
    """
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/person/create.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "insertId": 15}))
    accounts = json.dumps([{"iban": 7731, "type": "DEFAULT"}])
    pairs = ["company=xippios-live AG", f"bankAccounts={accounts}"]
    assert recorder.main(["person/create.json", "ok", "--method", "POST", *pairs]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "person_create").exists()
    out = capsys.readouterr().out
    assert "a value other than null or REDACTED under iban" in out
    assert "7731" not in out


def test_a_write_that_sends_an_identifier_as_a_field_is_not_recorded(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The form body is checked field by field: an identifier as a field writes nothing.

    NOT RECORDED: the write's answer, composed in the shape the writes were recorded answering
    (conventions §10, kind 2).
    """
    route = respx_mock.post(f"https://{REAL}.cashctrl.com/api/v1/person/create.json")
    route.mock(return_value=httpx.Response(200, json={"success": True, "insertId": 15}))
    pairs = ["company=xippios-live AG", "recipientIban=CH00TEST"]
    assert recorder.main(["person/create.json", "ok", "--method", "POST", *pairs]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "person_create").exists()
    assert "under recipientIban" in capsys.readouterr().out


ESCAPED_40 = "Xy" * 20  # 40 characters, longer than the observed hash


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (
            ('{"success": true, "data": {"h\\u0061sh": "' + ESCAPED_40 + '"}}').encode(),
            "hash",
        ),
        (json.dumps({"success": True, "data": {"hash": [TOKEN, "Zx" * 16]}}).encode(), "hash"),
        (json.dumps({"success": True, "data": {"token": {"value": TOKEN}}}).encode(), "token"),
        (json.dumps({"success": True, "data": {"Secret": 7731}}).encode(), "Secret"),
    ],
    ids=["escaped-name-40-characters", "array-under-hash", "object-under-token", "number"],
)
def test_a_value_the_scrub_cannot_reach_is_never_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    name: str,
) -> None:
    """The raw-text scrub takes text values under the plain name; the check refuses the rest.

    An escaped field name hides ``hash`` from the scrub, and an array, an object or a
    number is no text to replace: anything but ``null`` or ``REDACTED`` writes nothing.

    NOT RECORDED: a read composed in the shape order_read was recorded, carrying a value the
    scrub cannot reach, which no scrubbed recording keeps (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/order/read.json")
    route.mock(return_value=httpx.Response(200, content=content))
    assert recorder.main(["order/read.json", "unreachable"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "order_read").exists()
    out = capsys.readouterr().out
    assert f"a value other than null or REDACTED under {name}" in out
    for hidden in (ESCAPED_40, TOKEN, "Zx" * 16, "7731"):
        assert hidden not in out


def test_a_compound_name_goes_to_review(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``publicHash`` is not a token-like name to scrub, but ``hash`` is key-like: review.

    NOT RECORDED: a read composed in the shape order_read was recorded, with a compound key-like
    name (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{REAL}.cashctrl.com/api/v1/order/read.json")
    route.mock(
        return_value=httpx.Response(200, json={"success": True, "data": {"publicHash": TOKEN}})
    )
    assert recorder.main(["order/read.json", "compound"]) == 1
    assert (tmp_path / "tests" / "fixtures" / "order_read" / "compound.json").exists()
    out = capsys.readouterr().out
    assert "review" in out
    assert "response body mentions 'hash'" in out
    assert TOKEN not in out


@pytest.mark.parametrize(
    ("body", "refused"),
    [
        ({"hash": TOKEN}, True),
        ({"data": [{"Token": TOKEN}]}, True),
        ({"hash": TOKEN.lower()}, True),
        ({"hash": TOKEN[:31]}, True),
        ({"hash": ""}, True),
        ({"hash": "redacted"}, True),
        ({"apiKey": 1}, True),
        ({"hash": ["REDACTED"]}, True),
        ({"token": {}}, True),
        ({"ssn": "756.0000.0000.00"}, True),
        ({"data": {"bankAccounts": [{"IBAN": "CH00TEST"}]}}, True),
        ({"data": [{"qrIban": "CH00TEST"}]}, True),
        ({"QR_IBAN": "CH00TEST"}, True),
        ({"orgIban": "CH00TEST"}, True),
        ({"bank.iban": "CH00TEST"}, True),
        ({"data": {"recipientIban": 7731}}, True),
        ({"hash": "REDACTED"}, False),
        ({"hash": None}, False),
        ({"ssn": None, "iban": "REDACTED"}, False),
        ({"qrIban": None, "qr-iban": "REDACTED"}, False),
        ({"orgQrIban": None, "recipientIban": "REDACTED"}, False),
        ({"ibanLabel": "CH00TEST"}, False),
        ({"hashtag": TOKEN}, False),
        ({"publicHash": TOKEN}, False),
    ],
    ids=[
        "hash",
        "nested-token",
        "one-case",
        "31-characters",
        "empty",
        "lower-case-marker",
        "number",
        "array",
        "object",
        "ssn",
        "nested-iban",
        "qr-iban",
        "qr-iban-snake-upper",
        "org-iban",
        "dotted-iban",
        "recipient-iban-number",
        "scrubbed",
        "null",
        "identifiers-settled",
        "qr-iban-settled",
        "compound-ibans-settled",
        "iban-not-last",
        "other-name",
        "compound-name",
    ],
)
def test_the_check_refuses_anything_but_null_or_redacted_under_a_token_like_name(
    recorder: ModuleType, body: dict[str, Any], refused: bool
) -> None:
    leaks, _ = recorder.check(fixture_text(body=json.dumps(body)), REAL, KEY)
    marker = "a value other than null or REDACTED under "
    assert any(leak.startswith(marker) for leak in leaks) is refused
    assert all(TOKEN not in leak and TOKEN.lower() not in leak for leak in leaks)


def test_a_settled_token_like_field_needs_no_review(recorder: ModuleType) -> None:
    body = json.dumps({"hash": "REDACTED", "Token": None, "notes": "no key-like word"})
    assert recorder.check(fixture_text(body=body), REAL, KEY) == ([], [])
    _, suspicions = recorder.check(fixture_text(body=json.dumps({"publicHash": "x"})), REAL, KEY)
    assert suspicions == ["response body mentions 'hash'"]


def test_every_committed_fixture_passes_the_final_check(recorder: ModuleType) -> None:
    """The recorded fixtures hold no tag, address or credential the check would refuse."""
    fixtures = sorted((Path(__file__).parent / "fixtures").glob("*/*.json"))
    assert len(fixtures) == 110
    for path in fixtures:
        assert recorder.check(path.read_text(encoding="utf-8"), "demo", "") == ([], []), path.name


# The recorder's own step: the host, the encoded forms, the JSON-decoded verify
# (sdk-core ADR-0042, decision 3).

HOST = f"{REAL}.cashctrl.com"
ENCODED_KEY = "".join(f"%{ord(char):02X}" for char in KEY)
"""The key with every character percent-encoded: no plain form for core to find."""


def step(recorder: ModuleType, url: str, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {"subdomain": REAL}
    arguments.update(overrides)
    return recorder.TenantScrub(httpx.URL(url), **arguments)


def test_the_placeholder_host_leaves_no_trace_of_the_organisation(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """In the URL, the headers and the bodies: any case, percent-encoded, ``\\/`` escaped.

    NOT RECORDED: journal_create/ok changed in memory, its headers and body given the host in
    each form, a form no scrubbed recording keeps (conventions §10, kind 4); the written form is
    that recording with the rewrite applied.
    """
    route = respx_mock.post(f"https://{HOST}/api/v1/journal/create.json")
    route.mock(
        return_value=httpx.Response(
            200,
            headers={
                "Location": f"https://{HOST}/next",
                "Content-Location": f"https://{HOST.upper()}/x",
                "Link": f"<https://{HOST}/a>; rel=next",
            },
            content=(
                recorded_text("journal_create", "ok").removesuffix("}")
                + f', "self": "https://{HOST}/api/v1/x",'
                f' "escaped": "https:\\/\\/{HOST}\\/y",'
                f' "encoded": "https%3A%2F%2F{REAL}%2ecashctrl%2Ecom%2Fz"}}'
            ).encode(),
        )
    )
    pairs = ["title=xippios-live fixture", f"notes=see https://{HOST.title()}/hook"]
    assert recorder.main(["journal/create.json", "ok", "--method", "POST", *pairs]) == 0
    text = (tmp_path / "tests" / "fixtures" / "journal_create" / "ok.json").read_text()
    assert REAL not in text.lower()
    fixture = json.loads(text)
    assert fixture["request"]["url"] == "https://demo.cashctrl.com/api/v1/journal/create.json"
    assert "notes=see+https%3A%2F%2Fdemo.cashctrl.com%2Fhook" in fixture["request"]["body"]
    headers = dict(map(tuple, fixture["response"]["headers"]))
    assert headers["location"] == "https://demo.cashctrl.com/next"
    assert headers["content-location"] == "https://demo.cashctrl.com/x"
    assert headers["link"] == "<https://demo.cashctrl.com/a>; rel=next"
    assert json.loads(fixture["response"]["body"]) == {
        **recorded_body("journal_create", "ok"),
        "self": "https://demo.cashctrl.com/api/v1/x",
        "escaped": "https://demo.cashctrl.com/y",
        "encoded": "https%3A%2F%2Fdemo.cashctrl.com%2Fz",
    }
    assert REAL not in capsys.readouterr().out


def mount_recording(router: respx.MockRouter, path: Path) -> respx.Route:
    """Answer the recording at ``path``, on its method, host and path, with its answer.

    Core's public ``load_fixture`` and ``response_from_fixture`` read it, for a file outside
    ``tests/fixtures``, which the plugin's ``replay_fixture`` reads alone; the query is not
    matched, since a recording's may be scrubbed.
    """
    recorded = load_fixture(path)
    url = httpx.URL(recorded.request.url).copy_with(query=None)
    return router.route(method=recorded.request.method, url=str(url)).mock(
        side_effect=lambda _: response_from_fixture(recorded)
    )


def test_a_recorded_fixture_replays_on_the_placeholder_host(
    recorder: ModuleType, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    """Recorded from the organisation's host, replayed on ``demo.cashctrl.com``.

    NOT RECORDED: account_list/only_active_finanz changed in memory, its first account given a
    link to the organisation's host, a form no scrubbed recording keeps (conventions §10, kind
    4); the replayed rows are that recording on the placeholder host.
    """
    body = recorded_body("account_list", "only_active_finanz")
    body["data"][0]["link"] = f"https://{HOST}/a/1"
    respx_mock.get(f"https://{HOST}/api/v1/account/list.json").respond(200, json=body)
    assert recorder.main(["account/list.json", "one"]) == 0
    written = tmp_path / "tests" / "fixtures" / "account_list" / "one.json"
    assert not {"truncated", "original_bytes", "original_count", "sha256"} & set(
        json.loads(written.read_text())["response"]
    ), "no cut markers on a fixture that was not cut, as core writes one"
    respx_mock.routes.clear()
    route = mount_recording(respx_mock, written)
    config = ClientConfig(
        source="cashctrl", version="1", base_url="https://demo.cashctrl.com/api/v1"
    )
    rows = recorder.sync(AsyncClient(config).get_answer)("/account/list.json").payload
    expected = recorded_body("account_list", "only_active_finanz")
    expected["data"][0]["link"] = "https://demo.cashctrl.com/a/1"
    assert rows == expected
    assert route.call_count == 1


def test_a_percent_encoded_key_is_redacted_and_goes_to_review(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Core's scrub redacts the key percent-encoded too, and the answer goes to review.

    NOT RECORDED: account_list/only_active_finanz changed in memory, its first account given a
    link and the answer an X-Echo header that carry the key percent-encoded, a form upstream was
    not seen to send (conventions §10, kind 4); the written form is that recording with the
    rewrite applied.
    """
    route = respx_mock.get(f"https://{HOST}/api/v1/account/list.json")
    route.mock(
        return_value=httpx.Response(
            200,
            json=with_next(f"https://x.example/?k={ENCODED_KEY}"),
            headers={"X-Echo": ENCODED_KEY.lower()},
        )
    )
    assert recorder.main(["account/list.json", "encoded"]) == 1, "review"
    text = (tmp_path / "tests" / "fixtures" / "account_list" / "encoded.json").read_text()
    assert ENCODED_KEY not in text
    assert ENCODED_KEY.lower() not in text
    fixture = json.loads(text)
    assert json.loads(fixture["response"]["body"]) == with_next(f"https://x.example/?k={REDACTED}")
    assert ["x-echo", REDACTED] in fixture["response"]["headers"]
    out = capsys.readouterr().out
    assert "the response carried the value of CASHCTRL_DEMO_API_KEY" in out
    assert KEY not in out


def test_secrets_are_redacted_plain_and_percent_encoded(recorder: ModuleType) -> None:
    """Core's scrub takes every form of a secret, so the step, given none, adds nothing.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    secret = "s3cr3t value/x+y"  # pragma: allowlist secret
    request = httpx.Request(
        "POST",
        f"https://{HOST}/api/v1/s3cr3t%20value%2Fx+y",
        params={"q": secret},
        data={"note": secret},
    )
    response = httpx.Response(
        200,
        headers={"X-Org": secret, "Location": f"https://{HOST}/x?q=s3cr3t%20value%2fx%2by"},
        content=(
            b'{"plain": "s3cr3t value/x+y", "encoded": "s3cr3t%20value%2Fx%2By",'
            b' "form": "s3cr3t+value%2Fx%2By", "escaped": "s3cr3t value\\/x+y"}'
        ),
        request=request,
    )
    core = fixture_from_response(response, scrub=Scrub(secrets=[secret]))
    fixture, replaced = step(recorder, str(request.url)).apply(core)
    assert replaced == [HOST], "the host it replaced, never a secret, which is core's"
    assert "s3cr3t" not in fixture.model_dump_json()
    assert fixture.request.url == f"https://demo.cashctrl.com/api/v1/{REDACTED}?q={REDACTED}"
    assert fixture.request.body == f"note={REDACTED}"
    headers = dict(fixture.response.headers)
    assert headers["x-org"] == REDACTED
    assert headers["location"] == f"https://demo.cashctrl.com/x?q={REDACTED}"
    assert json.loads(fixture.response.body) == dict.fromkeys(
        ("plain", "encoded", "form", "escaped"), REDACTED
    )


def test_the_host_then_the_secrets_then_the_rewrite(recorder: ModuleType) -> None:
    """The rewrite sees the URL, the header values and both bodies after the host and keys.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    seen: list[str] = []

    def spy(text: str, replaced: list[str]) -> str:
        seen.append(text)
        return text.replace("signed", "neutral")

    request = httpx.Request("POST", f"https://{HOST}/api/v1/x.json?u=signed", data={"k": KEY})
    response = httpx.Response(
        200,
        headers={"Location": f"https://{HOST}/signed"},
        content=f'{{"home": "https://{HOST}/", "k": "{ENCODED_KEY}"}}'.encode(),
        request=request,
    )
    core = fixture_from_response(response, scrub=recorder.scrub(KEY))
    fixture, _ = step(recorder, str(request.url), text_rewrite=spy).apply(core)
    assert fixture.request.url == "https://demo.cashctrl.com/api/v1/x.json?u=neutral"
    assert fixture.request.body == f"k={REDACTED}"
    assert dict(fixture.response.headers)["location"] == "https://demo.cashctrl.com/neutral"
    assert json.loads(fixture.response.body) == {
        "home": "https://demo.cashctrl.com/",
        "k": REDACTED,
    }
    assert seen, "the rewrite ran"
    assert all(REAL not in text and KEY not in text and ENCODED_KEY not in text for text in seen)
    assert "https://demo.cashctrl.com/api/v1/x.json?u=signed" in seen, "the URL, host set first"


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (
            b'{"total": 1, "data": [{"link": "https://\\u0072ealsub.cashctrl.com/x"}]}',
            "the demo organisation's host",
        ),
        (
            b'{"total": 1, "data": [{"name": "\\u0072ealsub ltd"}]}',
            "the value of CASHCTRL_DEMO_SUBDOMAIN",
        ),
        (
            b'{"total": 1, "data": [{"name": "%72ealsub ltd"}]}',
            "the value of CASHCTRL_DEMO_SUBDOMAIN",
        ),
        (
            b'{"total": 1, "data": [{"name": "%52EALSUB ltd"}]}',
            "the value of CASHCTRL_DEMO_SUBDOMAIN",
        ),
    ],
    ids=["host-escaped", "subdomain-escaped", "subdomain-percent-encoded", "upper-case"],
)
def test_the_verify_finds_what_the_scrub_cannot_see(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    kind: str,
) -> None:
    """Behind a JSON escape or percent-encoded, the host and the subdomain are refused.

    NOT RECORDED: a list composed in the shape the account lists were recorded, carrying the
    host or the subdomain in a form the scrub cannot see, which no scrubbed recording keeps
    (conventions §10, kind 2).
    """
    route = respx_mock.get(f"https://{HOST}/api/v1/account/list.json")
    route.mock(return_value=httpx.Response(200, content=content))
    assert recorder.main(["account/list.json", "hidden"]) == 1
    assert not (tmp_path / "tests" / "fixtures" / "account_list").exists()
    out = capsys.readouterr().out
    assert out == (
        f"not written tests/fixtures/account_list/hidden.json: the scrubbed fixture still "
        f"holds {kind} in the response body; nothing is written\n"
    )
    assert REAL not in out.lower()


def test_the_verify_names_the_header_a_rewrite_put_a_secret_back_into(
    recorder: ModuleType,
) -> None:
    """The answer is an input of the test, not an answer from CashCtrl."""
    request = httpx.Request("GET", f"https://{HOST}/api/v1/x.json")
    response = httpx.Response(200, headers={"Location": "/next"}, content=b"", request=request)
    scrub_step = step(
        recorder,
        str(request.url),
        text_rewrite=lambda text, replaced: f"{text} {KEY}" if text == "/next" else text,
    )
    with pytest.raises(
        ValueError, match=r"secret value in the response header 'location'; "
    ) as info:
        fixture_from_response(response, scrub=recorder.scrub(KEY), rewrite=scrub_step.apply)
    assert KEY not in str(info.value)


def test_the_verify_passes_a_clean_fixture(recorder: ModuleType) -> None:
    """``REDACTED`` and the placeholder are masked first: a secret inside them never counts.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    request = httpx.Request("GET", f"https://{HOST}/api/v1/x?next=https://{HOST}/y")
    response = httpx.Response(
        200,
        headers={"Location": f"https://{HOST}/next"},
        content=f'{{"name": "Caf\\u00e9 ACT", "home": "https://{HOST}/"}}'.encode(),
        request=request,
    )
    core = fixture_from_response(response, scrub=Scrub(secrets=["ACT"]))
    fixture: Fixture
    fixture, _ = step(recorder, str(request.url), subdomain="demo").apply(core)
    assert json.loads(fixture.response.body) == {
        "name": f"Caf\u00e9 {REDACTED}",
        "home": "https://demo.cashctrl.com/",
    }
    assert dict(fixture.response.headers)["location"] == "https://demo.cashctrl.com/next"


IDNA_SUBDOMAIN = "bücher"
"""An invented subdomain outside ASCII, whose host has an IDNA form beside it."""
IDNA_HOST = f"{IDNA_SUBDOMAIN}.cashctrl.com"


@pytest.mark.parametrize(
    ("host", "subdomain", "replaced"),
    [
        (HOST, REAL, [HOST]),
        (IDNA_HOST, IDNA_SUBDOMAIN, sorted([IDNA_HOST, "xn--bcher-kva.cashctrl.com"])),
    ],
    ids=["ascii", "idna"],
)
def test_the_step_returns_the_host_it_replaced(
    recorder: ModuleType, host: str, subdomain: str, replaced: list[str]
) -> None:
    """The step returns the host in each form it was given, the values core then searches for.

    Conventions §10: the rewrite step returns the fixture "with the values it replaced", and
    core refuses a fixture in which one of them still stands as given.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    request = httpx.Request("GET", f"https://{host}/api/v1/x.json")
    response = httpx.Response(
        200, content=f'{{"home": "https://{host}/"}}'.encode(), request=request
    )
    core = fixture_from_response(response, scrub=recorder.scrub(KEY))
    fixture, returned = step(recorder, str(request.url), subdomain=subdomain).apply(core)
    assert sorted(returned) == replaced
    assert json.loads(fixture.response.body) == {"home": "https://demo.cashctrl.com/"}
    assert fixture.request.url == "https://demo.cashctrl.com/api/v1/x.json"


def test_core_refuses_a_fixture_that_still_holds_the_host_the_step_replaced(
    recorder: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Core's check after the step searches for the host the step returned (conventions §10).

    The step's own verify would refuse the host first, so it is set aside here, and the text
    hook puts the host back into a header value after the step replaced it: core's check alone
    refuses the fixture, naming the header and never the host.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    request = httpx.Request("GET", f"https://{HOST}/api/v1/x.json")
    response = httpx.Response(200, headers={"Location": "/next"}, content=b"", request=request)
    scrub_step = step(
        recorder,
        str(request.url),
        text_rewrite=lambda text, replaced: f"https://{HOST}{text}" if text == "/next" else text,
    )
    monkeypatch.setattr(scrub_step, "verify", lambda fixture: None)
    with pytest.raises(
        ValueError,
        match=r"^the rewritten fixture still holds a value the rewrite step replaced, "
        r"in the response header 'location'; nothing is written$",
    ) as info:
        fixture_from_response(response, scrub=recorder.scrub(KEY), rewrite=scrub_step.apply)
    assert REAL not in str(info.value)


ADDRESS = "anna@example.org"
"""An invented e-mail address."""
TAG = "API:Wxyz"
"""An invented API user tag, no key's prefix."""
TOKEN_VALUE = "k3y-l1ke-t0ken"  # pragma: allowlist secret
"""An invented value of a token-like field."""


def test_the_step_returns_what_its_text_hook_replaced(recorder: ModuleType) -> None:
    """Every value ``scrub_text`` replaced is returned, as it stood, beside the host.

    The address plain and percent-encoded, the tag in a body and a header and the token-like
    field's value, but no value that reads as a placeholder the recorder writes: the
    placeholder address, the scrubbed tag and ``REDACTED``, nor a token-like field's value that
    an earlier scrub made the placeholder address, which core would then find in every place
    that rightly holds it.

    The answer is an input of the test, not an answer from CashCtrl.
    """
    encoded = ADDRESS.replace("@", "%40")
    request = httpx.Request("GET", f"https://{HOST}/api/v1/x.json?mail={encoded}")
    body = {
        "createdBy": TAG,
        "hash": TOKEN_VALUE,
        "email": ADDRESS,
        "other": "user@example.com",
        "lastUpdatedBy": "API:REDACTED",
        "token": REDACTED,
        "secret": "bob@example.org",  # pragma: allowlist secret (an invented address)
    }
    response = httpx.Response(
        200, headers={"X-Owner": TAG}, content=json.dumps(body).encode(), request=request
    )
    core = fixture_from_response(response, scrub=recorder.scrub(KEY))
    scrub_step = step(recorder, str(request.url), text_rewrite=recorder.scrub_text)
    fixture, returned = scrub_step.apply(core)
    assert HOST in returned
    assert {encoded, ADDRESS, TAG, TOKEN_VALUE, "bob@example.org"} <= set(returned)
    assert not {"user@example.com", "user%40example.com", "API:REDACTED", REDACTED} & set(returned)
    assert len(returned) == len(set(returned)), "each value once"
    written = fixture.model_dump_json()
    assert [value for value in (ADDRESS, encoded, TAG, TOKEN_VALUE) if value in written] == []


def test_core_refuses_an_address_the_hook_replaced_that_stands_behind_an_escape(
    recorder: ModuleType,
) -> None:
    """Core's check finds a value the hook replaced where the hook could not reach it.

    The address stands plain, which the hook replaces, and behind a JSON escape, which the
    raw-text hook cannot see: core's search of the body's decoded strings finds it and refuses
    the fixture, naming the place and never the address (conventions §10).

    The answer is an input of the test, not an answer from CashCtrl.
    """
    request = httpx.Request("GET", f"https://{HOST}/api/v1/x.json")
    content = b'{"email": "anna@example.org", "notes": "anna\\u0040example.org"}'
    response = httpx.Response(200, content=content, request=request)
    scrub_step = step(recorder, str(request.url), text_rewrite=recorder.scrub_text)
    with pytest.raises(
        ValueError,
        match=r"^the rewritten fixture still holds a value the rewrite step replaced, "
        r"in the response body, a decoded JSON string; nothing is written$",
    ) as info:
        fixture_from_response(response, scrub=recorder.scrub(KEY), rewrite=scrub_step.apply)
    assert "example.org" not in str(info.value)


@pytest.mark.parametrize(
    ("url", "overrides", "match"),
    [
        ("https://demo.cashctrl.com/v1/x", {}, "^the replay host is the request's own host"),
        ("https://DEMO.cashctrl.com/v1/x", {}, "^the replay host is the request's own host"),
        (f"https://{HOST}/v1/x", {"host": "demo.cashctrl.com:8443"}, "plain host name"),
    ],
    ids=["own-host", "own-host-upper-case", "not-a-host-name"],
)
def test_the_step_refuses_what_would_write_a_value(
    recorder: ModuleType, url: str, overrides: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match) as info:
        step(recorder, url, **overrides)
    assert REAL not in str(info.value)
    assert "CashCtrl" not in str(info.value)


def test_an_own_host_refusal_is_printed_and_nothing_written(
    recorder: ModuleType,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A demo subdomain that is the placeholder's would be written as it is: refused.

    NOT RECORDED as sent: account_list/only_active_finanz, replayed for the recorder's request
    without its query, within the one operation, in a test that asserts only what the recorder
    does before any write (conventions §10, kind 3).
    """
    monkeypatch.setenv(TENANTS.var(DEMO, "SUBDOMAIN"), "DEMO")
    mount_recording(respx_mock, FIXTURES / "account_list" / "only_active_finanz.json")
    assert recorder.main(["account/list.json", "own_host"]) == 1
    assert not (tmp_path / "tests" / "fixtures").exists()
    assert capsys.readouterr().out.startswith(
        "not written tests/fixtures/account_list/own_host.json: the replay host is the "
        "request's own host"
    )
