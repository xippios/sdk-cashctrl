"""``GET /api/v1/salary/certificate/template/list.json``: the certificate templates.

Reference: ``docs/upstream/salary.md``, "Certificate template", "List templates" ("Returns a
list of templates."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import CertificateTemplate, ListResponse

__all__ = ["salary_certificate_template_list"]


async def salary_certificate_template_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[CertificateTemplate]]:
    """Call ``salary/certificate/template/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/salary/certificate/template/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[CertificateTemplate],
        endpoint="salary/certificate/template/list.json",
    )
