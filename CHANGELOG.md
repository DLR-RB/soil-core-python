# CHANGELOG

## 1.3.0

This release contains breaking changes: modules and classes were renamed or removed without aliases.

- `CompositeComponent` in the new package `soil.composition`: mounts several components at separate paths (e.g. `root/comp1`) and combines them
  into one observable storage, so that a single peer can be connected. It proxies all interactions by adjusting paths:
  data, requests, deletions and subscription rules from the peer are routed to the components (with the prefix removed),
  and data, requests and subscriptions of the components are sent to the peer with the mount path prepended.
  `mount(..., filtered=False)` sends the data of a component to the peer regardless of the peer's subscription (e.g. telemetry),
  and `resubscribe()` repeats the subscriptions of mounted subscribers after the connection to the peer was replaced.
- `Requester` and `Subscriber` in `soil.components`: roles of components that request data from an injected `Provider`,
  or subscribe to an injected `Observable`, analogous to `Distributor`.
- `soil.connection` was renamed to `soil.adapters`, because it contains the adapters between components and a
  `MessageConnection`, not connections. `BidirectionalObservableStorage` was renamed to `StoragePeer`.
- All classes in `soil.adapters` which are attached to a `MessageConnection` are now a `Connection`, with the same
  `isOpen()`, `close()` and `onClose()`. `close()` finishes pending work, closes the message connection,
  and stops the internal actors. `StoragePeer.shutdown()` is the same as `close()`.
- Closing a `RemoteStorage`, `RemoteObservableStorage` or `StoragePeer` fails pending requests with a
  `ConnectionError`, instead of letting them run into their timeout. Later requests fail the same way.
- `RemoteTransmitter` and `RemoteConnection` were combined into `RemoteDataConnection`, and removed.
  Use `RemoteDataConnection.create(connection, receiver)`; note that `RemoteConnection` expected the receiver first.
- `ReconnectingConnection` and `DataMessageSplitter` moved to `soil.messaging`, because they wrap a `MessageConnection`.
  They are still exported by `soil.adapters`.
- The internal modules of `soil.adapters` are prefixed with `_`.
- The module `soil.components.obs_storage` was renamed to `observable_storage`.
  `ObservableStorage` is still exported by `soil.components`.

## 1.2.1

- `ReconnectingConnection.onOpen()` registers a callback which is executed for every new connection,
  e.g. to recreate subscriptions that were lost with the previous one.
- `BidirectionalObservableStorage` in `soil.connection`: hosts a local observable storage and accesses the storage of the peer
  over a single connection, so that both sides can send, request, delete and subscribe to data.
  Applications must prevent echo loops themselves.

## 1.2.0

- `FileSystemStorage` in `soil.storage.file`: a storage which exposes a directory tree as SOIL data, and only keeps
  the most recent value of each node. Files are the values (verbatim content, the type is given by the file extension),
  and their modification times are the timestamps.
- `EscapedDirectoryNaming(preserveExtension=True)` keeps the extension of a path component readable (e.g. `^config.json`).
- `Distributor.distribute()` and `MessageDistributor.distribute()` forward a tree or message to the receiver of
  a distributor, if one is set, and return a `Request` to wait for ingestion.
- `Observable.distribute()` now returns a `Request` (it can still be awaited), and `path` defaults to the root path,
  matching `Distributor.distribute()`.
- `RemoteDataCollector` and `RemoteObservable` forward data with `distribute()`.
  As a result, `RemoteObservable` may forward the smallest subtree of the subscribed data, with a longer path.
- The parameter of `FrameConnection.send()` is now named `frame`, and the parameter of `StreamConnection.send()`
  is named `data` (previously `message` and `bytes`). Callers passing it by keyword need to adapt.
- Fixed the documentation examples, where receivers declared `acceptMessage()` as a coroutine instead of returning a `Request`.

## 1.1.0

- `FileStorage` in `soil.storage.file`: a persistent storage which keeps the samples of each node in files
  within a directory tree, with a binary or a text format. The files are compatible with `FileStorage` of soil-core-swift.
- The JSON and binary encodings clamp timestamps outside of the supported range, instead of rejecting them.
  The supported range is the years 1 to 9999.
- `Timestamp.fromTimeIntervalSince1970Clamped()` to decode timestamps in other encodings
- Log calls no longer raise if the message can't be formatted with its arguments (e.g. when using `{}` placeholders).
  The unformatted message is logged together with the error and the arguments.
- Fixed `HierarchicalLogger` ignoring the format arguments of log messages.

## 1.0.0

First stable release of the SOIL core library for Python.

SOIL is a component model for building modular, network-transparent data systems. This library provides
the building blocks to compose components that exchange timestamped values over hierarchical paths,
in-process or across a network.

- **Data primitives**: values, paths, timestamps, samples, and trees of samples.
- **Storage**: storage interfaces and an in-memory implementation, including observable storage.
- **Subscriptions**: tracking of subscriptions from external components and from code.
- **Requests**: request tracking, futures and timeout handling for network calls.
- **Messaging**: message types, encoding (including a binary encoder), receivers and distributors.
- **Connections**: adapters that expose local components over a connection and use remote components
  as if they were local, with automatic reconnection.
- **Transports and framing**: transport definitions with WebSocket and UDP support.
- **Logging**: a hierarchical logging system, with integration for the standard `logging` module.
- **Typing**: ships a `py.typed` marker and is checked with pyright.

