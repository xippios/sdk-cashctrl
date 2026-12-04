- `download_persons` and `download_orders` no longer say that their file holds at most
  `limit` records, 100 when it is left out, and no longer note it in `meta.notes`:
  upstream's files held twelve persons and six orders with `limit` 2 sent. `limit` is still
  sent as given. (https://github.com/xippios/sdk-cashctrl/issues/183)
