- `download_report` takes `csv` and `xml`, `download_report_collection` `csv`, a ZIP of one
  CSV file per report, `download_persons` `vcf`, the persons' vCards, and
  `download_order_document` a `format` of `pdf` or `zip`. A vCard is served whatever it
  holds and may carry a person's bank account numbers and social security number, and the
  ZIP of an id that names no order is served too, where the PDF raises `NotFoundError`.
  (https://github.com/xippios/sdk-cashctrl/issues/75)
