"""
A persistent SOIL storage keeping all samples in files within a directory tree.
"""

import os
import shutil
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise
from typing import override

from ...components import Storage
from ...data import Path, Sample, SampleTree, Timestamp
from ...data.sampletree import asTree, partitioningIndex
from ...logging import Logger, NoLogger
from ...requests import CompletedRequest, Request
from .formats import BinarySampleFileFormat, SampleFileFormat, TextSampleFileFormat
from .naming import DirectoryNaming, EscapedDirectoryNaming
from .segments import SampleRange, Segment, SegmentFileNames, boundsOf, segmentKey

DEFAULT_MAXIMUM_FILE_SIZE = 1 << 20
""" The default maximum size of a samples file (1 MiB) """


@dataclass
class _AppendState:
    """ The state of the newest segment of a node, used to append samples """

    segment: Segment
    """ The newest segment """

    fileExists: bool = False
    """ Indicate if the file of the segment exists """

    fileSize: int = 0
    """ The size of the segment file """

    newest: Timestamp | None = None
    """ The timestamp of the newest sample in the segment, or `None`, if the segment has no samples """


class FileStorage(Storage):
    """
    A storage that keeps all samples in files within a directory tree.

    The storage follows the same semantics as `InMemoryStorage`, but persists the data to disk.
    Each node of the data tree is represented by a directory, and the samples of a node
    are stored (sorted by timestamp) in one or more files within the directory.
    The content and name of the files are defined by a `SampleFileFormat`.

        <directory>/
          samples.bin                    // Samples of the root path []
          room/
            samples.bin                  // Oldest samples of ["room"]
            samples-1764240000.123.bin   // Samples of ["room"] since 1764240000.123 (seconds since 1970)
            light/
              samples.bin                // Samples of ["room", "light"]

    The layout is compatible with `FileStorage` of soil-core-swift.

    ### Segments

    To limit the size of individual files, the samples of a node are split into segments,
    each covering an interval of time.
    The first segment uses the file name of the format, and contains all samples before the start of the second segment.
    The names of all other segments contain the time at which the segment starts,
    in seconds since 1970 with millisecond precision.
    Each segment contains all samples from its start (inclusive) until the start of the next segment (exclusive).
    Segments only start at full milliseconds, so samples within the same millisecond are always in the same segment.

    - New samples which are not older than the newest sample of a node are appended to the newest segment.
      A new segment is started if the samples would exceed the maximum file size.
    - Older samples are inserted into the segment covering their timestamp, which rewrites the segment.
      Segments exceeding the maximum file size are split into multiple segments of similar size.
    - Reading samples only reads the segments overlapping the requested interval,
      and stops early if the limit of samples per node is reached (e.g. when requesting the current value).
    - Deleting samples removes all segments completely within the deleted interval, without reading them,
      and only rewrites the segments at the boundaries of the interval.

    The maximum file size is a soft limit: Files may exceed it by the size of one sample,
    or if many samples share the same millisecond.

    ### Directory names

    Path components are converted to directory names by a `DirectoryNaming`.
    The default (`EscapedDirectoryNaming`) escapes special characters and uppercase letters,
    so that all components can be stored on all common file systems (e.g. `^room` for `Room`).
    Directories and files with names not produced by the naming (e.g. `.DS_Store`) are ignored.
    A directory without samples and child nodes is removed by deletions, including all ignored content.

    ### Synchronization

    All operations are performed synchronously, so the requests returned by `accept()` and `delete()`
    are already completed. Use `treeSync()` to read without `await`.
    Access from multiple threads is synchronized with an internal lock.

    Note: The functions of the storage don't raise errors. Errors (e.g. corrupted files, or failed writes)
    are reported to the logger.

    Note: The storage assumes exclusive access to the directory.
    Multiple storage instances (or processes) using the same directory may corrupt the data.

    Note: Splitting a segment writes multiple files, which is not atomic.
    If the process is terminated while splitting, some samples may be duplicated (but never lost).
    """

    def __init__(
        self,
        directory: str | os.PathLike[str],
        format: SampleFileFormat | None = None,
        naming: DirectoryNaming | None = None,
        maximumFileSize: int | None = DEFAULT_MAXIMUM_FILE_SIZE,
        logger: Logger | None = None,
    ) -> None:
        """
        Create a file storage.

        The directory is created when the first samples are stored.

        Parameters
        ----------
        directory:
            The root directory of the data tree
        format:
            The format of the samples files (defaults to `BinarySampleFileFormat`).
            The same format must be used every time the directory is opened.
        naming:
            The conversion between path components and directory names (defaults to `EscapedDirectoryNaming`).
            The same naming must be used every time the directory is opened.
        maximumFileSize:
            The maximum size of a samples file (in bytes), before samples are split into multiple files.
            Set to `None` to store all samples of a node in a single file.
            The size can be changed when opening the directory again, and applies to new and rewritten files.
        logger:
            The logger to report file system errors (`None` to ignore errors)
        """
        self.directory: str = os.path.abspath(os.fspath(directory))
        """ The root directory of the data tree """

        self.format: SampleFileFormat = format if format is not None else BinarySampleFileFormat()
        """ The format of the samples files """

        self.naming: DirectoryNaming = naming if naming is not None else EscapedDirectoryNaming()
        """ The conversion between path components and directory names """

        self.maximumFileSize: int | None = None if maximumFileSize is None else max(1, maximumFileSize)
        """ The maximum size of a samples file (in bytes), or `None`, if each node uses a single file """

        self._logger: Logger = logger if logger is not None else NoLogger()
        self._segmentNames = SegmentFileNames(self.format.fileName)
        # Includes the names of the default formats,
        # so that directories never collide with files written in another format
        self._reservedSegmentNames = [
            SegmentFileNames(name)
            for name in (self.format.fileName, BinarySampleFileFormat().fileName, TextSampleFileFormat().fileName)
        ]
        # The newest segment of each node that was written, to append samples without reading it
        self._appendStates: dict[str, _AppendState] = {}
        self._lock = threading.Lock()
        # The errors of the current operation, which are logged after releasing the lock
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
        Get the samples of a path and its descendants, without waiting.

        The parameters and the order of the samples are the same as for `tree()`.
        """
        limit = None if limitPerNode is None else max(0, limitPerNode)
        result = SampleTree()
        with self._operation():
            try:
                result = self._readTree(self._directoryOf(path), start, end, depth, limit)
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

        For each node, the samples are selected and ordered as described in `SampleTree.getSamples`
        (newest first without `start`).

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
            The maximum number of samples to return for each node, applied in sort order
        """
        return self.treeSync(path, start, end, depth, limitPerNode)

    # MARK: Receiver

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Save the samples of a tree at a path.

        Samples without a timestamp are stored with the current time.
        A sample replaces an existing sample with the same timestamp.
        """
        with self._operation():
            try:
                self._saveTree(asTree(tree), self._directoryOf(path))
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
        Delete data from the storage.

        Directories which become empty are removed.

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
            The maximum number of samples to delete for each node, in sort order (`None` deletes all matching samples)
        """
        limit = None if count is None else max(0, count)
        with self._operation():
            try:
                node = self._directoryOf(path)
                self._deleteTree(node, start, end, depth, limit)
                self._removeEmptyDirectories(node)
            except Exception as error:
                self._report("Failed to delete samples at %s: %s", str(path), error)
        return CompletedRequest()

    # MARK: Errors

    @contextmanager
    def _operation(self) -> Iterator[None]:
        """
        Hold the lock while performing an operation, and log its errors afterwards.

        The lock is released first, since the logger may write into this storage.
        """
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
        """ Remember an error of the current operation """
        self._errors.append((message, subject, error))

    # MARK: Reading

    def _readTree(
        self,
        node: str,
        start: Timestamp | None,
        end: Timestamp | None,
        depth: int | None,
        limit: int | None,
    ) -> SampleTree:
        """ Read the tree of a node directory """
        samples: list[Sample] = []
        children: dict[str, SampleTree] = {}
        try:
            samples = self._readSamples(node, start, end, limit)
            if depth is None or depth > 0:
                childDepth = None if depth is None else depth - 1
                for name, child in self._childDirectories(node).items():
                    children[name] = self._readTree(child, start, end, childDepth, limit)
        except OSError as error:
            self._report("Failed to read node at %s: %s", node, error)
        return SampleTree(samples, children)

    def _readSamples(
        self,
        node: str,
        start: Timestamp | None,
        end: Timestamp | None,
        limit: int | None,
    ) -> list[Sample]:
        """
        Select the samples of a node according to the `Provider` sort and limit rules.

        Only the segments overlapping the interval are read, in the requested order,
        until the limit is reached. Segments which can't be read are skipped, and the error is logged.
        """
        segments = self._segments(node)
        interval = SampleRange(start, end)
        # Same rule as in `SampleTree.getSamples`
        isDescending = start is None or (end is not None and start >= end)
        indices = [index for index in range(len(segments)) if interval.overlaps(boundsOf(segments, index))]
        if isDescending:
            indices.reverse()
        # The segments are disjoint and sorted, so the selections of the segments can be concatenated
        result: list[Sample] = []
        for index in indices:
            if limit is not None and len(result) >= limit:
                break
            try:
                remaining = None if limit is None else limit - len(result)
                result += self._readSegment(segments[index]).getSamples(start, end, remaining)
            except Exception as error:
                self._report("Failed to read samples at %s: %s", segments[index].file, error)
        return result

    def _readSegment(self, segment: Segment) -> SampleTree:
        """
        Read the samples of a segment.

        Returns
        -------
        A node containing the samples of the segment, sorted by ascending timestamp

        Raises
        ------
        OSError, ValueError
            If the file could not be read or decoded
        """
        with open(segment.file, "rb") as file:
            data = file.read()
        # Files may be edited by hand, so sort them. The sort is stable, and samples with an existing
        # timestamp are appended to the files, so the tree keeps only the last one for each timestamp.
        return SampleTree(sorted(self.format.decode(data)))

    def _segments(self, node: str) -> list[Segment]:
        """ Get the segments of a node, sorted by their start """
        first: list[Segment] = []
        others: list[tuple[int, str]] = []
        for name in _listDirectory(node):
            if name == self._segmentNames.firstSegmentName:
                first.append(Segment(None, os.path.join(node, name)))
            elif (key := self._segmentNames.key(name)) is not None:
                others.append((key, name))
        return first + [Segment(key, os.path.join(node, name)) for key, name in sorted(others)]

    def _childDirectories(self, node: str) -> dict[str, str]:
        """ Get the existing child directories of a node, indexed by their path component """
        result: dict[str, str] = {}
        for name in sorted(_listDirectory(node)):
            # Skip the samples files, temporary files, and other files not created by the storage.
            # Also skip non-canonical names, which would map two directories to the same component.
            component = self.naming.componentForDirectoryName(name)
            if component is None or self._validDirectoryName(component) != name:
                continue
            child = os.path.join(node, name)
            if os.path.isdir(child):
                result[component] = child
        return result

    # MARK: Writing

    def _saveTree(self, tree: SampleTree, node: str) -> None:
        """ Save a tree at a node, and recurse into the children of the tree """
        self._saveSamples(tree.samples, node)
        for name, child in tree.children.items():
            try:
                self._saveTree(child, self._childDirectory(node, name))
            except Exception as error:
                self._report("Failed to save tree at %s: %s", node, error)

    def _saveSamples(self, newSamples: list[Sample], node: str) -> None:
        """ Insert samples into the segments of a node """
        if not newSamples:
            return
        try:
            encoded = [self._encode(sample) for sample in newSamples]
            # Reading the newest segment also fails for files which can't be decoded,
            # which are then not modified to prevent data loss
            state = self._appendState(node)
            # Append the samples if they are sorted, and not older than the existing samples
            samples = [sample for sample, _ in encoded]
            first = samples[0].time
            canAppend = not state.fileExists if state.newest is None else first >= state.newest
            if canAppend and all(a.time <= b.time for a, b in pairwise(samples)):
                self._append(encoded, state, node)
            else:
                self._appendStates.pop(node, None)
                self._insert(samples, node)
        except Exception as error:
            # The files may be partially written, so read them again on the next access
            self._appendStates.pop(node, None)
            self._report("Failed to save samples at %s: %s", node, error)

    def _encode(self, sample: Sample) -> tuple[Sample, bytes]:
        """
        Encode a new sample.

        The sample is decoded again, so that it is identical to the sample read from the file later.
        This ensures that segment boundaries are consistent with the stored timestamps.

        Returns
        -------
        The sample as it will be read from the file, together with its encoded data
        """
        data = self.format.encode([sample.withTimeSet()])
        decoded = self.format.decode(data)
        if len(decoded) != 1:
            raise ValueError(f"The format decoded an encoded sample to {len(decoded)} samples")
        return decoded[0], data

    def _appendState(self, node: str) -> _AppendState:
        """
        Get the state of the newest segment of a node.

        If the state is not known yet, then the newest segment is read to determine its newest sample.
        """
        state = self._appendStates.get(node)
        if state is not None:
            return state
        segments = self._segments(node)
        if not segments:
            # No samples yet, so start with the first segment
            return _AppendState(self._segment(None, node))
        segment = segments[-1]
        samples = self._readSegment(segment).samples
        newest = samples[-1].time if samples else None
        state = _AppendState(segment, True, os.path.getsize(segment.file), newest)
        self._appendStates[node] = state
        return state

    def _append(self, samples: list[tuple[Sample, bytes]], state: _AppendState, node: str) -> None:
        """
        Append samples to the newest segment of a node, and start new segments when the maximum file size is reached.

        The samples must be sorted, and not be older than the newest existing sample.
        """
        pending = bytearray()
        for sample, data in samples:
            key = segmentKey(sample.time)
            size = state.fileSize + len(pending)
            # Only start a new segment at a new millisecond, so that segments don't overlap
            if (
                self.maximumFileSize is not None
                and state.newest is not None
                and size > 0
                and size + len(data) > self.maximumFileSize
                and key > segmentKey(state.newest)
            ):
                self._appendData(pending, state, node)
                pending = bytearray()
                state = _AppendState(self._segment(key, node))
            pending += data
            state.newest = sample.time
        self._appendData(pending, state, node)
        self._appendStates[node] = state

    def _appendData(self, data: bytes | bytearray, state: _AppendState, node: str) -> None:
        """ Append data to the segment of an append state, or create the segment file """
        if not data:
            return
        if state.fileExists:
            # Don't create the file if it was removed externally
            with open(state.segment.file, "r+b") as file:
                file.seek(0, os.SEEK_END)
                file.write(data)
        else:
            os.makedirs(node, exist_ok=True)
            _writeAtomically(state.segment.file, data)
            state.fileExists = True
        state.fileSize += len(data)

    def _insert(self, samples: list[Sample], node: str) -> None:
        """ Insert samples into the segments covering their timestamps, and rewrite the affected segments """
        segments = self._segments(node)
        # Group the samples by the segment covering their timestamp.
        # Samples before the first segment are inserted into a new first segment (index -1).
        groups: dict[int, list[Sample]] = {}
        for sample in samples:
            key = segmentKey(sample.time)
            index = partitioningIndex(segments, lambda s, key=key: s.key is not None and s.key > key) - 1
            groups.setdefault(index, []).append(sample)
        for index, newSamples in sorted(groups.items()):
            segment = segments[index] if index >= 0 else self._segment(None, node)
            content = self._readSegment(segment) if index >= 0 else SampleTree()
            for sample in newSamples:
                content.insertSampleIntoHistory(sample)
            self._writeSegment(content.samples, segment, node)

    def _writeSegment(self, samples: list[Sample], segment: Segment, node: str) -> None:
        """
        Write the samples of a segment, or remove the segment, if no samples are left.

        If the samples exceed the maximum file size, then the segment is split into multiple segments of similar size.
        """
        if not samples:
            if os.path.exists(segment.file):
                os.remove(segment.file)
            return
        encoded = [self.format.encode([sample]) for sample in samples]
        totalSize = sum(len(data) for data in encoded)
        # Use chunks of similar size, so that inserting more samples doesn't immediately split a segment again
        chunkCount = 1
        if self.maximumFileSize is not None:
            chunkCount = max(1, -(-totalSize // self.maximumFileSize))
        chunkSize = totalSize // chunkCount
        chunks: list[tuple[int | None, bytearray]] = [(segment.key, bytearray())]
        for index, data in enumerate(encoded):
            # Only start a new segment at a new millisecond, so that segments don't overlap
            if chunkCount > 1 and index > 0 and len(chunks[-1][1]) >= chunkSize:
                key = segmentKey(samples[index].time)
                if key > segmentKey(samples[index - 1].time):
                    chunks.append((key, bytearray()))
            chunks[-1][1].extend(data)
        os.makedirs(node, exist_ok=True)
        # Write the new segments first, so that samples are duplicated instead of lost if the operation fails
        for key, content in chunks[1:]:
            _writeAtomically(self._segment(key, node).file, content)
        _writeAtomically(segment.file, chunks[0][1])

    # MARK: Deleting

    def _deleteTree(
        self,
        node: str,
        start: Timestamp | None,
        end: Timestamp | None,
        depth: int | None,
        limit: int | None,
    ) -> None:
        """
        Recursively delete the samples in an interval, with a maximum depth.

        Child directories which become empty are removed.
        """
        try:
            if limit is None:
                self._deleteSamples(node, start, end)
            else:
                self._deleteFirstSamples(node, start, end, limit)
            if depth is not None and depth <= 0:
                return
            childDepth = None if depth is None else depth - 1
            for child in self._childDirectories(node).values():
                self._deleteTree(child, start, end, childDepth, limit)
                self._removeIfEmpty(child)
        except OSError as error:
            self._report("Failed to delete samples at %s: %s", node, error)

    def _deleteSamples(self, node: str, start: Timestamp | None, end: Timestamp | None) -> None:
        """
        Delete the samples of a node in an interval.

        Segments completely within the interval are removed without reading them.
        """
        self._appendStates.pop(node, None)
        interval = SampleRange(start, end)
        segments = self._segments(node)
        for index, segment in enumerate(segments):
            bounds = boundsOf(segments, index)
            try:
                if interval.covers(bounds):
                    os.remove(segment.file)
                elif interval.overlaps(bounds):
                    content = self._readSegment(segment)
                    count = len(content.samples)
                    content.deleteSamples(start, end)
                    if len(content.samples) != count:
                        self._writeSegment(content.samples, segment, node)
            except Exception as error:
                self._report("Failed to delete samples at %s: %s", segment.file, error)

    def _deleteFirstSamples(self, node: str, start: Timestamp | None, end: Timestamp | None, limit: int) -> None:
        """
        Delete the first samples of a node in an interval, in the sort order of requests.

        The samples are selected as for a request with the same parameters,
        and removed from the segments containing them.
        """
        # Timestamps are unique within a node, so the selected samples are identified by their timestamps
        selected = {sample.timestamp for sample in self._readSamples(node, start, end, limit)}
        if not selected:
            return
        self._appendStates.pop(node, None)
        interval = SampleRange(start, end)
        segments = self._segments(node)
        for index, segment in enumerate(segments):
            if not interval.overlaps(boundsOf(segments, index)):
                continue
            try:
                samples = self._readSegment(segment).samples
                remaining = [sample for sample in samples if sample.timestamp not in selected]
                if len(remaining) != len(samples):
                    self._writeSegment(remaining, segment, node)
            except Exception as error:
                self._report("Failed to delete samples at %s: %s", segment.file, error)

    def _removeEmptyDirectories(self, node: str) -> None:
        """
        Remove the directory of a node and its ancestors, as long as they are empty.

        The root directory of the storage is never removed.
        """
        while node != self.directory and self._removeIfEmpty(node):
            node = os.path.dirname(node)

    def _removeIfEmpty(self, node: str) -> bool:
        """
        Remove the directory of a node, if it contains no samples and no child nodes.

        Returns
        -------
        `True`, if the directory was removed
        """
        try:
            if not os.path.isdir(node) or self._segments(node) or self._childDirectories(node):
                return False
            if os.path.islink(node):
                os.remove(node)
            else:
                # Also removes files not created by the storage, e.g. `.DS_Store`
                shutil.rmtree(node)
            return True
        except OSError as error:
            self._report("Failed to remove empty directory %s: %s", node, error)
            return False

    # MARK: Paths

    def _directoryOf(self, path: Path) -> str:
        """ The directory of a node """
        node = self.directory
        for component in path:
            node = self._childDirectory(node, component)
        return node

    def _childDirectory(self, node: str, component: str) -> str:
        """
        The directory of a child node.

        Raises
        ------
        ValueError
            If the naming doesn't provide a valid directory name for the component
        """
        name = self._validDirectoryName(component)
        if name is None:
            raise ValueError(f"No valid directory name for path component {component!r}")
        return os.path.join(node, name)

    def _validDirectoryName(self, component: str) -> str | None:
        """ Convert a path component to a directory name, if the name can be used for a node """
        name = self.naming.directoryName(component)
        if (
            not name
            or name.startswith(".")
            or any(separator and separator in name for separator in ("/", "\0", os.sep, os.altsep))
            or any(names.isSegmentName(name) for names in self._reservedSegmentNames)
        ):
            return None
        try:
            length = len(name.encode())
        except UnicodeEncodeError:
            return None
        return name if length <= 255 else None

    def _segment(self, key: int | None, node: str) -> Segment:
        """ A segment of a node """
        return Segment(key, os.path.join(node, self._segmentNames.fileName(key)))


# MARK: File system

def _listDirectory(directory: str) -> list[str]:
    """
    The names of the entries of a directory, or an empty list if the directory doesn't exist.

    Other errors are raised, so that a node which can't be read is not treated as empty.
    """
    try:
        return os.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _writeAtomically(file: str, data: bytes | bytearray) -> None:
    """ Replace a file, such that it always contains either the old or the new content """
    # The name starts with `.`, so that the file is ignored by the storage
    temporary = os.path.join(os.path.dirname(file), f".{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
        os.replace(temporary, file)
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
