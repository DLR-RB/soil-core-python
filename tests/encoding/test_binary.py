from math import inf, nan
from struct import pack
from unittest import TestCase

from soil.data import Path, Sample, Timestamp, Value, ValueType
from soil.data.sampletree import SampleTree
from soil.encoding.binary import BinaryEncoding
from soil.encoding.binary.decode import MessageDecoder, decodeMessage
from soil.encoding.binary.encode import MessageEncoder
from soil.messaging import Message


class BinaryTests(TestCase):

    def testTimestampsOutOfRange(self):
        def decode(start: float, end: float) -> Message:
            # A request with a start and end time
            return BinaryEncoding().decode(bytes([0x23]) + pack(">dd", start, end) + bytes([0]))

        message = decode(-1e300, 1e20)
        self.assertEqual(message.time, Timestamp(1, 1, 1))
        self.assertEqual(message.end, Timestamp(9999, 12, 31, 23, 59, 59, 999999))
        for invalid in (nan, inf, -inf):
            with self.assertRaises(ValueError):
                decode(invalid, 0)

    def _roundTrip(self, message: Message) -> Message:
        encoding = BinaryEncoding()

        data = encoding.encode(message)
        decoded = encoding.decode(data)

        if decoded == message:
            return decoded
        self.fail(f"Decoded message doesn't match the original:\n{message}\n\nis not equal to:\n\n{decoded}")

    def testUnsignedEncoding(self):

        def roundTrip(expected: int):
            encoder = MessageEncoder()
            encoder.encodeUnsignedInt(expected)
            encoded = encoder.bytes
            decoder = MessageDecoder(encoded)
            actual = decoder.decodeUnsignedInt()
            self.assertEqual(expected, actual)

        roundTrip(0)
        roundTrip(123)
        roundTrip(234)
        roundTrip(666666)

        roundTrip(127)
        roundTrip(128)

        roundTrip(16383)
        roundTrip(16384)

        roundTrip(0xFFFFFFFFFFFFFFFF)

    def testSignedEncoding(self):

        def roundTrip(expected: int):
            encoder = MessageEncoder()
            encoder.encodeSignedInt(expected)
            encoded = encoder.bytes
            decoder = MessageDecoder(encoded)
            actual = decoder.decodeSignedInt()
            self.assertEqual(expected, actual)

        roundTrip(0)
        roundTrip(123)
        roundTrip(-123)
        roundTrip(234)
        roundTrip(-234)
        roundTrip(666666)
        roundTrip(-666666)

        roundTrip(127)
        roundTrip(-127)
        roundTrip(128)
        roundTrip(-128)

        roundTrip(16383)
        roundTrip(-16383)
        roundTrip(16384)
        roundTrip(-16384)

        roundTrip(9223372036854775807)
        roundTrip(-9223372036854775808) 


    def testStringEncoding(self):
        expected = "abc"
        encoder = MessageEncoder()
        encoder.encodeString(expected)
        encoded = encoder.bytes
        decoder = MessageDecoder(encoded)
        actual = decoder.decodeString()
        self.assertEqual(expected, actual)

    def testBasicValueMessage(self):
        message = Message.value(Value(123), Path.of("some", "path"), Timestamp.current())
        self._roundTrip(message)

    def testMultipleSamples(self):
        now = Timestamp.current()
        samples = [Sample(Value(123), now), Sample(Value(3.14), now.adding(10.0))]
        message = Message.samples(samples, Path.of("some", "path"))
        self._roundTrip(message)

    def testMessageWithData(self):
        data = b'hello'
        message = Message.value(Value(data), Path.of("more", "data"))
        self._roundTrip(message)

    def testTree(self):
        now = Timestamp.current()
        data = SampleTree(
            samples = [Sample(Value("val"), now)],
            children = {
                "child" : SampleTree.ofValue(Value(234), now.adding(1.0), {
                    "nested" : SampleTree.ofValue(Value(123), now.adding(2.0))
                })
            }
        )
        message = Message.tree(data, Path.of("some", "path"))
        self._roundTrip(message)


        now = Timestamp.current()
        data = SampleTree(samples=[Sample(Value(i), now.adding(i)) for i in range(15)])
        message = Message.tree(data, Path.of("some", "path"))
        self._roundTrip(message)

        now = Timestamp.current()
        data = SampleTree(children={
            f"child{i}": SampleTree.ofValue(Value(i), now) for i in range(15)
        })
        message = Message.tree(data, Path.of("some", "path"))
        self._roundTrip(message)

        data = SampleTree()
        message = Message.tree(data, Path.of("some", "path"))
        self._roundTrip(message)

        now = Timestamp.current()
        data = SampleTree(
            samples=[Sample(Value(i), now.adding(i)) for i in range(15)],
            children={
                f"child{i}": SampleTree.ofValue(Value(1000 + i), now) for i in range(15)
            }
        )
        message = Message.tree(data, Path.of("some", "path"))
        self._roundTrip(message)


    def testDataMessageWithProperties(self):
        message = Message.value(
            value = Value(123),
            path = Path.of("some", "path"),
            timestamp = Timestamp.current(),
            request = 345,
            totalMessages = 456)
        self._roundTrip(message)

    def testRequest(self):
        now = Timestamp.current()
        message = Message.request(
            path = Path.of("a", "b", "c"),
            start = now,
            end = now.adding(3600.0),
            limit = 123,
            depth = 234,
            id = 345)
        self._roundTrip(message)

    def testDeletionMessage(self):
        now = Timestamp.current()
        message = Message.delete(
            path = Path.of("c", "d", "e"),
            start = now,
            end = now.adding(3600.0),
            depth = 234,
            id = 345)
        self._roundTrip(message)

    def testSubscriptionInclusion(self):
        message = Message.include(
            path = Path.of("some", "path"),
            depth = 234
        )
        self._roundTrip(message)

    def testSubscriptionExclusion(self):
        message = Message.exclude(
            path = Path.of("some", "path"),
            depth = 234
        )
        self._roundTrip(message)

    def testSubscriptionRuleDeletion(self):
        message = Message.deleteRules(
            path = Path.of("some", "path"),
            depth = 234
        )
        self._roundTrip(message)

    def testEmptyBinary(self):
        with self.assertRaises(ValueError):
            BinaryEncoding().decode(b'')

    def testPathValueMessage(self):
        message = Message.value(Value(Path.of("a", "b", "c")), Path.of("some", "path"))
        self._roundTrip(message)

    def testNullValueMessage(self):
        message = Message.value(Value(None), Path.of("some", "path"))
        self._roundTrip(message)

    def testPathValue(self):
        self._roundTrip(Message.value(Value(Path.of("x", "y")), Path.of("a")))

    def testNullValue(self):
        self._roundTrip(Message.value(Value(None), Path.of("a")))

    def testListValue(self):
        value = Value([Value(1), Value("a"), Value(Path.of("x"))])
        self._roundTrip(Message.value(value, Path.of("a")))

    def testMapValue(self):
        value = Value({"one": Value(1), "two": Value("zwei")})
        self._roundTrip(Message.value(value, Path.of("a")))

    def testNestedListValue(self):
        value = Value([Value([Value(1), Value("a")]), Value(None)])
        self._roundTrip(Message.value(value, Path.of("a")))

    def testNestedMapValue(self):
        value = Value({"outer": Value({"inner": Value(1)})})
        self._roundTrip(Message.value(value, Path.of("a")))


    def testSingleSampleKeepsItsTimestamp(self):
        ts = Timestamp.current()
        decoded = self._roundTrip(Message.value(Value(123), Path.of("a"), ts))

        self.assertIsNone(decoded.time)
        self.assertEqual(decoded.data.samples[0].timestamp, ts)

    def testEmptyListValue(self):
        self._roundTrip(Message.value(Value([]), Path.of("a")))

    def testEmptyMapValue(self):
        self._roundTrip(Message.value(Value({}), Path.of("a")))

    def testDeeplyNestedListValue(self):
        value = Value([Value([Value([Value(1)])])])
        self._roundTrip(Message.value(value, Path.of("a")))


    def testRejectsTruncatedData(self):
        with self.assertRaises(ValueError):
            decodeMessage(bytes([0b00000001, 0b00000011, 0x05, 0x68, 0x69]))

    def testRejectsInsufficientBytes(self):
        with self.assertRaises(ValueError):
            decodeMessage(bytes([0b00000001]))

    def testRejectsUnknownSampleValueType(self):
        with self.assertRaises(ValueError):
            decodeMessage(bytes([0b00000001, 0b00001000]))

    def testRejectsUnknownMessageType(self):
        with self.assertRaises(ValueError):
            decodeMessage(bytes([0b11100000]))

    def testSpecificationExamples(self):
        def check(message: Message, expected: str):
            data = bytes.fromhex(expected)
            self.assertEqual(BinaryEncoding().encode(message), data)
            self.assertEqual(BinaryEncoding().decode(data), message)

        check(Message.value(Value(42), Path()), "00 00 01 01 54")
        check(
            Message.value(Value(1.5), Path.of("a"), Timestamp.fromTimeIntervalSince1970(1700000000.125)),
            "00 01 01 61 01 82 41 D9 54 FC 40 08 00 00 3F F8 00 00 00 00 00 00",
        )
        children = {"a": SampleTree.ofValue(Value(1)), "b": SampleTree.ofValue(Value(None))}
        check(Message.tree(SampleTree(children=children), Path()), "00 00 20 01 61 01 01 02 01 62 01 00")
        check(Message.request(Path.of("sensor"), depth=2, id=7), "34 07 02 01 06 73 65 6E 73 6F 72")
        check(Message.include(Path()), "60 00")

    def testDataMessageWithAllHeaderFields(self):
        message = Message(
            path = Path.of("a"),
            count = 1,
            depth = 2,
            time = Timestamp.fromTimeIntervalSince1970(3),
            end = Timestamp.fromTimeIntervalSince1970(4),
            id = 5,
        )
        self._roundTrip(message)

    def testDataMessageKeepsPath(self):
        tree = SampleTree(children={"a": SampleTree.ofValue(Value(1))})
        decoded = self._roundTrip(Message.tree(tree, Path()))
        self.assertEqual(decoded.path, Path())

    def testDeterministicOrder(self):
        early = Sample(Value(1), Timestamp.fromTimeIntervalSince1970(1))
        late = Sample(Value(2), Timestamp.fromTimeIntervalSince1970(2))
        untimed = Sample(Value(3))

        def encode(samples: list[Sample], names: list[str]) -> bytes:
            value = Value({name: Value(None) for name in names})
            children = {name: SampleTree.ofValue(value) for name in names}
            return BinaryEncoding().encode(Message.tree(SampleTree(samples, children), Path()))

        data = encode([untimed, late, early], ["b", "a"])
        self.assertEqual(data, encode([early, late, untimed], ["a", "b"]))
        decoded = BinaryEncoding().decode(data)
        self.assertEqual(decoded.data.samples, [early, late, untimed])
        self.assertEqual(list(decoded.data.children), ["a", "b"])

    def testIntegerClamping(self):
        encoding = BinaryEncoding()
        for value, expected in [(1 << 63, (1 << 63) - 1), (-(1 << 63) - 1, -(1 << 63)), (1 << 80, (1 << 63) - 1)]:
            self.assertEqual(encoding.decodeValue(encoding.encodeValue(Value(value))), Value(expected))

    def testValueEncoding(self):
        encoding = BinaryEncoding()
        self.assertEqual(encoding.encodeValue(Value(123)), bytes.fromhex("01 F6 01"))
        self.assertEqual(encoding.encodeValueContent(Value(123)), bytes.fromhex("F6 01"))
        self.assertEqual(encoding.encodeValueContent(Value(None)), b"")
        values = [None, 5, 2.5, "a", b"b", Path.of("c"), [Value(1)], {"d": Value(2)}]
        for value in map(Value, values):
            self.assertEqual(encoding.decodeValue(encoding.encodeValue(value)), value)
            self.assertEqual(encoding.decodeValueContent(encoding.encodeValueContent(value), value.type), value)
        with self.assertRaises(ValueError):
            encoding.decodeValue(bytes.fromhex("01 02 00"))
        with self.assertRaises(ValueError):
            encoding.decodeValueContent(bytes.fromhex("00"), ValueType.NONE)


    def testIds(self):
        encoding = BinaryEncoding()
        negative = bytes.fromhex("30 FF FF FF FF FF FF FF FF FF 00")
        self.assertEqual(encoding.encode(Message.request(Path(), id=-1)), negative)
        self.assertEqual(encoding.decode(negative).id, -1)
        for id in [0, 7, -2, (1 << 63) - 1, -(1 << 63)]:
            self._roundTrip(Message.request(Path(), id=id))
        for id, expected in [(1 << 63, (1 << 63) - 1), (-(1 << 80), -(1 << 63))]:
            self.assertEqual(encoding.decode(encoding.encode(Message.request(Path(), id=id))).id, expected)

    def testTrailingBytes(self):
        for data in ["00 00 00 FF", "60 00 FF"]:
            with self.assertRaises(ValueError):
                BinaryEncoding().decode(bytes.fromhex(data))

    def testInvalidUtf8(self):
        decoded = BinaryEncoding().decode(bytes.fromhex("00 01 01 FF 01 03 01 FF"))
        self.assertEqual(decoded.path, Path.of("\ufffd"))
        self.assertEqual(decoded.data.samples[0].value, Value("\ufffd"))

    def testEquivalentNames(self):
        composed, decomposed = "\u00e9", "e\u0301"
        encoder = MessageEncoder()
        encoder.buffer.append(0) # Data message without optional fields
        encoder.encodePath(Path.of(decomposed))
        encoder.buffer.extend([0x21]) # Two children, one sample
        encoder.encodeSample(Sample(Value(decomposed)))
        for name, value in [(composed, 1), (decomposed, 2)]:
            encoder.encodeString(name)
            encoder.encodeTree(SampleTree.ofValue(Value(value)))
        decoded = BinaryEncoding().decode(encoder.bytes)
        self.assertEqual(decoded.path, Path.of(composed))
        self.assertEqual(list(decoded.data.children), [composed])
        self.assertEqual(decoded.data.children[composed].samples, [Sample(Value(2))])
        # String values are not names, and keep their original representation
        self.assertEqual(decoded.data.samples[0].value, Value(decomposed))

        entries = bytes.fromhex("07 02 02 C3 A9 01 02 03 65 CC 81 01 04")
        self.assertEqual(BinaryEncoding().decodeValue(entries), Value({composed: Value(2)}))
