"""``GET /api/v1/account/bank/list.json``: the bank accounts of an organisation.

Reference: ``docs/upstream/account.md``, "List bank accounts" ("Returns a list of all bank
accounts."). Its documented parameters, all optional: ``dir`` ("Defaults to 'ASC'."),
``filter``, ``fiscalPeriodId`` ("The ID of the fiscal period, from which we retrieve the
balances."), ``onlyActive`` and ``onlyNotes`` ("Defaults to false."), ``query`` and ``sort``
("Defaults to 'name'."). It documents no ``start`` or ``limit``: one answer holds every
match. A person's bank accounts are ``person/read.json``'s.
"""

from collections.abc import Sequence

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._filter import encode_filter
from xippios.cashctrl.api._params import flag, present
from xippios.cashctrl.models import Direction, Filter, ListResponse, OrgBankAccount

__all__ = ["account_bank_list", "account_bank_list_params"]


def account_bank_list_params(
    *,
    dir: Direction | None = None,
    filter: Sequence[Filter] | None = None,
    fiscal_period_id: int | None = None,
    lang: str | None = None,
    only_active: bool | None = None,
    only_notes: bool | None = None,
    query: str | None = None,
    sort: str | None = None,
) -> dict[str, str | int]:
    """The query parameters of ``account/bank/list.json``, under upstream's names.

    A parameter left at ``None`` is not sent, so upstream applies its own default; an
    empty ``filter`` is not sent either. Booleans are sent as ``true``/``false`` and
    ``filter`` as its JSON array.
    """
    return present(
        {
            "dir": dir,
            "filter": encode_filter(filter) if filter else None,
            "fiscalPeriodId": fiscal_period_id,
            "onlyActive": flag(only_active),
            "onlyNotes": flag(only_notes),
            "query": query,
            "sort": sort,
            "lang": lang,
        }
    )


async def account_bank_list(
    org: str,
    *,
    dir: Direction | None = None,
    filter: Sequence[Filter] | None = None,
    fiscal_period_id: int | None = None,
    lang: str | None = None,
    only_active: bool | None = None,
    only_notes: bool | None = None,
    query: str | None = None,
    sort: str | None = None,
) -> Answer[ListResponse[OrgBankAccount]]:
    """Call ``account/bank/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        dir: ``dir``, ``ASC`` or ``DESC``; upstream's default is ``ASC``.
        filter: ``filter``, sent as a JSON array; all filters must match.
        fiscal_period_id: ``fiscalPeriodId``, the fiscal period of the balances.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
        only_active: ``onlyActive``; upstream's default is false.
        only_notes: ``onlyNotes``; upstream's default is false.
        query: ``query``, a full-text search.
        sort: ``sort``, the column to sort by; upstream's default is ``name``.
    """
    params = account_bank_list_params(
        dir=dir,
        filter=filter,
        fiscal_period_id=fiscal_period_id,
        lang=lang,
        only_active=only_active,
        only_notes=only_notes,
        query=query,
        sort=sort,
    )
    return await client_for(org).get_answer(
        "/account/bank/list.json",
        params=params,
        parse=ListResponse[OrgBankAccount],
        endpoint="account/bank/list.json",
    )
