"""The organisation registry for CashCtrl: one configured ``AsyncClient`` per organisation.

CashCtrl serves every organisation from its own subdomain, and an API user belongs to
exactly one organisation (``docs/upstream/introduction.md``, ``authentication.md``). So
there is no single client here: every task takes ``org``, the name of an organisation
declared in the environment, and ``client_for(org)`` returns that organisation's own
client, with its own base URL, its own key, its own token bucket and no shared cache.

The registry is core's ``Tenants`` (``xippios.core.tenants``, sdk-core ADR-0042, decision 1),
``TENANTS`` below, whose ``param`` declares ``org`` as the parameter that names an organisation; the
environment is the contract (conventions §7):

- ``CASHCTRL_ORGS``: comma-separated names matching ``^[a-z0-9_]+$``, e.g. ``acme,acme_test``;
- per name, ``CASHCTRL_<NAME>_SUBDOMAIN`` and ``CASHCTRL_<NAME>_API_KEY``, the name
  upper-cased (``CASHCTRL_ACME_TEST_SUBDOMAIN``); ``TENANTS.var(name, field)`` names them;
- the reserved organisation ``demo`` is never listed in ``CASHCTRL_ORGS``: it exists when
  both ``CASHCTRL_DEMO_SUBDOMAIN`` and ``CASHCTRL_DEMO_API_KEY`` are set. Fixtures, live
  tests and the fixture recorder use ``demo`` and nothing else.

``TENANTS.names()`` lists the declared organisations, ``TENANTS.require(org)`` refuses an
undeclared one with ``InvalidRequestError`` (the caller's mistake), and a malformed list
or a missing or malformed subdomain is a ``ConfigError`` naming the variable, never its
value (the operator's). Isolation is by configuration: a deployment reaches exactly the
organisations its environment declares, and a deployment that does not set the demo pair
has no ``demo``. Nothing here spans organisations: ``TENANTS.names()`` returns names
only, never values.
"""

import logging
import re
from typing import Any

import httpx
from xippios.core import (
    BODY_LIMIT,
    AsyncClient,
    ClientConfig,
    ConfigError,
    EnvVar,
    InvalidRequestError,
    KeyAuth,
    NotFoundError,
    RateLimit,
    Tenants,
    UpstreamError,
    XippiosError,
    error_from_response,
    request_description,
)

from xippios.cashctrl._version import __version__
from xippios.cashctrl.errors import FieldError, RequestRejected

__all__ = [
    "BASE_URL_TEMPLATE",
    "DEMO",
    "ENV_VARS",
    "NEUTRAL_HOST",
    "RATE_LIMIT",
    "SOURCE",
    "TENANTS",
    "check_org",
    "check_subdomain",
    "classify",
    "client_for",
    "nothing_written",
    "refused",
]

SOURCE = "cashctrl"
ENV_VARS: tuple[EnvVar, ...] = (
    EnvVar("CASHCTRL_ORGS", secret=False, required=False),
    EnvVar("CASHCTRL_<NAME>_API_KEY", secret=True, required=True),
    EnvVar("CASHCTRL_<NAME>_SUBDOMAIN", secret=True, required=True),
)
"""The variables the package reads, for a host (conventions §7; sdk-core ADR-0026, amendment
2026-11-18, point c).

``CASHCTRL_ORGS`` lists the organisations and is not needed for the reserved ``demo``,
which its own ``CASHCTRL_DEMO_SUBDOMAIN`` and ``CASHCTRL_DEMO_API_KEY`` declare; every
declared organisation needs its key and its subdomain, and the subdomain is kept as a key
is, never in a file, a log line or a report. An ``EnvVar`` reads nothing.
"""
BASE_URL_TEMPLATE = "https://{subdomain}.cashctrl.com/api/v1"
"""Base URL of one organisation; ``subdomain`` is the organisation's (introduction.md)."""
# A self-imposed pace: upstream documents no per-second or per-minute limit (sdk-core ADR-0033,
# decision 1).
RATE_LIMIT = RateLimit(per_minute=60, burst=1)
"""Per organisation and self-imposed: upstream documents only a 429 and "add delays".

One request at a time, then one a second: CashCtrl documents no burst either. A 429's
``retry_after`` comes from ``Retry-After`` when upstream sends it: CashCtrl documents no
fallback. Every response carries ``x-cashctrl-requests-left`` (299, a 401 included,
``docs/upstream/OBSERVED.md``); its window and scope are not documented, so nothing here
reads it, and no ``QuotaPolicy`` is installed (sdk-core ADR-0037, decision 2): with no
documented window, its default of an hour would turn one 429 without ``Retry-After`` into
an hour of refusals.
"""
DEMO = "demo"
"""The reserved organisation, declared by its own two variables and never listed."""


NOTHING_SENT = "Nothing was sent."
"""What a refusal before any request says was sent (conventions §5)."""


def refused(problem: str, *, sent: str = NOTHING_SENT) -> InvalidRequestError:
    """The package's refusal of a call as given: its first problem, then what was sent.

    A refusal names the first problem it finds and stops, and says what was sent
    (conventions §5; sdk-core ADR-0061, decision 7): ``Nothing was sent.`` before any
    request; once a write has read the record it would change, ``nothing_written``; once
    a report's task has read the report tree, that only the tree was read, or the fiscal
    periods and the tree where it was given a ``fiscal_period``; once
    ``download_annual_report`` has read the fiscal periods after the tree, that only the
    tree and the fiscal periods were read; and once any other task has read the fiscal
    periods alone, to refuse a period they lack, that only they were read. Every refusal
    the package makes itself is built here.

    Args:
        problem: The first problem, naming the argument or the record, without a final
            stop, e.g. ``"dir must be ASC or DESC, not 'up'"``.
        sent: The sentence that says what was sent, e.g. ``nothing_written("order")``.
    """
    return InvalidRequestError(f"{problem}. {sent}", source=SOURCE)


def nothing_written(record: str) -> str:
    """What a write's refusal after its read says was sent: ``record`` read, nothing written.

    Example: ``nothing_written("order")`` is ``"The order was read and nothing was written."``.
    """
    return f"The {record} was read and nothing was written."


_SUBDOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def check_subdomain(value: str) -> str:
    """The subdomain in ``value``, lower-cased, when it is one DNS label.

    The label before ``.cashctrl.com``: letters, digits and inner hyphens, at most 63
    characters. CashCtrl's hosts are lower-case, so the value is lower-cased first, as
    the upstream would read it (sdk-core ADR-0036, decision 1).

    Raises:
        ValueError: ``value`` is not one label; the message never quotes it, and
            ``_subdomain``'s ``ConfigError`` names the variable instead.
    """
    subdomain = value.lower()
    if not _SUBDOMAIN.fullmatch(subdomain):
        raise ValueError("not one DNS label")
    return subdomain


TENANTS = Tenants(
    SOURCE,
    list_var="CASHCTRL_ORGS",
    param="org",
    fields=("SUBDOMAIN", "API_KEY"),
    reserved=(DEMO,),
    noun="organisation",
)
"""CashCtrl's organisations, declared in the environment (sdk-core ADR-0036, decision 1)."""

_SUBDOMAIN_HINT = "set the subdomain alone, one DNS label: acme for acme.cashctrl.com"


def _subdomain(org: str) -> str:
    """Organisation ``org``'s subdomain, checked: ``check_subdomain`` of its variable's value.

    Core reads the variable and checks no value (sdk-core ADR-0036), so the package checks
    the one it knows the shape of, here, for ``_build`` and ``check_org`` alike.

    Raises:
        ConfigError: ``CASHCTRL_<NAME>_SUBDOMAIN`` is not set or holds no subdomain; the
            message names the variable and the expected form, never the value.
    """
    value = TENANTS.field(org, "SUBDOMAIN")
    try:
        return check_subdomain(value)
    except ValueError:
        pass
    # Raised outside the handler, so the check's error is neither its cause nor its context.
    variable = TENANTS.var(org, "SUBDOMAIN")
    message = f"{variable} does not hold a valid SUBDOMAIN for organisation {org!r}"
    raise ConfigError(f"{message}; {_SUBDOMAIN_HINT}", source=SOURCE)


def check_org(org: str) -> None:
    """Check a declared organisation's subdomain and key at a bound server's startup.

    Core's ``main`` calls it after ``TENANTS.require(org)``, before the server bound to
    ``org`` is built, so a missing or malformed subdomain, or a key that is not set, stops
    the server at startup, exit status 2, rather than refusing each call with the same
    ``ConfigError`` (https://github.com/xippios/sdk-cashctrl/issues/114). It reads the
    subdomain as ``client_for(org)`` would, and of the key only whether it is set, as the
    template's ``check_org`` does: the client reads the key itself on its first request.

    Raises:
        ConfigError: ``CASHCTRL_<NAME>_SUBDOMAIN`` is not set or holds no valid subdomain,
            or ``CASHCTRL_<NAME>_API_KEY`` is not set; the message names the variable,
            never its value.
    """
    _subdomain(org)
    TENANTS.field(org, "API_KEY")


NEUTRAL_HOST = "cashctrl.com"
"""The host a quoted error body and a log record name instead of an organisation's own.

See ``_without_tenant_host`` and ``_NeutralHost``.
"""

_ALNUM = r"[^\W_]"
"""A letter or a digit, in any script: ``\\w`` without the underscore."""
_LABEL = rf"{_ALNUM}(?:{_ALNUM}|-)*+(?<!-)"
"""A label, letters, digits and hyphens that end in a letter or a digit, taken whole."""
_HOST_UNDER_CASHCTRL = re.compile(
    rf"(?<!{_ALNUM})(?<!-)(?P<lead>-*+)(?:"
    rf"(?P<host>(?:{_LABEL}\.)+cashctrl\.com(?!{_ALNUM}))"
    rf"|(?:{_LABEL}\.)++"
    rf"|(?:{_ALNUM}|-)++)",
    re.IGNORECASE,
)
"""Any host under ``cashctrl.com``, in any letter case, as the group ``host``: by pattern.

A host of one label or more, never inside a longer label: it may follow a dot or a hyphen,
as in a cookie's ``Domain=.<host>`` or a certificate's ``*.<host>``, and precede a hyphen.
``_hosts_under_cashctrl`` and ``_without_hosts`` read it, the log filter by the second;
``tests/test_hosts.py`` finds a host in a tracked file by the first.

It reads a text in time linear in its length
(https://github.com/xippios/sdk-cashctrl/issues/182). A match starts where a run of letters,
digits and hyphens starts, its leading hyphens the group ``lead``, and takes each label
whole (possessive), giving back only labels before ``cashctrl.com``. Where no host starts
there, the match takes the labels that follow with their dots, or else the run, without
``host``: a start inside them would meet the same labels and find no host either, so none
is tried, where a pattern that tried each took time quadratic in a run of hyphens or dots.
"""


def _hosts_under_cashctrl(text: str) -> list[str]:
    """Each host under ``cashctrl.com`` in ``text``, as it is written there."""
    return [match["host"] for match in _HOST_UNDER_CASHCTRL.finditer(text) if match["host"]]


def _neutral(match: re.Match[str]) -> str:
    """A match of ``_HOST_UNDER_CASHCTRL`` with its host, if any, as ``NEUTRAL_HOST``."""
    return match["lead"] + NEUTRAL_HOST if match["host"] else match.group()


def _without_hosts(text: str) -> str:
    """``text`` with each host under ``cashctrl.com`` rewritten to ``NEUTRAL_HOST``."""
    return _HOST_UNDER_CASHCTRL.sub(_neutral, text)


_LOGGERS = (
    "httpx",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)
"""The loggers whose records name a request's host: httpx's request line, httpcore's trace.

Every name that httpx's and httpcore's modules pass to ``logging.getLogger``, which
``tests/test_errors.py`` reads from their files.
"""


class _NeutralHost(logging.Filter):
    """Rewrite every host under ``cashctrl.com`` to ``cashctrl.com`` in a log record.

    httpx logs each request at INFO with its URL, and httpcore its connections at DEBUG
    with the host, so an application that logs at those levels, such as one that mounts
    the router, would log an organisation's subdomain, which the package keeps like a key
    (https://github.com/xippios/sdk-cashctrl/issues/86). The filter matches the pattern
    and compares against no organisation's value (conventions §7), and keeps every record:
    where the message names such a host, the record carries the rewritten message and no
    arguments, the rest stays as logged.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Keep ``record``, its message rewritten where it names a host under cashctrl.com."""
        try:
            message = record.getMessage()
        except Exception:  # a record that cannot be formatted is left to its handler
            return True
        neutral = _without_hosts(message)
        if neutral != message:
            record.msg, record.args = neutral, None
        return True


_NEUTRAL_HOST_FILTER = _NeutralHost()


def _neutral_host_logs() -> None:
    """Install ``_NeutralHost`` on each logger of ``_LOGGERS``, once each.

    A logger's filter sees the records logged to it, not those of its children, so each
    module's logger is given the filter by name. httpx imports httpcore only when it makes a
    transport, after the first client is built, and httpcore's ``http2`` and ``socks``
    modules import only with ``h2`` and ``socksio``; ``logging.getLogger`` creates a logger
    that does not exist yet, and the module that asks for it later gets that logger, filter
    and all. ``addFilter`` adds the filter once.
    """
    for name in _LOGGERS:
        logging.getLogger(name).addFilter(_NEUTRAL_HOST_FILTER)


_REJECTED = re.compile(rb'"success"\s*:\s*false')
_BODY_HEADERS = frozenset(
    {"content-encoding", "content-length", "content-type", "transfer-encoding"}
)
_READS_BY_ID = {"/read.json": "id", "/read.pdf": "ids", "/order/bookentry/list.json": "id"}
"""The reads by id: a path's end and the parameter that names the record or records.

``order/bookentry/list.json`` reads the book entries of one order by the order's ``id``, its
one parameter, so its refusal is an unknown order, as ``order/read.json``'s is.
"""
_REPORT_DOWNLOADS = {
    "/report/element/download.pdf": "elementId",
    "/report/element/download.xlsx": "elementId",
    "/report/element/download.csv": "elementId",
    "/report/element/download.xml": "elementId",
    "/report/collection/download.pdf": "collectionId",
    "/report/collection/download.xlsx": "collectionId",
    "/report/collection/download.csv": "collectionId",
}
"""The report downloads this package wraps: a path's end and the parameter naming the report."""


def _field_errors(items: Any) -> list[FieldError]:
    if not isinstance(items, list):
        return []
    return [
        FieldError(
            field=item["field"] if isinstance(item.get("field"), str) else None,
            message=str(item.get("message", "")),
        )
        for item in items
        if isinstance(item, dict)
    ]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _reads_pdf_by_ids(url: httpx.URL) -> bool:
    """``<...>/read.pdf`` asked for records by non-empty ``ids``, at most ``lang`` besides."""
    return url.path.endswith("/read.pdf") and _reads_by_id(url)


def _downloads_report_by_id(url: httpx.URL) -> bool:
    """A file of ``_REPORT_DOWNLOADS`` asked by its non-empty ``elementId`` or ``collectionId``."""
    for end, name in _REPORT_DOWNLOADS.items():
        if url.path.endswith(end):
            return _text(url.params.get(name)) is not None
    return False


def _reads_by_id(url: httpx.URL) -> bool:
    """A read by id: ``<...>/read.json`` by ``id``, or ``<...>/read.pdf`` by ``ids``.

    ``order/bookentry/list.json`` by ``id`` too, the order's (``_READS_BY_ID``). The
    parameter non-empty, and at most ``lang`` besides.
    """
    params = url.params
    for end, name in _READS_BY_ID.items():
        if url.path.endswith(end):
            return set(params.keys()) <= {name, "lang"} and _text(params.get(name)) is not None
    return False


def _full_text(response: httpx.Response) -> str:
    try:
        return response.text
    except (httpx.ResponseNotRead, UnicodeDecodeError):
        return ""


def _without_tenant_host(response: httpx.Response) -> httpx.Response:
    """A copy of ``response`` whose body names ``cashctrl.com`` wherever it named the tenant's host.

    Every occurrence of the request's host in the body text, in any letter case, becomes
    ``cashctrl.com``: an error page that echoes the host cannot leak it through the
    message snippet or ``UpstreamError.body``, both of which core quotes from the body.
    The request is kept as it is: core's messages name the method and the path, never
    the host (conventions §5, sdk-core#14). Status, reason phrase and the other headers
    are kept, so core's mapping (status, ``Retry-After``, body truncation) is unchanged.
    The copy's body is that text encoded as UTF-8, so the headers that describe the
    original bytes (``Content-Type``, ``Content-Encoding``, ``Content-Length``,
    ``Transfer-Encoding``) are left out.
    """
    request = response.request
    host = request.url.host
    text = _full_text(response)
    if host and host != NEUTRAL_HOST:
        text = re.sub(re.escape(host), NEUTRAL_HOST, text, flags=re.IGNORECASE)
    headers = [
        (name, value)
        for name, value in response.headers.multi_items()
        if name.lower() not in _BODY_HEADERS
    ]
    reason = response.extensions.get("reason_phrase")
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=text.encode("utf-8"),
        request=request,
        extensions={"reason_phrase": reason} if reason is not None else None,
    )


def _body_text(response: httpx.Response) -> str:
    return _full_text(response)[:BODY_LIMIT]


def _status_error(response: httpx.Response) -> XippiosError | None:
    # Core's error_from_response names the method and the path, never the host, but it
    # quotes the body in the message and keeps it as UpstreamError.body, and an error
    # page may echo the organisation's host, its subdomain, which is treated like a key.
    # Core maps a copy whose body names cashctrl.com instead.
    neutral = _without_tenant_host(response)
    error = error_from_response(neutral, source=SOURCE)
    url = response.request.url
    if isinstance(error, NotFoundError) and (
        _reads_pdf_by_ids(url) or _downloads_report_by_id(url)
    ):
        # order/document/read.pdf and a report download answer an id no record has with
        # a 404 (docs/upstream/OBSERVED.md); upstream signals absence there (conventions §5).
        return NotFoundError(
            f"CashCtrl: no record has an id asked, HTTP 404 ({request_description(response)})",
            source=SOURCE,
        )
    if isinstance(error, NotFoundError):
        # error-handling.md: "404 - Not Found: The requested endpoint doesn't exist." An
        # absent record is a 200 refusal (classify), or a 404 above.
        return UpstreamError(
            f"{error.message} (the endpoint does not exist upstream)",
            status=404,
            body=_body_text(neutral),
            source=SOURCE,
        )
    return error


def classify(response: httpx.Response) -> XippiosError | None:
    """CashCtrl's error shapes, mapped once; the client calls it on every response.

    One classifier per source maps upstream's error shapes (sdk-core ADR-0031, decision 2).

    HTTP status codes (``docs/upstream/error-handling.md``): every 4xx and 5xx is mapped
    by core's ``error_from_response`` (401/403 ``AuthError``, 429 ``RateLimitError``,
    anything else ``UpstreamError``), whose message names the method and the path but
    never the host. It is applied to a copy of the response whose body names
    ``cashctrl.com`` instead of the organisation's host, so neither the quoted snippet
    nor ``UpstreamError.body`` carries an organisation's subdomain. A 404
    means "The requested endpoint doesn't exist" and raises ``UpstreamError`` with
    ``status=404``: ``NotFoundError`` only ever means an absent record (sdk-core ADR-0028,
    decision 1). One 404 does mean an absent record: on a ``<...>/read.pdf`` asked by
    non-empty ``ids`` (``order/document/read.pdf``), which answers an id no order has with
    HTTP 404 ("CashCtrl - 404 Not Found") and serves the existing order's PDF; it raises
    ``NotFoundError``, upstream signalling absence (conventions §5). So does a 404 on a
    report's ``download.pdf``, ``download.xlsx``, ``download.csv`` or, for an element,
    ``download.xml`` by ``elementId`` or ``collectionId``, an element or a collection no
    report has (``_REPORT_DOWNLOADS``); the annual report's download takes no such id.
    ``docs/upstream/OBSERVED.md`` notes both, with their recordings, and that
    ``order/document/read.zip`` answers an id no order has with a ZIP at HTTP 200, a file
    like any other, which no status tells apart.

    Every error ``classify`` words itself, ``NotFoundError`` for these 404s and for a read
    by id refused below and ``RequestRejected`` for any other refusal, names the request as
    core's ``request_description`` gives it, ``GET /api/v1/account/read.json``, after its
    reasons: the method and the path, never the host or the query (conventions §5,
    sdk-core ADR-0030, decision 4).

    Documented refusals: validation errors come back as HTTP 200 with
    ``{"success": false, "errors": [{"field": ..., "message": ...}]}``. They raise
    ``RequestRejected`` naming the fields. Other operations are documented to return
    "either a success or error message", one message instead of a list (e.g. "Delete
    accounts" in ``account.md``).

    Not stated in docs/upstream/ (``docs/upstream/OBSERVED.md``): that one message is a
    top-level ``errorMessage``, HTTP 200
    ``{"success": false, "errorMessage": "...", "data": null}``. A top-level ``message``
    is read when ``errorMessage`` is missing, null or empty. The writes show both other
    shapes: ``journal/create.json`` without ``debitId`` answers
    ``{"success": false, "message": null, "errors": [{"field": "debitId", "message":
    "This field cannot be empty."}]}``, the documented list; ``journal/delete.json`` for
    an id that no longer exists answers ``{"success": false, "message": "This book entry
    does not exist."}``, the message under ``message``. Both raise ``RequestRejected``;
    a delete is not a read by id, so the second is no ``NotFoundError``.

    - ``account/read.json`` without ``id`` answers ``"errorMessage": "ID missing."``:
      ``RequestRejected`` with that message as ``upstream_message``.
    - ``account/read.json`` and ``currency/read.json`` with an unknown ``id`` answer
      ``"errorMessage": "This account does not exist."`` (``"This currency ..."``). A
      refusal with a message and no field list raises ``NotFoundError`` when the request
      reads one record by id: the path ends in ``/read.json`` and the query is a
      non-empty ``id`` plus at most ``lang``. The test is the request, not the text,
      because the text follows ``lang``. In docs/upstream/ that covers every
      ``<module>/read.json`` whose one parameter is ``id`` (``account``, ``journal``,
      ``order``, ``person`` and the rest), ``fiscalperiod/read.json`` with an ``id`` and
      ``sequencenumber/read.json`` called by ``id`` alone; never
      ``sequencenumber/read.json`` with ``type``, ``categoryId`` or ``date``, nor
      ``setting/read.json``, which takes no ``id``. Known gaps:
      ``order/category/read_status.json``, ``account/balance`` and
      ``account/costcenter/balance`` also read by ``id`` under other paths, so an unknown
      id there stays a ``RequestRejected``. ``account``, ``currency``, ``journal``
      (``"This book entry does not exist."``), ``fiscalperiod``, ``person`` and ``order``
      answer so, and ``order/document/read.json`` with its text under ``message``
      (``docs/upstream/OBSERVED.md``); the other operations are assumed to refuse alike.
    - ``order/bookentry/list.json`` reads one order's book entries by the order's ``id``,
      its one parameter, and refuses an order that does not exist with ``"message": "This
      document does not exist."``: ``NotFoundError``, as for the order's own read. A list
      that takes more parameters is no read by id, so ``journal/list.json``'s refusal of
      an unknown ``accountId``, ``"This account does not exist."``, stays a
      ``RequestRejected``.
    - A ``<...>/read.pdf`` asked for records by non-empty ``ids`` (``order/document/read.pdf``,
      the one this package downloads) reads by id too: a refusal with a message and no
      field list there would raise ``NotFoundError`` (not observed: an unknown id answers
      a 404, above). A download's 200 reaches ``classify`` unread; ``api/_download.py``
      hands it a JSON answer's head.

    Everything else falls through (``None``): a 200 that is not a JSON object with
    ``"success": false`` (data, malformed JSON), a download's 200, whose body core leaves
    unread (``httpx.ResponseNotRead``, counted as ``None``), and every other 2xx or 3xx.
    There is no content-type check here: a byte pre-check for ``"success": false`` and a
    tolerant JSON parse decide, as ``get_answer`` does.
    """
    if response.status_code >= 400:
        return _status_error(response)
    if response.status_code != 200 or _REJECTED.search(response.content) is None:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("success") is not False:
        return None
    errors = _field_errors(payload.get("errors"))
    message = _text(payload.get("errorMessage")) or _text(payload.get("message"))
    url = response.request.url
    if not errors and message and _reads_by_id(url):
        return NotFoundError(
            f"CashCtrl: {message} ({request_description(response)})", source=SOURCE
        )
    return RequestRejected(
        errors, upstream_message=message, source=SOURCE, request=request_description(response)
    )


def _build(org: str) -> AsyncClient:
    """A new client for organisation ``org``: its base URL, its key, its own token bucket.

    Called by ``TENANTS.client_for`` on first use, and again only after ``TENANTS.reset()``.
    The subdomain is read and checked here (``ConfigError`` when it is missing or
    malformed); the key is read on the first request. It takes no response
    cache (``cache=None``), since every answer is one organisation's private books, which
    no answer kept for a later call should hold. Before the first client sends anything,
    the records of the httpx and httpcore loggers name ``cashctrl.com`` in place of an
    organisation's host (``_neutral_host_logs``).
    """
    _neutral_host_logs()
    subdomain = _subdomain(org)
    config = ClientConfig(
        source=SOURCE,
        version=__version__,
        base_url=BASE_URL_TEMPLATE.format(subdomain=subdomain),
        rate_limit=RATE_LIMIT,
        cache=None,
        classify=classify,
    )
    auth = KeyAuth(TENANTS.var(org, "API_KEY"), location="basic", source=SOURCE)
    return AsyncClient(config, auth=auth)


def client_for(org: str) -> AsyncClient:
    """The configured client of organisation ``org``, built on first use and then reused.

    Each organisation has its own client: its own base URL, key, token bucket and no
    response cache. The key is read from ``CASHCTRL_<NAME>_API_KEY`` on the first request,
    so a declared organisation without a key fails then, with ``ConfigError``. The
    registry keeps one client per organisation until ``TENANTS.reset()``, the one way to a
    new client: a subdomain or key changed in the environment takes effect at the next
    start (``Tenants.client_for``).

    Raises:
        InvalidRequestError: ``org`` is not declared.
        ConfigError: ``CASHCTRL_ORGS`` is malformed, or the organisation's subdomain
            variable is missing or malformed.
    """
    return TENANTS.client_for(org, _build)
