"""Service-oriented runtime packages.

Active code is organized by service domain:
- ``common``: control protocol, lifecycle contracts, observability, process launch,
  and process-boundary transport
- ``acquisition``: acquisition process entrypoint, local runtime internals, and
  data-stream publisher
- ``recorder``: recorder process entrypoint and CSV writer
- ``live_plot``: live-plot process runtime and UI support code
- ``supervisor``: supervisor runtime and control server
"""
