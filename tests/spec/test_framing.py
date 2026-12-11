"""Sync byte framing decoder (Framing.md)."""

from soil.framing import SyncByteLengthFraming

from .helpers import SpecTest


class FramingDecoderTests(SpecTest):

    def framing(self, **kwargs) -> SyncByteLengthFraming:
        # Framing is an actor with a running task, which must be shut down
        framing = SyncByteLengthFraming(**kwargs)
        self.addAsyncCleanup(framing.shutdown)
        return framing

    async def testSyncSequenceSplitAcrossReadsAfterJunk(self):
        framing = self.framing()
        first = await framing.processStreamBytes(b"\x00\x00\x00\xAA")
        second = await framing.processStreamBytes(b"\x55\x00\x01Z")
        self.assertEqual(first + second, [b"Z"])

    async def testLongSyncSequenceSplitEverywhere(self):
        framing = self.framing(syncBytes=b"\x01\x02\x03")
        frame = await framing.encodeForStream(b"hello")
        for split in range(1, len(frame)):
            framing = self.framing(syncBytes=b"\x01\x02\x03")
            data = b"junkjunk" + frame
            out = await framing.processStreamBytes(data[: 8 + split])
            out += await framing.processStreamBytes(data[8 + split:])
            self.assertEqual(out, [b"hello"], f"split at {split}")

    async def testManyFramesInOneReadWithSmallLimit(self):
        framing = self.framing(maxPayloadLength=100)
        payloads = [bytes([i]) * 50 for i in range(10)]
        stream = b"".join([await framing.encodeForStream(p) for p in payloads])
        self.assertEqual(await framing.processStreamBytes(stream), payloads)

    async def testHugeReadWithSmallLimitAndTrailingPartialFrame(self):
        framing = self.framing(maxPayloadLength=10)
        payloads = [bytes([i]) * 7 for i in range(200)]
        stream = b"".join([await framing.encodeForStream(p) for p in payloads])
        out = await framing.processStreamBytes(stream[:-5])
        out += await framing.processStreamBytes(stream[-5:])
        self.assertEqual(out, payloads)

    async def testPayloadMayContainSyncBytes(self):
        framing = self.framing()
        payload = b"\xAA\x55\x00\x01X"
        self.assertEqual(await framing.processStreamBytes(await framing.encodeForStream(payload)), [payload])

    async def testInvalidLengthResynchronises(self):
        framing = self.framing(maxPayloadLength=4)
        good = await framing.encodeForStream(b"ok")
        out = await framing.processStreamBytes(b"\xAA\x55\xFF\xFF" + good)
        self.assertEqual(out, [b"ok"])
