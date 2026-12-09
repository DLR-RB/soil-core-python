from typing import override

from ..utils import Actor, ByteRingBuffer
from .error import FramingError
from .framing import StreamFraming


class SyncByteLengthFraming(Actor, StreamFraming):
    """
    A framing implementation that uses sync bytes followed by a 2-byte
    length field to package messages into frames.

    Note:
        The maximum payload size is 65,535 bytes, which is the largest
        value that fits in the 2-byte length field.
    """

    def __init__(
        self,
        syncBytes: bytes | bytearray = b"\xAA\x55",
        maxPayloadLength: int = 65_535,
    ):
        """
        Create a framing processor.

        The internal receive buffer is sized to hold two complete frames,
        plus one additional byte.

        Args:
            syncBytes: The sync bytes identifying the start of each frame.
            maxPayloadLength: The maximum permitted payload size
                (0 < length <= 65,535).
        """
        Actor.__init__(self)

        if not syncBytes:
            raise ValueError("syncBytes cannot be empty")

        if maxPayloadLength <= 0:
            raise ValueError("maxPayloadLength must be > 0")

        if maxPayloadLength > 65_535:
            raise ValueError("maxPayloadLength must be <= 65,535")

        # The bytes identifying the start of a frame.
        self.syncBytes = bytes(syncBytes)

        # The maximum permitted payload size.
        self.maxPayloadLength = maxPayloadLength

        # The total header size (sync bytes + 2-byte length).
        self._headerSize = len(self.syncBytes) + 2

        # Ensure the ring buffer can hold two complete frames.
        ringBufferSize = (
            (maxPayloadLength + len(self.syncBytes) + 2) * 2
        ) + 1

        # Ring buffer holding received stream bytes.
        self._ring = ByteRingBuffer(ringBufferSize, overwriteWhenFull=False)

    @property
    def bufferedBytes(self) -> int:
        """
        The number of bytes currently stored in the receive buffer.
        """
        return self._ring.count

    # MARK: StreamFraming

    @override
    async def encodeForStream(self, message: bytes) -> bytes:
        """
        Add framing information (sync bytes and payload length) to a
        message, making it suitable for transmission over a binary stream.

        Args:
            message: The message to frame.

        Returns:
            The framed message.

        Raises:
            FramingError: If the payload exceeds the configured maximum.
        """
        message = bytes(message)

        if len(message) > self.maxPayloadLength:
            raise FramingError(FramingError.Code.payloadTooLarge)

        length = len(message)

        return (
            self.syncBytes
            + length.to_bytes(2, "big")
            + message
        )

    @override
    async def processStreamBytes(self, data: bytes) -> list[bytes]:
        """
        Process received bytes, and extract the payloads of all complete frames.

        Incomplete frames are kept until the missing bytes arrive.
        Bytes that can't be part of a frame are discarded.

        Large inputs are processed in parts that fit into the buffer, so that
        buffered bytes of an incomplete frame are never overwritten.

        Parameters
        ----------
        data:
            The bytes received from the stream.

        Returns
        -------
        list[bytes]
            The payloads of the complete frames, in the order received.
        """
        messages: list[bytes] = []
        view = memoryview(bytes(data))

        while len(view) > 0:
            # After extracting all frames, the buffer holds less than one frame,
            # so there is always space for the next part.
            space = self._ring.capacity - self._ring.count
            part = view[:space]
            view = view[len(part):]
            self._ring.writeContentsOf(part)
            messages.extend(self._extractFrames())

        return messages

    def _extractFrames(self) -> list[bytes]:
        """ Extract all complete frames from the buffer """
        messages: list[bytes] = []
        syncLength = len(self.syncBytes)

        while True:
            # Find the sync sequence.
            syncOffset = self._ring.findSequence(self.syncBytes)

            if syncOffset is None:
                # No sync sequence exists in the buffer, so discard everything,
                # except for the bytes at the end that may be the start of the sync sequence
                self._ring.discard(self._ring.count - self._partialSyncLength())
                break

            # Discard bytes preceding the sync sequence.
            if syncOffset > 0:
                self._ring.discard(syncOffset)

            # Need enough bytes for the complete frame header.
            if self._ring.count < self._headerSize:
                break

            # Read the payload length.
            msb = self._ring.peek(syncLength)
            lsb = self._ring.peek(syncLength + 1)
            length = (msb << 8) | lsb

            # Invalid length. Discard one byte and continue searching
            # for a valid frame.
            if length > self.maxPayloadLength:
                self._ring.discard(1)
                continue

            # Wait for the complete payload.
            if self._ring.count < self._headerSize + length:
                break

            # Skip the header.
            self._ring.discard(self._headerSize)

            # Read the payload.
            messages.append(self._ring.read(length))

        return messages

    def _partialSyncLength(self) -> int:
        """
        The length of the longest sequence at the end of the buffer
        that matches the start of the sync bytes (but is not the complete sequence).
        """
        longest = min(self._ring.count, len(self.syncBytes) - 1)
        for length in range(longest, 0, -1):
            start = self._ring.count - length
            if all(self._ring.peek(start + i) == self.syncBytes[i] for i in range(length)):
                return length
        return 0
