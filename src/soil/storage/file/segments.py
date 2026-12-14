"""
The segments of a node, which are the files containing its samples.
"""

import re
from dataclasses import dataclass
from math import floor

from ...data import Timestamp


def segmentKey(time: Timestamp) -> int:
    """
    The segment key of a timestamp, which is the number of full milliseconds since 1970.

    A segment contains all samples with keys between the key of the segment (inclusive)
    and the key of the next segment (exclusive).
    The function is monotonic, so the samples of the segments are in the same order as the segments.
    """
    # Subtracting and adding the reference date rounds like `Date` in Swift,
    # so that both implementations assign a timestamp to the same segment
    return floor(((time.timeIntervalSince1970 - 978307200.0) + 978307200.0) * 1000)


@dataclass(frozen=True)
class Segment:
    """ A file containing the samples of a node within an interval of time """

    key: int | None
    """ The start of the segment (see `segmentKey`), or `None` for the first segment, which has no lower bound """

    file: str
    """ The path of the file of the segment """


@dataclass(frozen=True)
class SegmentBounds:
    """ The interval covered by a segment, as segment keys """

    lower: int | None
    """ The lower bound (inclusive), or `None` for no lower bound """

    upper: int | None
    """ The upper bound (exclusive), or `None` for no upper bound """


def boundsOf(segments: list[Segment], index: int) -> SegmentBounds:
    """ The interval covered by a segment, which ends at the start of the next segment """
    upper = segments[index + 1].key if index + 1 < len(segments) else None
    return SegmentBounds(segments[index].key, upper)


class SampleRange:
    """
    The interval of a read or delete operation, used to select the affected segments.

    The bounds are compared using segment keys, which is conservative:
    A segment is only skipped (or fully deleted) if it certainly contains no samples outside (or inside) the interval.
    """

    def __init__(self, start: Timestamp | None, end: Timestamp | None) -> None:
        # Reversed intervals cover the same samples (except for the inclusive bound)
        if start is not None and end is not None and start > end:
            start, end = end, start
        self.lower = None if start is None else segmentKey(start)
        self.upper = None if end is None else segmentKey(end)

    def overlaps(self, bounds: SegmentBounds) -> bool:
        """ Check if the interval may contain samples of a segment """
        if self.upper is not None and bounds.lower is not None and self.upper < bounds.lower:
            return False
        return self.lower is None or bounds.upper is None or self.lower < bounds.upper

    def covers(self, bounds: SegmentBounds) -> bool:
        """ Check if the interval contains all possible samples of a segment """
        # The interval excludes samples at the lower bound, so all samples must have a larger key
        if self.lower is not None and (bounds.lower is None or self.lower >= bounds.lower):
            return False
        return self.upper is None or (bounds.upper is not None and self.upper >= bounds.upper)


class SegmentFileNames:
    """
    The file names of the segments of a node.

    The first segment uses the file name of the format (e.g. `samples.bin`).
    The other segments insert their start in seconds since 1970 before the extension
    (e.g. `samples-1764240000.123.bin`).
    """

    def __init__(self, fileName: str) -> None:
        self.firstSegmentName = fileName
        dot = fileName.rfind(".")
        if dot <= 0:
            dot = len(fileName)
        self._prefix = fileName[:dot] + "-"
        self._suffix = fileName[dot:]
        self._pattern = re.compile(
            re.escape(self._prefix) + r"(-?)([0-9]{1,16})\.([0-9]{3})" + re.escape(self._suffix)
        )

    def fileName(self, key: int | None) -> str:
        """ The file name of a segment """
        if key is None:
            return self.firstSegmentName
        seconds, milliseconds = divmod(abs(key), 1000)
        sign = "-" if key < 0 else ""
        return f"{self._prefix}{sign}{seconds}.{milliseconds:03d}{self._suffix}"

    def isSegmentName(self, name: str) -> bool:
        """ Check if a file name belongs to a segment """
        return name == self.firstSegmentName or self.key(name) is not None

    def key(self, name: str) -> int | None:
        """ The key of a segment after the first one, or `None` for other files """
        match = self._pattern.fullmatch(name)
        if match is None:
            return None
        sign, seconds, milliseconds = match.groups()
        key = int(seconds) * 1000 + int(milliseconds)
        if sign:
            key = -key
        # Reject non-canonical names (e.g. `01.000`, or `-0.000`)
        return key if self.fileName(key) == name else None
