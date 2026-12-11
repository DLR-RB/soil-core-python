# CHANGELOG

## Unreleased (1.0.0)

### Changed
- `ReconnectingConnection`: the queue of unsent messages is now bounded (`maxQueueSize`, default 1000,
  oldest messages are dropped), messages can expire (`maxQueueAge`), and failed connection attempts
  back off exponentially (`retryBackoff`, `maxRetryInterval`).
- `UdpSocket`: new `localHost` and `logger` parameters. Transport errors are logged and the socket closes
  after `maxConsecutiveErrors` errors in a row. Closed connections are removed from the socket,
  buffered frames before a receiver is set are bounded, and failures of background tasks are logged.
- `LoggingFraming` messages are now in English and can be directed to a standard `logging.Logger`.
- Library code no longer prints to stdout (except the explicit `LoggingFraming` debugging aid).

### Fixed
- `Actor` no longer swallows errors by awaiting results twice.
- `ReceiverNode.accept()` signature now matches `Receiver.accept()` (default path).
- Type annotations in the binary encoder.

### Added
- `py.typed` marker; the package is checked with pyright in CI.
- Package metadata (license, classifiers, URLs).
