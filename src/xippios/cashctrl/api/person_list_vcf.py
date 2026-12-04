"""``GET /api/v1/person/list.vcf``: the persons as a vCard file, streamed to ``dest``.

Reference: ``docs/upstream/person.md``, "Export to vCard" ("Returns a vCard file containing
a list of people."). Its documented parameters are those of ``person/list.json``, which
``person_list_params`` encodes, and ``columns`` ("The columns to include in the list,
comma-separated. Check the list.json for available column names."), all optional, which
``export_params`` adds. The file is written by ``_download.download``, which raises a
refusal sent as HTTP 200 instead of writing it.
"""

import os
from collections.abc import Mapping

from xippios.core import Downloaded

from xippios.cashctrl.api._download import download

__all__ = ["person_list_vcf"]


async def person_list_vcf(
    org: str, params: Mapping[str, str | int], dest: str | os.PathLike[str]
) -> Downloaded:
    """Call ``person/list.vcf`` for organisation ``org`` and write the file to ``dest``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        params: The query under upstream's names, from ``person_list_params`` and
            ``export_params``.
        dest: The file to write, in a directory that exists.

    Raises:
        RequestRejected: Upstream refused the export (HTTP 200, ``"success": false``);
            ``dest`` is left as it was.
    """
    return await download(org, params, dest, endpoint="person/list.vcf")
