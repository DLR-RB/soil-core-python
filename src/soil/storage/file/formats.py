"""
The formats of the samples files of `FileStorage`.
"""

from abc import ABC, abstractmethod
from math import isfinite
from struct import Struct
from typing import Protocol, override

from ...data import Sample, Timestamp, Value
from ...encoding.binary import BinaryEncoding
from ...encoding.json import JsonEncoding

_REFERENCE_DATE = 978307200.0
""" The seconds between 1970-01-01 and 2001-01-01, the reference date of Swift timestamps """

_HEADER = Struct("<dI")
""" The header of a binary sample: The timestamp and the byte count of the value """


class ValueEncoding(Protocol):
    """
    An encoding that converts values including their type to binary data and back.

    `BinaryEncoding`, `JsonEncoding` and `CompactJsonEncoding` satisfy this protocol.
    """

    def encodeValue(self, value: Value) -> bytes: ...

    def decodeValue(self, data: bytes) -> Value: ...


class SampleFileFormat(ABC):
    """
    The format of the samples files of `FileStorage`.

    A format converts the samples of a node to the content of a file, and back.
    Encoded samples must be independent of each other (no file header),
    so that new samples can be appended to an existing file:
    Decoding `encode(a) + encode(b)` must produce `a + b`.

    The library provides the following formats:
    - `BinarySampleFileFormat`: A compact binary format, stored in `samples.bin` (default)
    - `TextSampleFileFormat`: A text format with one sample per line, stored in `samples.txt`,
      intended for development and debugging
    """

    @property
    @abstractmethod
    def fileName(self) -> str:
        """
        The name of the samples file within each node directory.

        The name is reserved, and is never used as a directory name for a path component.
        """

    @abstractmethod
    def encode(self, samples: list[Sample]) -> bytes:
        """
        Encode samples for a samples file.

        Parameters
        ----------
        samples:
            The samples to encode, with timestamps set, sorted by ascending timestamp

        Returns
        -------
        The encoded samples, which are written to a new file, or appended to an existing file
        """

    @abstractmethod
    def decode(self, data: bytes) -> list[Sample]:
        """
        Decode the samples of a samples file.

        Samples which are not sorted are sorted by `FileStorage` after decoding.

        Parameters
        ----------
        data:
            The content of the samples file

        Raises
        ------
        ValueError
            If the data could not be decoded
        """


class BinarySampleFileFormat(SampleFileFormat):
    """
    A binary samples file format.

    Each sample consists of:
    - The timestamp (seconds since 2001-01-01) as an IEEE 754 double (little endian)
    - The byte count of the encoded value (unsigned 32 bit integer, little endian)
    - The value, in the tagged form of the value encoding

    The files are compatible with `BinarySampleFileFormat` of soil-core-swift.
    """

    def __init__(self, valueEncoding: ValueEncoding | None = None, fileName: str = "samples.bin") -> None:
        """
        Create a binary samples file format.

        Parameters
        ----------
        valueEncoding:
            The encoding of the values (defaults to `BinaryEncoding`)
        fileName:
            The name of the samples file within each node directory
        """
        self.valueEncoding: ValueEncoding = valueEncoding if valueEncoding is not None else BinaryEncoding()
        self._fileName = fileName

    @property
    @override
    def fileName(self) -> str:
        return self._fileName

    @override
    def encode(self, samples: list[Sample]) -> bytes:
        data = bytearray()
        for sample in samples:
            value = self.valueEncoding.encodeValue(sample.value)
            if len(value) > 0xFFFFFFFF:
                raise ValueError(f"The encoded value is too large ({len(value)} bytes)")
            data += _HEADER.pack(sample.time.timeIntervalSince1970 - _REFERENCE_DATE, len(value))
            data += value
        return bytes(data)

    @override
    def decode(self, data: bytes) -> list[Sample]:
        samples: list[Sample] = []
        index = 0
        while index < len(data):
            start = index + _HEADER.size
            if start > len(data):
                raise ValueError("The file ends within a sample")
            time, count = _HEADER.unpack_from(data, index)
            index = start + count
            if index > len(data):
                raise ValueError("The file ends within a sample")
            value = self.valueEncoding.decodeValue(data[start:index])
            samples.append(Sample(value, Timestamp.fromTimeIntervalSince1970Clamped(time + _REFERENCE_DATE)))
        return samples


class TextSampleFileFormat(SampleFileFormat):
    """
    A text samples file format, intended for development and debugging.

    Each line contains one sample: The timestamp (seconds since 1970), a space, and the value
    in the tagged form of the value encoding, e.g. `1764240000.25 ["integer",5]` for `JsonEncoding`.
    Empty lines are ignored, and the samples are sorted when reading, so the files can be edited by hand.

    The value encoding must produce UTF-8 text without line breaks, e.g. `JsonEncoding` or `CompactJsonEncoding`.
    Values which can't be encoded as a single line of text are rejected.

    The files are compatible with `TextSampleFileFormat` of soil-core-swift.
    """

    def __init__(self, valueEncoding: ValueEncoding | None = None, fileName: str = "samples.txt") -> None:
        """
        Create a text samples file format.

        Parameters
        ----------
        valueEncoding:
            The encoding of the values (defaults to `JsonEncoding`)
        fileName:
            The name of the samples file within each node directory
        """
        self.valueEncoding: ValueEncoding = valueEncoding if valueEncoding is not None else JsonEncoding()
        self._fileName = fileName

    @property
    @override
    def fileName(self) -> str:
        return self._fileName

    @override
    def encode(self, samples: list[Sample]) -> bytes:
        data = bytearray()
        for sample in samples:
            value = self.valueEncoding.encodeValue(sample.value)
            # Raises a `UnicodeDecodeError` (a `ValueError`) if the value is not text
            value.decode()
            if b"\n" in value or b"\r" in value:
                raise ValueError("The value encoding did not produce a single line of text")
            data += repr(sample.time.timeIntervalSince1970).encode("ascii")
            data += b" " + value + b"\n"
        return bytes(data)

    @override
    def decode(self, data: bytes) -> list[Sample]:
        samples: list[Sample] = []
        for number, line in enumerate(data.split(b"\n"), start=1):
            # Allow Windows line endings, and ignore empty lines
            line = line.removesuffix(b"\r")
            if not line.strip(b" "):
                continue
            timeText, separator, value = line.partition(b" ")
            if not separator:
                raise ValueError(f"Missing separator between timestamp and value in line {number}")
            try:
                time = float(timeText)
            except ValueError:
                raise ValueError(f"Invalid timestamp in line {number}") from None
            if not isfinite(time):
                raise ValueError(f"Invalid timestamp in line {number}")
            timestamp = Timestamp.fromTimeIntervalSince1970Clamped(time)
            samples.append(Sample(self.valueEncoding.decodeValue(value), timestamp))
        return samples
