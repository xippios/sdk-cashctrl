- `list_order_book_entries` raises `NotFoundError` for an order that does not exist, as
  `get_order` does, where it raised `RequestRejected`, so an `except RequestRejected` or
  `except InvalidRequestError` no longer catches it.
  (https://github.com/xippios/sdk-cashctrl/issues/84)
