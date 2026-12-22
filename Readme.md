# SOIL Core in Python

This repository contains the core implementation of SOIL in Python.
It provides the definitions, protocols and commonly used functions to build SOIL components.

For more information about the concepts, see the [SOIL documentation repository](https://github.com/DLR-RB/soil-documentation).

## Purpose

SOIL is a component model for building modular, network-transparent data systems.
This core library defines the abstractions that make it possible to compose components
that exchange *timestamped values* over *hierarchical paths*, whether in-process or across
a network.

In particular, this core library provides:

- **Primitives**: values, paths, samples, timestamps and sample trees
- **Storage** interface definitions, an in-memory database and a file storage
- **Components** to track subscriptions (both from external components and code)
- **Composition** of several components into one, to connect them to a single peer
- **Request tracking** and timeout handling for network calls
- **Access control** interfaces
- **Transport layer** definitions and encoding interfaces
- **Connection adapters** to expose local components over connections, and to use remote
  components as if they were local

## Installation

The recommended way is to install a released version using `pip` or `uv`:

```bash
pip install git+https://github.com/DLR-RB/soil-core-python.git@1.3.0
```

Or add it as a dependency in a `pyproject.toml`

```toml
dependencies = [
  "soil-core @ git+https://github.com/DLR-RB/soil-core-python.git@1.3.0",
]
```

The [CHANGELOG](CHANGELOG.md) lists the changes of each version.

## Usage

An extensive documentation with examples and best practices is available in the [documentation](documentation/best_practice.md).

### File storage

`FileStorage` persists data in a directory tree, and can be used like `InMemoryStorage`:

```python
from soil.data import Path, SampleTree
from soil.storage.file import FileStorage, TextSampleFileFormat

storage = FileStorage("data")  # or FileStorage("data", TextSampleFileFormat()) for readable files
storage.accept(SampleTree.ofValue(21.5), Path(["room", "temperature"]))
value = await storage.currentValue(Path(["room", "temperature"]))
```

To expose a directory as SOIL data, use `FileSystemStorage`. It keeps only the most recent value of each node:
Files are the values (the extension defines the type, e.g. `temperature.float`), and the modification times are the timestamps.

```python
from soil.storage.file import FileSystemStorage

storage = FileSystemStorage("files")  # e.g. files/room/temperature.float
```

### Composite components

`CompositeComponent` mounts several components at separate paths, and combines them into one.
Towards its peer, the data of a component is below its mount path, while the component only uses relative paths.

```python
from soil.composition import CompositeComponent
from soil.data import Path, SampleTree
from soil.storage import InMemoryStorage

composite = CompositeComponent()
await composite.mount(Path(["room"]), InMemoryStorage())
await composite.accept(SampleTree.ofValue(21.5), Path(["room", "temperature"]))
tree = await composite.tree(Path(["room"]))
```

See [`composite_component.py`](documentation/examples/components/composite_component.py) for an example
which also connects the composite to a peer.

## Namespace packages

The following packages of SOIL are [namespace packages](https://docs.python.org/3/reference/import.html#namespace-packages),
so that other distributions can add their own modules and packages to them:

| Namespace package | Contents of this library |
| --- | --- |
| `soil` | All packages of this library |
| `soil.encoding` | `binary`, `json` |
| `soil.interfaces` | `tcp`, `udp`, `websocket` |

For example, [soil-sqlite-python](https://github.com/DLR-RB/soil-sqlite-python) adds `soil.sqlite`,
and [soil-protobuf-python](https://github.com/DLR-RB/soil-protobuf-python) adds `soil.encoding.protobuf`.

All other packages, such as `soil.storage` or `soil.components`, are regular packages, which can't be extended by other distributions.

A distribution which extends a namespace package must not contain an `__init__.py` file for it (e.g. `soil/__init__.py`).
To find all packages of such a layout with setuptools:

```toml
[tool.setuptools.packages.find]
where = ["src"]
namespaces = true
```

## Tests

To run the tests:

```bash
python -m unittest
```

Or run single tests:

```bash
python -m unittest tests.encoding.test_binary.BinaryTests.testTree
```

## Copyright and license

### Copyright

SOIL Core Implementation in Python (soil-core-python)

Copyright 2026 DLR - Deutsches Zentrum für Luft- und Raumfahrt e.V.

This product was developed at DLR - GSOC (German Space Operations Center at the German Aerospace Center DLR, https://www.dlr.de/).

### License

This repository is provided under the [MIT license](LICENSE.txt).

## Contributing

Contributions to this project are welcome.
You may open issues, fix or expand documentation, provide new functionality or create more and better tests.
If you have a minor contribution you can open a pull request right away.
For any major contribution please open an issue first or discuss with the repository maintainer.
Please also note that you need to fill out and sign a [contributor license agreement](SOIL%20Individual%20Contributor%20Agreement.pdf).
