"""``GET /api/v1/salary/insurance/type/list.json``: the insurance types.

Reference: ``docs/upstream/salary.md``, "List insurance types" ("Returns a list of insurance
types."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import InsuranceType, ListResponse

__all__ = ["salary_insurance_type_list"]


async def salary_insurance_type_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[InsuranceType]]:
    """Call ``salary/insurance/type/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/salary/insurance/type/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[InsuranceType],
        endpoint="salary/insurance/type/list.json",
    )
