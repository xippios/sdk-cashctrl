- `list_units`, `list_articles`, `list_certificate_templates` and `list_insurance_types` list
  an organisation's units, its articles, its salary certificate templates and its insurance
  types, each with its MCP tool and its HTTP route. They give the ids that the write tools take
  as `unit_id` and `inventory_id` of an order's item, as `certificate_template_id` of a person
  and as `type_id` of its insurance contracts. `list_articles` pages by `start` and `limit`, and
  no article was observed, so its fields are those that CashCtrl documents for creating one,
  each empty where the answer lacks it.
  (ADR-0001, https://github.com/xippios/sdk-cashctrl/issues/81)
