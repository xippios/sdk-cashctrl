- The records of the `httpx` and `httpcore` loggers name `cashctrl.com` in place of an
  organisation's host, so an application that mounts the router and logs at INFO logs no
  subdomain, and the README no longer asks it to raise the `httpx` logger to WARNING.
  (https://github.com/xippios/sdk-cashctrl/issues/86)
