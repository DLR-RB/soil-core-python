import math
from unittest import TestCase

from soil.data import Path, Sample, Timestamp, Value, ValueType
from soil.data.sampletree import SampleTree
from soil.encoding.json import CompactJsonEncoding, JsonEncoding
from soil.messaging import Message, MessageType


class JsonSpecificationTests(TestCase):
    """ Rules of `Encodings/JSON.md` """

    def _decode(self, text: str) -> Message:
        return JsonEncoding().decode(text.encode())

    def _values(self, text: str) -> list[Value]:
        return [sample.value for sample in self._decode(text).data.samples]

    def _data(self, value: Value) -> Message:
        return Message(MessageType.DATA, Path(), SampleTree([Sample(value)]))

    def testNonFiniteDoubles(self):
        for number, text in [(math.inf, "inf"), (-math.inf, "-inf"), (math.nan, "nan")]:
            encoded = JsonEncoding().encode(self._data(Value(number))).decode()
            self.assertEqual(encoded, f'{{"type": "double", "value": "{text}"}}')
            decoded = self._values(encoded)[0].doubleValue
            self.assertEqual(repr(decoded), repr(number))
        for text in ['{"value":NaN}', '{"value":Infinity}', '{"type":"double","value":"NaN"}']:
            with self.assertRaises(ValueError):
                self._decode(text)

    def testBooleans(self):
        self.assertEqual(self._values('{"value":true}'), [Value(1)])
        self.assertEqual(self._values('{"type":"integer","value":false}'), [Value(0)])
        encoded = JsonEncoding().encode(self._data(Value(True)))
        self.assertEqual(encoded, b'{"type": "integer", "value": 1}')
        with self.assertRaises(ValueError):
            self._decode('{"type":"double","value":true}')

    def testNonDataMessages(self):
        message = self._decode('{"message":"read","time":4,"value":{},"samples":5,"children":5}')
        self.assertEqual(message.time, Timestamp.fromTimeIntervalSince1970(4))
        self.assertTrue(message.data.isEmpty)
        request = Message(MessageType.REQUEST, Path(), SampleTree([Sample(1)]))
        self.assertEqual(JsonEncoding().encode(request), b'{"message": "read"}')

    def testSamplePresence(self):
        message = self._decode('{"type":"null","time":5}')
        self.assertIsNone(message.time)
        self.assertEqual(message.data.samples, [Sample(None, Timestamp.fromTimeIntervalSince1970(5))])
        self.assertEqual(self._values('{"samples":[{},{"time":3}]}'), [])
        for text in ['{"type":"integer"}', '{"type":"foo"}', '{"type":null}', '{"type":null,"value":1}']:
            with self.assertRaises(ValueError):
                self._decode(text)

    def testLastSampleWins(self):
        self.assertEqual(self._values('{"samples":[{"value":2,"time":3}],"value":1,"time":3}'), [Value(2.0)])
        self.assertEqual(self._values('{"samples":[{"value":1},{"value":2}]}'), [Value(2.0)])

    def testStoringReplacesEqualTimestamps(self):
        tree = SampleTree()
        times = [Timestamp.fromTimeIntervalSince1970(t) for t in (1, 2, 3)]
        for value, time in [(1, times[0]), (3, times[2]), (2, times[1]), (4, times[1]), (5, times[2])]:
            tree.addSample(value, time)
        self.assertEqual([s.value for s in tree.samples], [Value(1), Value(4), Value(5)])
        tree.addSample(6)
        tree.addSample(7)
        self.assertEqual([s.value for s in tree.samples][3:], [Value(7)])

    def testMergingReplacesEqualTimestamps(self):
        first, second = (Timestamp.fromTimeIntervalSince1970(t) for t in (1, 2))
        tree = SampleTree()
        tree.insert([Sample(1, second), Sample(2, first), Sample(3)], Path.of("a"))
        tree.mergeAtPath(SampleTree([Sample(4, second), Sample(5), Sample(6)]), Path.of("a"))
        expected = [Sample(4, second), Sample(2, first), Sample(6)]
        self.assertEqual(tree.children["a"].samples, expected)

    def testConstructorRemovesDuplicates(self):
        time = Timestamp.fromTimeIntervalSince1970(1)
        samples = [Sample(1, time), Sample(2), Sample(3, time), Sample(4)]
        tree = SampleTree(samples)
        self.assertEqual(tree.samples, [Sample(3, time), Sample(4)])
        self.assertEqual(len(samples), 4)

    def testWholeNumbers(self):
        message = self._decode('{"id":1e2,"count":3.0,"depth":-2}')
        self.assertEqual((message.id, message.count, message.depth), (100, 3, 0))
        self.assertEqual(self._values('{"type":"integer","value":3.0}'), [Value(3)])
        with self.assertRaises(ValueError):
            self._decode('{"id":1.5}')

    def testLargeNumbers(self):
        self.assertEqual(self._decode('{"id":99999999999999999999}').id, 99999999999999999999)
        huge = "9" * 5000
        self.assertGreater(self._decode(f'{{"id":{huge}}}').id, 2 ** 64)
        self.assertLess(self._decode(f'{{"id":-{huge}}}').id, -(2 ** 64))
        self.assertGreater(self._decode('{"count":1e400}').count, 2 ** 64)
        self.assertEqual(self._values('{"value":' + "9" * 400 + '}'), [Value(math.inf)])

    def testInvalidTimes(self):
        for text in ['{"time":true}', '{"end":true}', '{"time":"inf"}', '{"time":NaN}']:
            with self.assertRaises(ValueError):
                self._decode(text)

    def testTimesOutOfRangeAreClamped(self):
        earliest = Timestamp(1, 1, 1)
        latest = Timestamp(9999, 12, 31, 23, 59, 59, 999999)
        for huge in ["1e20", "1e400", "9" * 400]:
            message = self._decode(f'{{"message":"read","time":-{huge},"end":{huge}}}')
            self.assertEqual((message.time, message.end), (earliest, latest))
        sample = self._decode('{"value":1,"time":1e20}').data.samples[0]
        self.assertEqual(sample.timestamp, latest)

    def testOnlyUtf8(self):
        with self.assertRaises(ValueError):
            JsonEncoding().decode('{"value":1}'.encode("utf-16"))

    def testEquivalentNames(self):
        message = self._decode('{"path":"e\\u0301","children":{"\\u00e9":{"value":1},"e\\u0301":{"value":2}}}')
        self.assertEqual(message.path, Path.of("\u00e9"))
        self.assertEqual(list(message.data.children), ["\u00e9"])
        self.assertEqual(message.data.children["\u00e9"].samples, [Sample(2.0)])
        values = self._values('{"type":"map","value":["\\u00e9","integer",1,"e\\u0301","integer",2]}')
        self.assertEqual(values, [Value({"\u00e9": Value(2)})])

    def testCompactRejectsBooleanTypes(self):
        for text in ['{"m":true}', '{"h":true,"v":5}']:
            with self.assertRaises(ValueError):
                CompactJsonEncoding().decode(text.encode())

    def testTaggedValues(self):
        cases = [
            (Value(None), '["null",null]'),
            (Value(5), '["integer",5]'),
            (Value(1.5), '["double",1.5]'),
            (Value(math.inf), '["double","inf"]'),
            (Value("x"), '["string","x"]'),
            (Value(b"\x01\x02\x03"), '["data","AQID"]'),
            (Value.path("a", "b"), '["path",["a","b"]]'),
            (Value([Value(1), Value("x")]), '["list",["integer",1,"string","x"]]'),
            (Value({"a": Value(1)}), '["map",["a","integer",1]]'),
        ]
        encoding = JsonEncoding()
        for value, text in cases:
            self.assertEqual(encoding.encodeValue(value).decode(), text)
            self.assertEqual(encoding.decodeValue(text.encode()), value)
            content = encoding.encodeValueContent(value)
            self.assertEqual(encoding.decodeValueContent(content, value.type), value)
        self.assertEqual(CompactJsonEncoding().encodeValue(Value(5)), b"[1,5]")
        for text in ['["integer"]', '["integer",1,2]', '["integer",1] 2', '{}']:
            with self.assertRaises(ValueError):
                encoding.decodeValue(text.encode())
        self.assertEqual(encoding.decodeValueContent(b'"a"', ValueType.PATH), Value.path("a"))
