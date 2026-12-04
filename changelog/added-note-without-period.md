- A task that takes `fiscal_period_id` and is called without it says so in `meta.notes`,
  since upstream then answers for the API user's current fiscal period, which
  `meta.request` does not show. The cost centers' note says that the period is assumed,
  since upstream documents no default for their list. The note costs no request.
  (https://github.com/xippios/sdk-cashctrl/issues/82)
