"""
A SOIL storage exposing a directory tree, keeping only the most recent value of each node.
"""

import os
import shutil
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, timedelta
from typing import override

from ...components import Storage
from ...data import Path, Sample, SampleTree, Timestamp, Value, ValueType
from ...data.sampletree import asTree
from ...logging import Logger, NoLogger
from ...requests import CompletedRequest, Request
from .naming import DirectoryNaming, PlainDirectoryNaming, validDirectoryName
from .storage import _listDirectory, _writeAtomically

_EPOCH = Timestamp(1970, 1, 1, tzinfo=UTC)

_SUPPORTED_TYPES = frozenset({ValueType.STRING, ValueType.INTEGER, ValueType.DOUBLE, ValueType.NONE, ValueType.DATA})


def _defaultTyped() -> dict[str, ValueType]:
    return {
        ".txt": ValueType.STRING,
        ".int": ValueType.INTEGER,
        ".float": ValueType.DOUBLE,
        ".null": ValueType.NONE,
        ".bin": ValueType.DATA,
    }


_DEFAULT_TEXT = frozenset({
    ".json", ".md", ".csv", ".tsv", ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".html", ".log", ".rst",
})


@dataclass(frozen=True)
class FileExtensions:
    """
    The file extensions used by `FileSystemStorage` to determine the type of a value.

    Extensions are lowercase, and start with a dot. Files with other extensions (or none) contain data.
    """

    typed: Mapping[str, ValueType] = field(default_factory=_defaultTyped)
    """
    The extensions that define the type of a value (default: `.txt`, `.int`, `.float`, `.null` and `.bin`).

    The extension is not part of the path component (`temperature.float` is the component `temperature`).
    The first extension of a type is used when writing values of this type.
    """

    text: frozenset[str] = _DEFAULT_TEXT
    """
    The extensions of files containing text (e.g. `.json`), which are read as strings.

    The extension is part of the path component (`config.json` is the component `config.json`),
    so that files can be written back to the same name.
    """

    def __post_init__(self) -> None:
        for extension in (*self.typed, *self.text):
            if len(extension) < 2 or not extension.startswith(".") or extension != extension.lower() or "/" in extension:
                raise ValueError(f"Invalid file extension {extension!r}")
        if any(type not in _SUPPORTED_TYPES for type in self.typed.values()):
            raise ValueError("Extensions can only be used for strings, integers, doubles, null and data")
        if set(self.typed) & self.text:
            raise ValueError("An extension can't be both typed and text")
        missing = _SUPPORTED_TYPES - set(self.typed.values())
        if missing:
            raise ValueError(f"No extension for the types {sorted(missing)}")

    def classify(self, name: str) -> tuple[str, ValueType]:
        """
        The path component name and the value type of a file name.

        Returns
        -------
        The file name without the typed extension (if any), and the type of the content
        """
        extension = os.path.splitext(name)[1].lower()
        if extension in self.typed:
            return name[:-len(extension)], self.typed[extension]
        if extension in self.text:
            return name, ValueType.STRING
        return name, ValueType.DATA

    def fileName(self, name: str, type: ValueType) -> str:
        """ The default file name for the value of a node, where `name` is the name of the node """
        extension = os.path.splitext(name)[1].lower()
        match type:
            case ValueType.STRING if extension in self.text:
                return name
            case ValueType.DATA if extension and extension not in self.typed and extension not in self.text:
                return name
        return name + next(extension for extension, typed in self.typed.items() if typed == type)


@dataclass
class _File:
    """ A file containing the value of a node """

    path: str
    type: ValueType
    modified: int
    """ The modification time (nanoseconds since 1970) """


@dataclass
class _Entry:
    """ The files and the directory of a node, within the directory of its parent """

    files: list[_File] = field(default_factory=lambda: [])
    directory: str | None = None

    @property
    def newest(self) -> _File | None:
        """ The current sample of the node: The file modified last """
        return max(self.files, key=lambda file: (file.modified, file.path), default=None)


class FileSystemStorage(Storage):
    """
    A storage that exposes a directory tree as SOIL data, and only keeps the most recent value of each node.

    Files are the values of nodes, the content is the value (verbatim), and the modification time is the timestamp.
    The extension of a file defines the type of the value, and directories contain the child nodes.
    A node can have both a value and children, since `room.float` and `room/` don't collide:

        <directory>/
          room.float             // 21.5 (double), at the modification time of the file
          room/
            name.txt             // "Living room" (string)
            light.int            // 1 (integer)
            config.json          // The string with the content of the file, path component `config.json`
            photo.png            // The data of the file, path component `photo.png`

    The default extensions are defined by `FileExtensions`:
    - `.txt`, `.int`, `.float`, `.null` and `.bin` define the type, and are not part of the path component.
      Numbers are decimal text (surrounding whitespace is ignored when reading), strings are UTF-8,
      and `.null` files are empty (the content is ignored when reading).
    - Text files such as `.json` or `.md` are strings, and the extension is part of the path component.
    - All other files contain data, and the file name is the path component.
    - Files with content which can't be decoded (e.g. `abc` in a `.int` file) are ignored, and the error is logged.
      Hidden files (names starting with `.`) are ignored.

    ### Semantics

    - `accept()` keeps the sample with the newest timestamp of each node. A sample replaces the stored sample
      with the same or an older timestamp, and is discarded if the stored sample is newer.
      Samples without a timestamp are stored with the current time.
      Only strings, integers, doubles, `None` and data can be stored (other values are rejected, and the error is logged).
      The file is replaced atomically, with the modification time set to the timestamp.
      Files of the same node with other extensions (e.g. when the type changes) are removed.
      The file of a node is named by the existing file of the same type, or the default name
      (e.g. `<name>.int`; data without a foreign extension is stored as `<name>.bin`).
    - The root node has no file and can't have a value.
    - If multiple files represent the same node (e.g. `a.int` and `a.txt`), the file modified last is the current value.
    - `tree()` returns at most one sample per node, selected as described in `SampleTree.getSamples`.
    - `delete()` removes the files of the nodes, whose current sample is within the interval.
      Directories which become empty are removed (directories with other content, e.g. hidden files, are kept).

    ### Directory names

    Path components are converted to names by a `DirectoryNaming`, which defaults to `PlainDirectoryNaming`
    so that the names in the file system are the path components.
    Components without a valid name (empty, starting with `.`, or containing `/`) can't be stored.
    With other namings, the extensions of text and data files are not recognized, since they are escaped in the name.

    ### Timestamps

    The modification time has a precision of nanoseconds on most file systems, so timestamps (which have a
    precision of microseconds) are preserved. File systems with a lower precision, or a limited range of times,
    round or reject timestamps. Copying files without preserving the modification time changes the timestamps.

    ### Synchronization

    All operations are performed synchronously, so the requests returned by `accept()` and `delete()`
    are already completed. Use `treeSync()` to read without `await`.
    Access from multiple threads is synchronized with an internal lock.

    Note: The functions of the storage don't raise errors. Errors (e.g. invalid files, or failed writes)
    are reported to the logger.
    """

    def __init__(
        self,
        directory: str | os.PathLike[str],
        naming: DirectoryNaming | None = None,
        extensions: FileExtensions | None = None,
        logger: Logger | None = None,
    ) -> None:
        """
        Create a storage exposing a directory.

        The directory is created when the first value is stored.

        Parameters
        ----------
        directory:
            The root directory of the data tree
        naming:
            The conversion between path components and file names (defaults to `PlainDirectoryNaming`)
        extensions:
            The file extensions defining the types of values (defaults to `FileExtensions()`)
        logger:
            The logger to report file system errors (`None` to ignore errors)
        """
        self.directory: str = os.path.abspath(os.fspath(directory))
        """ The root directory of the data tree """

        self.naming: DirectoryNaming = naming if naming is not None else PlainDirectoryNaming()
        """ The conversion between path components and file names """

        self.extensions: FileExtensions = extensions if extensions is not None else FileExtensions()
        """ The file extensions defining the types of values """

        self._logger: Logger = logger if logger is not None else NoLogger()
        self._lock = threading.Lock()
        self._errors: list[tuple[str, str, Exception]] = []

    # MARK: Provider

    def treeSync(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        limitPerNode: int | None = None,
    ) -> SampleTree:
        """
        Get the current samples of a path and its descendants, without waiting.

        The parameters are the same as for `tree()`.
        """
        result = SampleTree()
        with self._operation():
            try:
                entry = self._entry(path)
                if entry is not None:
                    result = self._readEntry(entry, start, end, depth, limitPerNode)
                elif not path:
                    result = self._readEntry(_Entry(directory=self.directory), start, end, depth, limitPerNode)
            except Exception as error:
                self._report("Failed to read tree at %s: %s", str(path), error)
        return result

    @override
    async def tree(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        limitPerNode: int | None = None,
    ) -> SampleTree:
        """
        Get the tree of a path within a date range, including sub-paths.

        Each node contains at most the current sample, if it is selected by the parameters
        as described in `SampleTree.getSamples`.

        Parameters
        ----------
        path:
            The requested path
        start:
            The start of the requested interval (exclusive)
        end:
            The end of the requested interval (inclusive)
        depth:
            The number of levels in the sub-tree to include
        limitPerNode:
            The maximum number of samples to return for each node
        """
        return self.treeSync(path, start, end, depth, limitPerNode)

    # MARK: Receiver

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Save the newest sample of each node of a tree at a path.

        Samples without a timestamp are stored with the current time.
        A sample is discarded if the stored sample of the node is newer.
        """
        with self._operation():
            try:
                tree = asTree(tree)
                if not path:
                    if tree.samples:
                        raise ValueError("The root node can't have a value")
                    self._saveChildren(tree, self.directory)
                else:
                    parent = self._directoryOf(path[:-1])
                    self._saveNode(tree, parent, path[-1])
            except Exception as error:
                self._report("Failed to save tree at %s: %s", str(path), error)
        return CompletedRequest()

    # MARK: Storage

    @override
    def delete(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        count: int | None = None,
    ) -> Request:
        """
        Delete current samples from the storage.

        Parameters
        ----------
        path:
            The path of the node targeted for the delete
        start:
            The start of the interval to delete (exclusive)
        end:
            The end of the interval to delete (inclusive)
        depth:
            The number of levels to include for deletion below the given path
        count:
            The maximum number of samples to delete for each node (`0` deletes nothing)
        """
        with self._operation():
            try:
                entry = self._entry(path)
                if entry is None and not path:
                    entry = _Entry(directory=self.directory)
                if entry is not None:
                    self._deleteEntry(entry, start, end, depth, count)
                    # Remove the directories above, which may have become empty
                    parent = self._directoryOf(path[:-1]) if path else self.directory
                    while parent != self.directory and self._removeIfEmpty(parent):
                        parent = os.path.dirname(parent)
            except Exception as error:
                self._report("Failed to delete samples at %s: %s", str(path), error)
        return CompletedRequest()

    # MARK: Errors

    @contextmanager
    def _operation(self) -> Iterator[None]:
        """ Hold the lock while performing an operation, and log its errors after releasing it """
        errors: list[tuple[str, str, Exception]] = []
        try:
            with self._lock:
                try:
                    yield
                finally:
                    errors, self._errors = self._errors, []
        finally:
            for message, subject, error in errors:
                self._logger.error(message, subject, error)

    def _report(self, message: str, subject: str, error: Exception) -> None:
        self._errors.append((message, subject, error))

    # MARK: Scanning

    def _scan(self, directory: str) -> dict[str, _Entry]:
        """ Get the nodes within a directory, indexed by their path component """
        result: dict[str, _Entry] = {}
        try:
            with os.scandir(directory) as iterator:
                items = sorted(iterator, key=lambda item: item.name)
        except (FileNotFoundError, NotADirectoryError):
            return result
        for item in items:
            if item.name.startswith("."):
                continue
            try:
                if item.is_dir():
                    component = self._component(item.name)
                    if component is not None:
                        result.setdefault(component, _Entry()).directory = item.path
                elif item.is_file():
                    name, type = self.extensions.classify(item.name)
                    component = self._component(name)
                    if component is not None:
                        modified = item.stat().st_mtime_ns
                        result.setdefault(component, _Entry()).files.append(_File(item.path, type, modified))
            except FileNotFoundError:
                # Removed while scanning
                continue
        return result

    def _component(self, name: str) -> str | None:
        """ The path component of a name, if the name is canonical """
        component = self.naming.componentForDirectoryName(name)
        if component is None or validDirectoryName(self.naming, component, ()) != name:
            return None
        return component

    def _entry(self, path: Path) -> _Entry | None:
        """ The existing node at a non-empty path """
        if not path:
            return None
        return self._scan(self._directoryOf(path[:-1])).get(path[-1])

    # MARK: Reading

    def _readEntry(
        self,
        entry: _Entry,
        start: Timestamp | None,
        end: Timestamp | None,
        depth: int | None,
        limit: int | None,
    ) -> SampleTree:
        samples: list[Sample] = []
        children: dict[str, SampleTree] = {}
        file = entry.newest
        if file is not None:
            try:
                sample = self._readSample(file)
                samples = SampleTree([sample]).getSamples(start, end, None if limit is None else max(0, limit))
            except (OSError, ValueError) as error:
                self._report("Failed to read sample at %s: %s", file.path, error)
        if entry.directory is not None and (depth is None or depth > 0):
            childDepth = None if depth is None else depth - 1
            for component, child in self._scan(entry.directory).items():
                children[component] = self._readEntry(child, start, end, childDepth, limit)
        return SampleTree(samples, children)

    def _readSample(self, file: _File) -> Sample:
        """ Read a file as a sample, with the modification time as timestamp """
        with open(file.path, "rb") as handle:
            data = handle.read()
        return Sample(_decode(data, file.type), _timestamp(file.modified))

    # MARK: Writing

    def _saveNode(self, tree: SampleTree, parent: str, component: str) -> None:
        """ Save the samples and children of a tree of a node, which is located within a directory """
        try:
            name = self._validName(component)
            if tree.samples:
                self._saveSample(tree.samples, parent, component, name)
            self._saveChildren(tree, os.path.join(parent, name))
        except Exception as error:
            self._report("Failed to save tree at %s: %s", os.path.join(parent, component), error)

    def _saveChildren(self, tree: SampleTree, directory: str) -> None:
        for component, child in tree.children.items():
            self._saveNode(child, directory, component)

    def _saveSample(self, samples: list[Sample], parent: str, component: str, name: str) -> None:
        """ Store the newest of the samples of a node, if it is not older than the current sample """
        # The last of samples with the same timestamp wins
        newest = max(reversed([sample.withTimeSet() for sample in samples]), key=lambda sample: sample.time)
        data = _encode(newest.value)
        modified = _nanoseconds(newest.time)
        entry = self._scan(parent).get(component, _Entry())
        current = entry.newest
        if current is not None and current.modified > modified:
            return
        type = newest.value.type
        # Overwrite a file of the same type, which keeps names such as `config.json`
        existing = next((file for file in sorted(entry.files, key=lambda f: f.path) if file.type == type), None)
        target = existing.path if existing is not None else os.path.join(parent, self.extensions.fileName(name, type))
        if len(os.path.basename(target).encode()) > 255:
            raise ValueError(f"The file name for {component!r} is too long")
        os.makedirs(parent, exist_ok=True)
        _writeAtomically(target, data, modified)
        # Remove the files of other types, which would otherwise be read instead (or again after a delete)
        for file in entry.files:
            if file.path != target:
                os.remove(file.path)

    # MARK: Deleting

    def _deleteEntry(
        self,
        entry: _Entry,
        start: Timestamp | None,
        end: Timestamp | None,
        depth: int | None,
        count: int | None,
    ) -> None:
        file = entry.newest
        # The selection only depends on the timestamp, so the file doesn't have to be read
        if file is not None and SampleTree([Sample(Value(None), _timestamp(file.modified))]).getSamples(start, end, count):
            # Remove all files of the node, since the others are hidden by the newest file
            for item in entry.files:
                os.remove(item.path)
        if entry.directory is None or (depth is not None and depth <= 0):
            return
        childDepth = None if depth is None else depth - 1
        for child in self._scan(entry.directory).values():
            try:
                self._deleteEntry(child, start, end, childDepth, count)
            except OSError as error:
                self._report("Failed to delete samples at %s: %s", entry.directory, error)
        if entry.directory != self.directory:
            self._removeIfEmpty(entry.directory)

    def _removeIfEmpty(self, directory: str) -> bool:
        """ Remove a directory, if it is empty """
        try:
            os.rmdir(directory)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            # Not empty
            return False

    # MARK: Paths

    def _directoryOf(self, path: Sequence[str]) -> str:
        """ The directory containing the children of a node """
        directory = self.directory
        for component in path:
            directory = os.path.join(directory, self._validName(component))
        return directory

    def _validName(self, component: str) -> str:
        """
        The name of a path component.

        Raises
        ------
        ValueError
            If the naming doesn't provide a valid name for the component
        """
        name = validDirectoryName(self.naming, component, ())
        if name is None:
            raise ValueError(f"No valid name for path component {component!r}")
        return name


# MARK: Conversion

def _timestamp(modified: int) -> Timestamp:
    """ The timestamp for a modification time (in nanoseconds since 1970), clamped to the supported range """
    try:
        return Timestamp.fromTimeIntervalSince1970(0) + timedelta(microseconds=(modified + 500) // 1000)
    except OverflowError:
        return Timestamp.fromTimeIntervalSince1970Clamped(modified / 1e9)


def _nanoseconds(time: Timestamp) -> int:
    """ The modification time (in nanoseconds since 1970) for a timestamp """
    delta = time - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000


def _encode(value: Value) -> bytes:
    """ The content of a file for a value """
    match value.value:
        case int() as number:
            return str(number).encode()
        case float() as number:
            return repr(number).encode()
        case str() as text:
            return text.encode()
        case bytes() as data:
            return data
        case None:
            return b""
        case _:
            raise ValueError(f"Values of type {value.type} can't be stored in files")


def _decode(data: bytes, type: ValueType) -> Value:
    """ The value of a file with the given type """
    match type:
        case ValueType.STRING:
            return Value(data.decode())
        case ValueType.INTEGER:
            return Value(int(data.decode().strip()))
        case ValueType.DOUBLE:
            return Value(float(data.decode().strip()))
        case ValueType.NONE:
            return Value(None)
        case _:
            return Value(data)
