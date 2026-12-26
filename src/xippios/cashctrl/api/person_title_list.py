"""``GET /api/v1/person/title/list.json``: every title of an organisation.

Reference: ``docs/upstream/person.md``, "List titles" in "Title" ("Returns a list of all
titles."). The operation documents no parameters. Its answer, as
``docs/upstream/OBSERVED.md`` notes:
``{"total": 3, "data": [...]}``, CashCtrl's three default titles.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import ListResponse, PersonTitle

__all__ = ["person_title_list"]


async def person_title_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[PersonTitle]]:
    """Call ``person/title/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/person/title/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[PersonTitle],
        endpoint="person/title/list.json",
    )
