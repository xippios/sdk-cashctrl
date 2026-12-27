- `list_cost_center_categories`, `list_bank_accounts`, `list_roundings` and
  `list_sequence_numbers` list an organisation's cost center categories, its own bank accounts
  without `iban` and `qr_iban`, its roundings and its sequence numbers, each with its MCP tool
  and its HTTP route. They give the ids that `list_cost_centers` takes as `category_id` and the
  write tools as `rounding_id` and `sequence_number_id`. No cost center category and no bank
  account was observed, so the fields of these two lists are those that CashCtrl documents for
  creating one, each empty where the answer lacks it.
  (ADR-0001, https://github.com/xippios/sdk-cashctrl/issues/81)
