from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol, Self

from .convertible import SampleTreeConvertible, ValueConvertible
from .path import Path, normalizeName
from .sample import Sample
from .timestamp import Timestamp
from .value import AnyValue, Value


class SampleTree:
    """
    A tree structure containing samples.

    Each node stores a list of samples and children indexed by path component.
    """

    def __init__(self, samples: list[Sample] | None = None, children: dict[str, SampleTree] | None = None) -> None:
        """
        Create a tree with samples and children.

        Parameters
        ----------
        samples:
            The samples at the root node. The list is copied, and of several samples
            with the same timestamp only the last one is kept.
        children:
            The child nodes of the tree, indexed by path component.

        Note: Defaults are None, because otherwise the same list or dict would be assigned to all objects.
        """
        self._samples: list[Sample] = list()
        if samples is not None:
            self._appendOrReplace(samples)
        # Names that are equivalent are the same child, the last one wins
        self._children: dict[str, SampleTree] = (
            {normalizeName(name): child for name, child in children.items()}
            if children is not None else dict()
        )

    @property
    def samples(self) -> list[Sample]:
        """
        The samples at this tree node.
        """
        return self._samples

    @property
    def children(self) -> dict[str, SampleTree]:
        """
        The child nodes of the tree, indexed by path component.
        """
        return self._children

    # MARK: Construction

    @classmethod
    def create(cls, samples: list[Sample] | None = None, children: dict[str, SampleTree] | None = None) -> Self:
        """
        Create a tree with samples and children.
        """
        return cls(samples, children)

    @property
    def isEmpty(self) -> bool:
        """
        Indicate whether the tree contains any samples.

        Child nodes are included in the check.

        Returns
        -------
        bool
            True if neither this node nor any descendant node
            contains samples.
        """
        if self._samples:
            return False
        return all(child.isEmpty for child in self._children.values())

    @classmethod
    def empty(cls) -> Self:
        """
        Create an empty tree.
        """
        return cls.create()

    @classmethod
    def ofSample(cls, sample: Sample, children: dict[str, SampleTree] | None = None) -> Self:
        """
        Create a tree with a sample at the root.

        Parameters
        ----------
        sample:
            The sample at the root.
        children:
            Child nodes indexed by path component.

        Returns
        -------
        Self
            A tree containing the provided sample.
        """
        return cls.create([sample], children)

    @classmethod
    def ofValue(cls, value: ValueConvertible, timestamp: Timestamp | None = None, children: dict[str, SampleTree] | None = None) -> Self:
        """
        Create a tree with a value at the root.

        Parameters
        ----------
        value:
            The value at the root.
        timestamp:
            Optional timestamp associated with the value.
        children:
            Child nodes indexed by path component.

        Returns
        -------
        Self
            A tree containing a single sample at the root.
        """
        return cls.ofSample(Sample(value, timestamp), children)

    # MARK: Properties

    @property
    def newestSample(self) -> Sample | None:
        """
        The most recent sample at this node.

        Only samples at this node are considered,
        not those of descendant nodes.

        Returns
        -------
        Sample | None
            The sample with the latest timestamp, or None
            if no samples exist at this node.
        """
        if not self.samples:
            return None
        return max(self.samples)

    @property
    def currentSample(self) -> Sample | None:
        """
        The sample whose timestamp is closest to the current time
        without being in the future.

        Samples without timestamps are treated as current and
        returned immediately.

        Returns
        -------
        Sample | None
            The best matching sample.
        """
        now = Timestamp.current()
        result: Sample | None = None

        for sample in self.samples:
            timestamp = sample.timestamp

            if timestamp is None:
                return sample

            if timestamp > now:
                continue

            if (
                result is not None
                and result.timestamp is not None
                and result.timestamp > timestamp
            ):
                continue

            result = sample

        return result

    @property
    def numberOfNodesWithSamples(self) -> int:
        """
        The number of nodes in the subtree (including this node)
        that contain at least one sample.

        Returns
        -------
        int
            The count of nodes holding samples.
        """
        count = 1 if self.samples else 0
        for child in self.children.values():
            count += child.numberOfNodesWithSamples
        return count

    @property
    def totalNumberOfSamples(self) -> int:
        """
        The total number of samples across this node
        and all descendant nodes.

        Returns
        -------
        int
            The cumulative sample count of the subtree.
        """
        total = len(self.samples)
        for child in self.children.values():
            total += child.totalNumberOfSamples
        return total

    @property
    def currentValue(self) -> Value | None:
        """
        The value of the current sample.

        Returns
        -------
        Value | None
            The value associated with ``currentSample``.
        """
        sample = self.currentSample
        return None if sample is None else sample.value

    # MARK: Access

    def containedTree(self) -> tuple[Path, SampleTree]:
        """
        Find the first meaningful subtree.

        Traverses down chains of single-child nodes until a node
        containing samples or multiple children is encountered.

        Returns
        -------
        Tuple[Path, SampleTree]
            The path to the subtree and the subtree itself.
        """
        path = Path()
        current: SampleTree = self

        while (
            not current.samples
            and len(current.children) == 1
        ):
            name, child = next(iter(current.children.items()))
            path.append(name)
            current = child

        return path, current

    def containedTreeAtPath(self, path: Path) -> tuple[Path, SampleTree]:
        """
        Find the first meaningful subtree, and combine it with a given path.

        Traverses down chains of single-child nodes until a node
        containing samples or multiple children is encountered.

        Returns
        -------
        Tuple[Path, SampleTree]
            The full path to the subtree and the subtree itself.
        """
        subPath, tree = self.containedTree()
        return path.appending(subPath), tree

    def isEqualTo(self, other: SampleTree) -> bool:
        """
        Compare two trees recursively.

        Parameters
        ----------
        other:
            The tree to compare against.

        Returns
        -------
        bool
            True if the trees contain identical samples and
            child structures.
        """
        if self.samples != other.samples:
            return False

        if len(self.children) != len(other.children):
            return False

        for name, child in self.children.items():
            otherChild = other.children.get(name)

            if otherChild is None:
                return False

            if not child.isEqualTo(otherChild):
                return False

        return True

    def describe(
        self,
        indentLevel: int = 0,
        indent: str = "  ",
    ) -> list[str]:
        """
        Produce a multi-line tree description.

        Parameters
        ----------
        indentLevel:
            Initial indentation level.
        indent:
            Indentation string.

        Returns
        -------
        list[str]
            Lines describing the tree.
        """
        baseIndent = indent * indentLevel
        result: list[str] = []

        if self.samples:
            sampleIndent = baseIndent + indent

            result.append(baseIndent + "samples:")

            for sample in self.samples:
                result.append(sampleIndent + str(sample))

        if self.children:
            childIndent = baseIndent + indent

            result.append(baseIndent + "children:")

            for name, child in self.children.items():
                result.append(f"{childIndent}{name}:")
                result.extend(
                    child.describe(
                        indentLevel=indentLevel + 2,
                        indent=indent,
                    )
                )

        return result

    def __str__(self) -> str:
        """
        Return a human-readable description of the tree.
        """
        return "\n".join(self.describe())

    def __eq__(self, other: object) -> bool:
        """
        Compare two sample trees.
        """
        if not isinstance(other, SampleTree):
            return False

        return self.isEqualTo(other)

    # MARK: Write/History

    def insert(self, samples: list[Sample], path: Path) -> None:
        """
        Insert samples into the tree.
        - Parameter samples: The samples to add
        - Parameter path: The path within this tree where the samples are added.
        - Note: Samples with an existing timestamp replace the old sample. Others are appended without sorting.
        """
        self.findOrCreateNode(path)._appendOrReplace(samples)

    def mergeAtPath(self, tree: SampleTree | SampleTreeConvertible, path: Path) -> None:
        """
        Insert a tree into this tree.
        - Parameter tree: The tree to add
        - Parameter path: The path within this tree where the tree is added.
        - Note: Samples with an existing timestamp replace the old sample. Others are appended without sorting.
        """
        self.findOrCreateNode(path).merge(tree)

    def merge(self, tree: SampleTree | SampleTreeConvertible) -> None:
        """
        Insert a tree into this tree.
        - Parameter tree: The tree to add
        - Note: Samples with an existing timestamp replace the old sample. Others are appended without sorting.
        """

        tree = asTree(tree)
        self._appendOrReplace(tree.samples)
        for name, child in tree.children.items():
            node = self.child(name)
            node.merge(child)

    def _appendOrReplace(self, samples: list[Sample]) -> None:
        """
        Add samples to this node without sorting.

        A sample replaces an existing one with the same timestamp, keeping its position.
        All samples without a timestamp count as having the same timestamp.
        """
        if not samples:
            return
        indices = {sample.timestamp: index for index, sample in enumerate(self.samples)}
        for sample in samples:
            index = indices.setdefault(sample.timestamp, len(self.samples))
            if index == len(self.samples):
                self.samples.append(sample)
            else:
                self.samples[index] = sample

    def child(self, name: str) -> SampleTree:
        """
        Select a child of this node with a given name.

        The child will be created, if it doesn't exist.
        This function is used for write operations.
        - Parameter name: The name of the child.
        - Returns: The node of the child.
        """
        name = normalizeName(name)
        child = self._children.get(name)
        if child is None:
            child = SampleTree()
            self._children[name] = child
        return child

    def childWithValue(self, name: str, value: ValueConvertible) -> SampleTree:
        """
        Select a child of this node with a given name, and insert a value as a new sample.

        The child will be created, if it doesn't exist.
        This function is used for write operations.

        - Parameter name: The name of the child.
        - Parameter value: The value to insert into the child (accepted as ValueConvertible, stored as Value).
        - Returns: The node of the child.
        """
        child = self.child(name)
        child.insertSampleIntoHistory(Sample(value, Timestamp.current()))
        return child

    def save(self, tree: SampleTree | SampleTreeConvertible) -> None:
        """
        Save a tree at this node.

        Inserts all samples of the tree root, and recurses into the children to store the full tree.
        - Parameter tree: The tree to save for this node.
        """

        tree = asTree(tree)
        self.saveSamples(tree.samples)

        # Recurse into the tree to store all samples
        for name, subTree in tree.children.items():
            self.child(name).save(subTree)

    def saveSamples(self, samples: list[Sample]) -> None:
        """
        Save samples at this node.
        - Parameter samples: The samples to save for this node.
        """
        for sample in samples:
            self.insertSampleIntoHistory(sample.withTimeSet())

    def insertSampleIntoHistory(self, sample: Sample) -> None:
        """
        Insert a single sample into the history at this node.

        The sample is inserted at the correct index to keep the array sorted.
        An existing sample with the same timestamp is replaced.
        - Parameter sample: The sample to insert
        """
        # We assume that most new values will be recent, so check the last value first
        if len(self.samples) == 0 or self.samples[-1] < sample:
            self.samples.append(sample)
            return
        # Do a binary search for the first sample which is not older
        index = partitioningIndex(self.samples, lambda x: not (x < sample))
        if sample < self.samples[index]:
            self.samples.insert(index, sample)
        else:
            self.samples[index] = sample

    # MARK: Retrieval

    def tree(self,
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        limitPerNode: int | None = None
    ) -> SampleTree:
        """
        Construct a tree in a provided interval with a maximum depth.

        The samples of each node are selected and ordered as described in `getSamples`.
        - Parameter start: The start of the requested interval (exclusive)
        - Parameter end: The end of the requested interval (inclusive)
        - Parameter depth: The number of levels in the sub-tree to include
        - Parameter limitPerNode: The maximum number of samples to return for each node (`0` returns only the nodes)
        """
        samples = self.getSamples(start, end, limitPerNode)

        # Only return the samples, if depth is reached
        if depth == 0:
            return SampleTree(samples)

        newDepth = depth - 1 if depth is not None else None
        children: dict[str, SampleTree] = dict()

        for name, child in self._children.items():
            children[name] = child.tree(start, end, newDepth, limitPerNode)

        return SampleTree(samples, children)

    def getSamples(self, start: Timestamp | None, end: Timestamp | None, limit: int | None) -> list[Sample]:
        """
        Provides the samples in a given date range for this node.

        The selection and the order of the result is:
        - no `start`, no `end`: all samples, descending (newest first)
        - `start` only: `start < t`, ascending (oldest first)
        - `end` only: `t <= end`, descending
        - `start < end`: `start < t <= end`, ascending
        - `start > end`: `end <= t < start`, descending
        - `start == end`: no samples

        Samples without a timestamp are treated as having the timestamp "end of time".
        The `limit` is applied in the order of the result, so `limit = 1` without
        `start` and `end` returns the newest sample.

        - Parameter start: The start of the requested interval (exclusive)
        - Parameter end: The end of the requested interval (inclusive)
        - Parameter limit: The maximum number of samples to return (defaults to `None`, e.g. no limit)
        """
        lower, upper, descending = self._interval(start, end)
        if descending:
            return self.selectDescending(lower, upper, limit)
        return self.selectAscending(lower, upper, limit)

    def _interval(self, start: Timestamp | None, end: Timestamp | None) -> tuple[int, int, bool]:
        """
        The indices (lower inclusive, upper exclusive) of the selected samples in the sorted
        history, and whether the selection is in descending order.
        """
        if start is None:
            if end is None:
                return 0, len(self._samples), True
            return 0, self._firstIndexAfter(end), True

        if end is None:
            return self._firstIndexAfter(start), len(self._samples), False

        if start >= end:
            # Reverse order requested: `end <= t < start`
            # (start is exclusive and end is inclusive, so this case is treated differently)
            return self._firstIndexNotBefore(end), self._firstIndexNotBefore(start), True

        return self._firstIndexAfter(start), self._firstIndexAfter(end), False

    def selectAscending(self, start: int, end: int, limit: int | None) -> list[Sample]:
        """
        Select all samples between two indices in storage (ascending) order, limited to a maximum count.
        - Parameter start: The lower index (inclusive)
        - Parameter end: The upper index (exclusive)
        - Parameter limit: The optional limit, applied from the lower end of the range
        """
        # Move the end index if the range needs to be limited
        limitedEndIndex: int = end
        if limit is not None:
            limitedEndIndex = min(end, start + limit)
        return list(self._samples[start:limitedEndIndex])

    def selectDescending(self, start: int, end: int, limit: int | None) -> list[Sample]:
        """
        Select all samples between two indices in reverse (descending) order, limited to a maximum count.

        - Note: The lower bound is inclusive, while the upper bound is exclusive.
        - Parameter start: The lower index (inclusive)
        - Parameter end: The upper index (exclusive)
        - Parameter limit: The optional limit, applied from the upper end of the range
        """
        # Move the lower index if the range needs to be limited
        limitedLowerIndex = start
        if limit is not None:
            limitedLowerIndex = max(start, end - limit)
        # Reverse the subsequence, because the order is expected to be descending
        return list(reversed(self._samples[limitedLowerIndex:end]))

    def _firstIndexAfter(self, date: Timestamp) -> int:
        """ Return the history index of the first element later than the given date """
        # A sample without a timestamp is at the end of time, so it is later than every date
        return partitioningIndex(self.samples, lambda a: a.timestamp is None or a.timestamp > date)

    def _firstIndexNotBefore(self, date: Timestamp) -> int:
        """ Return the history index of the first element that is not earlier than the given date """
        return partitioningIndex(self.samples, lambda a: a.timestamp is None or a.timestamp >= date)

    # MARK: Deletion

    def delete(self, start: Timestamp | None, end: Timestamp | None, depth: int | None, count: int | None = None) -> None:
        """
        Recursively delete samples in an interval, with a maximum depth.

        The samples are selected as described in `getSamples`.
        - Parameter start: The start of the interval to delete (exclusive)
        - Parameter end: The end of the interval to delete (inclusive)
        - Parameter depth: The number of levels to include for deletion below this node
        - Parameter count: The maximum number of samples to delete for each node, in the order of the selection (`None` deletes all)
        """
        # Delete samples at this node
        self.deleteSamples(start, end, count)

        if depth == 0:
            return

        # Recurse to delete child samples
        newDepth = depth - 1 if depth is not None else None
        for child in self._children.values():
            child.delete(start, end, newDepth, count)

    def deleteSamples(self, start: Timestamp | None, end: Timestamp | None, count: int | None = None) -> None:
        """
        Delete the samples at the current node that match the interval.

        The samples are selected and ordered as in `getSamples`. If `count` is set,
        then only the first `count` samples in that order are deleted.
        - Parameter start: The start of the interval to delete (exclusive)
        - Parameter end: The end of the interval to delete (inclusive)
        - Parameter count: The maximum number of samples to delete
        """
        lower, upper, descending = self._interval(start, end)
        if count is not None:
            if descending:
                lower = max(lower, upper - count)
            else:
                upper = min(upper, lower + count)
        if lower < upper:
            del self._samples[lower:upper]

    # MARK: Children

    def findOrCreateNode(self, path: Path) -> SampleTree:
        """
        Find an existing node, or create it in the tree.

        Used when inserting a subscription or exclusion.
        - Parameter path: The path to the node.
        - Returns: The final node corresponding to the path
        """
        node = self
        for component in path:
            node = node.child(component)
        return node

    def createChild(self, name: str) -> SampleTree:
        """
        Create a new empty child node with the given name.

        Unlike ``child``, this method does not check whether
        a child with that name already exists and will overwrite it.

        Parameters
        ----------
        name:
            The path component name for the new child node.

        Returns
        -------
        SampleTree
            The newly created child node.
        """
        child = SampleTree()
        self._children[normalizeName(name)] = child
        return child

    def add(self, child: SampleTree, name: str) -> None:
        """
        Attach an existing tree as a child of this node.

        If a child with the same name already exists, it is replaced.

        Parameters
        ----------
        child:
            The tree to attach.
        name:
            The path component name under which the tree is stored.
        """
        self._children[normalizeName(name)] = child

    def existingNode(self, path: Path) -> SampleTree | None:
        """
        Get a node for a path below the current node, if it exists.

        This function is used for read and delete operations, and does not create any new nodes.
        - Parameter path: The path to select within the tree.
        - Returns: The node at the path, if it exists.
        """
        current: SampleTree = self
        for name in path:
            child = current.existingChild(name)
            if child is None:
                return None
            current = child
        return current

    def existingChild(self, name: str) -> SampleTree | None:
        """
        Select a child of this node by name without creating it.

        This is the read-only counterpart to ``child``.

        Parameters
        ----------
        name:
            The path component name to look up.

        Returns
        -------
        SampleTree | None
            The child node, or None if no child with that name exists.
        """
        return self._children.get(normalizeName(name))

    def existingNodes(self, path: Path) -> list[SampleTree]:
        """
        Get all existing nodes in the tree on the way to a node corresponding to a path.
        - Note: Includes this node as the first element of the result
        - Parameter path: The path to the node.
        - Returns: All existing nodes along the path.
        """
        result: list[SampleTree] = [self]
        last = self
        for component in path:
            child = last.existingChild(component)
            if child is None:
                break
            result.append(child)
            last = child
        return result

    # MARK: Convenience functions

    def addChildValue(self, name: str, value: ValueConvertible | Value | AnyValue, timestamp: Timestamp | None = None) -> SampleTree:
        """
        Attach a new child node containing a single value, replacing any existing child with that name.
        """
        child = SampleTree.ofValue(asValue(value), timestamp)
        self._children[normalizeName(name)] = child
        return child

    def getChildValue(self, name: str) -> Value | None:
        """Get the current value of a child node, or None if no such child exists."""
        child = self.existingChild(name)
        return None if child is None else child.currentValue

    def addChildSamples(self, name: str, samples: list[Sample]) -> SampleTree:
        """Attach a new child node containing a list of samples, replacing any existing child with that name."""
        child = SampleTree(samples)
        self._children[normalizeName(name)] = child
        return child

    def getChildSamples(self, name: str) -> list[Sample] | None:
        """Get a copy of the samples of a child node, or None if no such child exists."""
        child = self.existingChild(name)
        return None if child is None else list(child.samples)

    def addSample(self, value: ValueConvertible | Value | AnyValue, timestamp: Timestamp | None = None) -> None:
        """Add a value to the history at this node as a new sample, keeping the history sorted."""
        self.insertSampleIntoHistory(Sample(asValue(value), timestamp))

    def valueAtPath(self, path: Path) -> Value | None:
        """Get the current value at a path, or None if the path does not exist."""
        node = self.existingNode(path)
        return None if node is None else node.currentValue

    def sampleAtPath(self, path: Path) -> Sample | None:
        """Get the current sample at a path, or None if the path does not exist."""
        node = self.existingNode(path)
        return None if node is None else node.currentSample

    def mergeChild(self, name: str, tree: SampleTree | SampleTreeConvertible) -> SampleTree:
        """Merge a tree into the child with the given name, creating the child if needed, and return that child."""
        child = self.child(name)
        child.merge(tree)
        return child

    @property
    def firstSample(self) -> Sample | None:
        """The oldest sample at this node (if the samples are sorted), or None if no samples exist."""
        return self.samples[0] if self.samples else None

    def getChildSample(self, name: str) -> Sample | None:
        """Get the current sample of a child node, or None if no such child exists."""
        child = self.existingChild(name)
        return None if child is None else child.currentSample

    def samplesAtPath(self, path: Path) -> list[Sample] | None:
        """Get a copy of the samples at a path, or None if the path does not exist."""
        node = self.existingNode(path)
        return None if node is None else list(node.samples)

    def findNodes(self, name: str) -> list[tuple[Path, SampleTree]]:
        """Find all nodes with the given name in this subtree, together with their paths."""
        result: list[tuple[Path, SampleTree]] = []

        def walk(node: SampleTree, prefix: Path) -> None:
            for childName, child in node.children.items():
                path = prefix.appending(childName)
                if childName == name:
                    result.append((path, child))
                walk(child, path)

        walk(self, Path())
        return result

    def nodesBelow(self, prefix: Path) -> list[tuple[Path, SampleTree]]:
        """List the node at a path prefix and all of its descendants, or an empty list if the prefix does not exist."""
        root = self.existingNode(prefix)
        if root is None:
            return []

        result: list[tuple[Path, SampleTree]] = []

        def walk(node: SampleTree, path: Path) -> None:
            result.append((path, node))
            for childName, child in node.children.items():
                walk(child, path.appending(childName))

        walk(root, prefix)
        return result


# MARK: CONVERTIBLE

def asTree(tree: SampleTree | SampleTreeConvertible) -> SampleTree:
    """
    Convert a SampleTreeConvertible into a SampleTree.

    SampleTrees are passed through unchanged.
    Use this at the entry point of functions that accept both.
    """
    if isinstance(tree, SampleTree):
        return tree
    return tree.toTree()

def asValue(value: ValueConvertible | Value | AnyValue) -> Value:
    """
    Convert the argument into a Value.
    """
    if isinstance(value, Value):
        return value
    if isinstance(value, ValueConvertible):
        return value.toValue()
    return Value(value)

def partitioningIndex[T](
    seq: Sequence[T],
    belongsInSecondPartition: Callable[[T], bool],
) -> int:
    """
    Returns the index of the first element for which
    belongsInSecondPartition(element) is True.

    Assumes seq is already partitioned according to the predicate.
    """
    lo, hi = 0, len(seq)

    while lo < hi:
        mid = (lo + hi) // 2
        if belongsInSecondPartition(seq[mid]):
            hi = mid
        else:
            lo = mid + 1
    return lo


class Comparable(Protocol):
    def __lt__(self, other: Comparable, /) -> bool: ...


def insertIntoSorted[T: Comparable](lst: list[T], value: T) -> int:
    """
    Inserts value into the sorted list lst.

    Returns the index at which value was inserted.
    """
    i = partitioningIndex(lst, lambda x: not (x < value))
    lst.insert(i, value)
    return i
