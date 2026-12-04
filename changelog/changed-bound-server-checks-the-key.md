- A server bound with `--org` stops at startup, exit status 2, when the organisation's
  `CASHCTRL_<NAME>_API_KEY` is not set, where it started and refused every call with the
  same `ConfigError`. (https://github.com/xippios/sdk-cashctrl/issues/114)
