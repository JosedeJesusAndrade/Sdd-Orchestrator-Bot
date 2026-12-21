"""Pure, I/O-free adapters for the OpenCode v2 wire contract.

This package translates raw v2 ``/api/*`` payloads into the neutral domain
shapes the rest of the bot consumes. It has no HTTP/process/database I/O so it
is trivially unit-testable and can be imported by the transport, backend,
catalog, CLI and persistence layers without cycles.
"""
