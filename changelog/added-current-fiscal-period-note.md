- `get_fiscal_period` called without `id` says in `meta.notes` that its period is the API
  user's current one, beside the `is_current` false that the read sends as upstream sends
  it. The description of `get_order` says that its read sends `currency_code` as null and
  that `list_orders` names the code. (https://github.com/xippios/sdk-cashctrl/issues/203)
