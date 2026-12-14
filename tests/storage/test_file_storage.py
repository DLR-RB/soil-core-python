"""
Tests for `FileStorage`, ported from `FileStorageTests` of soil-core-swift.
"""

import os
import tempfile
import threading
import unittest
from typing import override

from soil.data import Path, Sample, SampleTree, Timestamp, Value
from soil.encoding.binary import BinaryEncoding
from soil.encoding.json import CompactJsonEncoding, JsonEncoding
from soil.logging import NoLogger
from soil.storage import InMemoryStorage
from soil.storage.file import (
    BinarySampleFileFormat,
    DirectoryNaming,
    EscapedDirectoryNaming,
    FileStorage,
    PlainDirectoryNaming,
    SampleFileFormat,
    TextSampleFileFormat,
)

FORMATS: list[SampleFileFormat] = [
    BinarySampleFileFormat(),
    TextSampleFileFormat(),
    BinarySampleFileFormat(valueEncoding=JsonEncoding()),
    TextSampleFileFormat(valueEncoding=CompactJsonEncoding()),
]


def time(offset: float) -> Timestamp:
    return Timestamp.fromTimeIntervalSince1970(1000 + offset)


def optionalTime(offset: float | None) -> Timestamp | None:
    return None if offset is None else time(offset)


def pruned(tree: SampleTree) -> SampleTree:
    """ Remove empty nodes, since `InMemoryStorage` keeps them after deletion, while `FileStorage` removes them """
    return SampleTree(
        tree.samples,
        {name: pruned(child) for name, child in tree.children.items() if not child.isEmpty},
    )


def exampleTree() -> SampleTree:
    return SampleTree(
        [Sample(i, time(i)) for i in range(1, 6)],
        {
            "a": SampleTree(
                [Sample("x", time(2)), Sample("y", time(4))],
                {"b": SampleTree([Sample(9, time(3))])},
            )
        },
    )


def values(storage: FileStorage, path: Path | None = None) -> list[Value]:
    """ All values of a path, oldest first """
    samples = storage.treeSync(path or Path(), depth=0).samples
    return [sample.value for sample in reversed(samples)]


def childValues(storage: FileStorage, path: Path | None = None) -> dict[str, Value]:
    tree = storage.treeSync(path or Path(), depth=1, limitPerNode=1)
    return {name: child.samples[0].value for name, child in tree.children.items() if child.samples}


class RecordingLogger(NoLogger):

    def __init__(self) -> None:
        super().__init__()
        self.errors: list[str] = []

    @override
    def error(self, message: str, *args: object):
        self.errors.append(message % args)
        return super().error(message, *args)


class FileStorageTestCase(unittest.IsolatedAsyncioTestCase):

    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temporary = temporary.name
        self.directory = os.path.join(self.temporary, "data")

    def file(self, *components: str) -> str:
        return os.path.join(self.directory, *components)

    def read(self, *components: str) -> bytes:
        with open(self.file(*components), "rb") as file:
            return file.read()

    def write(self, data: bytes, *components: str) -> None:
        os.makedirs(os.path.dirname(self.file(*components)), exist_ok=True)
        with open(self.file(*components), "wb") as file:
            file.write(data)


class FileStorageTests(FileStorageTestCase):

    async def makeStorages(self, format: SampleFileFormat) -> tuple[FileStorage, InMemoryStorage]:
        """ Fill a file storage and an in-memory storage with the same data """
        self.directory = tempfile.mkdtemp(dir=self.temporary)
        storage = FileStorage(self.directory, format)
        reference = InMemoryStorage()
        self.addAsyncCleanup(reference.shutdown)
        storage.accept(exampleTree(), Path(["root"]))
        await reference.accept(exampleTree(), Path(["root"]))
        return storage, reference

    async def testSameResultsAsInMemoryStorage(self):
        queries = [
            (None, None, None, None),
            (None, None, None, 2),
            (None, 3.0, 0, 1),
            (None, 3.5, None, 2),
            (1.0, None, None, 2),
            (1.0, 4.0, 1, None),
            (4.0, 1.0, None, 2),
            (2.0, 2.0, None, None),
            (None, None, None, 0),
        ]
        for format in FORMATS:
            storage, reference = await self.makeStorages(format)
            for start, end, depth, limit in queries:
                with self.subTest(format=type(format).__name__, start=start, end=end, depth=depth, limit=limit):
                    arguments = (Path(["root"]), optionalTime(start), optionalTime(end), depth, limit)
                    self.assertEqual(await storage.tree(*arguments), await reference.tree(*arguments))

    async def testDeleteIntervals(self):
        deletions = [
            (None, None, 0, None),
            (None, 3.0, 0, None),
            (2.0, None, 0, None),
            (1.0, 4.0, 0, None),
            (4.0, 1.0, 0, None),
            (None, None, 1, None),
            (None, 3.0, 1, None),
            (1.0, 4.0, None, None),
            # Limited deletions
            (None, None, None, 1),
            (None, None, 0, 2),
            (None, 3.0, None, 1),
            (2.0, None, None, 1),
            (1.0, 4.0, None, 2),
            (4.0, 1.0, None, 1),
            (None, None, None, 0),
        ]
        for format in FORMATS:
            for start, end, depth, count in deletions:
                with self.subTest(format=type(format).__name__, start=start, end=end, depth=depth, count=count):
                    storage, reference = await self.makeStorages(format)
                    arguments = (Path(["root"]), optionalTime(start), optionalTime(end), depth, count)
                    await storage.delete(*arguments)
                    await reference.delete(*arguments)
                    # The file storage removes empty nodes
                    self.assertEqual(pruned(await storage.tree()), pruned(await reference.tree()))

    async def testDeleteRemovesDirectories(self):
        storage, _ = await self.makeStorages(BinarySampleFileFormat())
        await storage.delete(Path(["root"]))
        self.assertEqual(os.listdir(self.directory), [])

    async def testDataPersistsAcrossInstances(self):
        for format in FORMATS:
            _, reference = await self.makeStorages(format)
            reopened = FileStorage(self.directory, format)
            self.assertEqual(await reopened.tree(), await reference.tree())

    def testOutOfOrderSamplesAreSorted(self):
        storage = FileStorage(self.directory)
        for value, offset in [(3, 3), (1, 1), (4, 4), (2, 2), (5, 4)]:
            storage.acceptValue(Value(value), Path(["a"]), time(offset))
        expected = [Value(1), Value(2), Value(3), Value(5)]
        self.assertEqual(values(storage, Path(["a"])), expected)
        self.assertEqual(values(FileStorage(self.directory), Path(["a"])), expected)

    def testSamplesWithoutTimestampGetTheCurrentTime(self):
        storage = FileStorage(self.directory)
        before = Timestamp.current()
        storage.accept(SampleTree.ofValue(1))
        sample = storage.treeSync().samples[0]
        self.assertIsNotNone(sample.timestamp)
        self.assertGreaterEqual(sample.time, before)

    def testAllValueTypes(self):
        all = [
            Value(None), Value(-5), Value(1.5), Value("two\nlines 🌱"), Value(b"\x00\xff"),
            Value.path("a", "b"), Value([Value(1), Value("x")]), Value({"b": Value(2), "a": Value([])}),
        ]
        for index, format in enumerate(FORMATS):
            directory = self.file(str(index))
            FileStorage(directory, format).accept(SampleTree([Sample(v, time(i)) for i, v in enumerate(all)]))
            self.assertEqual(values(FileStorage(directory, format)), all)

    def testNewSamplesAreAppended(self):
        for index, format in enumerate(FORMATS):
            self.directory = self.file(str(index))
            storage = FileStorage(self.directory, format)
            storage.acceptValue(Value(1), timestamp=time(1))
            initial = self.read(format.fileName)
            inode = os.stat(self.file(format.fileName)).st_ino
            storage.acceptValue(Value(2), timestamp=time(2))
            storage.acceptValue(Value(3), timestamp=time(2))
            appended = self.read(format.fileName)
            self.assertTrue(appended.startswith(initial) and len(appended) > len(initial))
            # A new instance needs to read the newest timestamp from the file first
            reopened = FileStorage(self.directory, format)
            reopened.acceptValue(Value(4), timestamp=time(3))
            self.assertTrue(self.read(format.fileName).startswith(appended))
            self.assertEqual(values(reopened), [Value(1), Value(3), Value(4)])
            # Appending modifies the file in place, while rewriting replaces it atomically
            self.assertEqual(os.stat(self.file(format.fileName)).st_ino, inode)
            reopened.acceptValue(Value(0), timestamp=time(0))
            self.assertNotEqual(os.stat(self.file(format.fileName)).st_ino, inode)
            self.assertEqual(os.listdir(self.directory), [format.fileName])

    def testBinaryFormatMatchesSwift(self):
        storage = FileStorage(self.directory)
        storage.acceptValue(Value(5), timestamp=Timestamp.fromTimeIntervalSince1970(978307201.5))
        # Seconds since 2001 (little endian), value size, tagged value
        expected = bytes.fromhex("000000000000f83f" "02000000") + BinaryEncoding().encodeValue(Value(5))
        self.assertEqual(self.read("samples.bin"), expected)

    def testTextFormatIsReadable(self):
        storage = FileStorage(self.directory, TextSampleFileFormat())
        path = Path(["a"])
        storage.acceptValue(Value(5), path, Timestamp.fromTimeIntervalSince1970(1764240000.25))
        storage.acceptValue(Value("two\nlines"), path, Timestamp.fromTimeIntervalSince1970(1764240001))
        self.assertEqual(
            self.read("a", "samples.txt"),
            b'1764240000.25 ["integer",5]\n1764240001.0 ["string","two\\nlines"]\n',
        )
        self.assertEqual(values(storage, path), [Value(5), Value("two\nlines")])

    def testTextFormatRejectsBinaryValues(self):
        format = TextSampleFileFormat(valueEncoding=BinaryEncoding())
        # The zig-zag encoding of 5 is 0x0A, a line feed
        with self.assertRaises(ValueError):
            format.encode([Sample(5, time(1))])
        logger = RecordingLogger()
        storage = FileStorage(self.directory, format, logger=logger)
        storage.acceptValue(Value(5), timestamp=time(1))
        self.assertEqual(values(storage), [])
        self.assertEqual(len(logger.errors), 1)

    def testTextFilesCanBeEdited(self):
        self.write(b'\n1002 ["integer",2]\r\n\n1001 ["integer",1]\n', "samples.txt")
        storage = FileStorage(self.directory, TextSampleFileFormat())
        self.assertEqual(values(storage), [Value(1), Value(2)])
        storage.acceptValue(Value(3), timestamp=time(1000))
        self.assertEqual(values(storage), [Value(1), Value(2), Value(3)])

    def testSpecialPathComponents(self):
        components = ["", ".", "..", "samples.bin", "samples.txt", "a/b", "a\\b", "A", "a", "^a", "%", "%61",
                      "Grüße 🌱", "with space"]
        storage = FileStorage(self.directory)
        for index, component in enumerate(components):
            storage.acceptValue(Value(index), Path(["root", component]), time(1))
        expected = {component: Value(index) for index, component in enumerate(components)}
        self.assertEqual(childValues(FileStorage(self.directory), Path(["root"])), expected)

    def testCaseSensitiveNaming(self):
        # Only one case per letter, since the temporary directory may be on a case-insensitive file system
        components = ["Room", "^a", "%5Eb", "Light.Level"]
        naming = EscapedDirectoryNaming(escapeUppercaseLetters=False)
        storage = FileStorage(self.directory, naming=naming)
        for index, component in enumerate(components):
            storage.acceptValue(Value(index), Path([component]), time(1))
        self.assertEqual(set(os.listdir(self.directory)), {"Room", "%5Ea", "%255Eb", "Light%2ELevel"})
        expected = {component: Value(index) for index, component in enumerate(components)}
        self.assertEqual(childValues(FileStorage(self.directory, naming=naming)), expected)
        # With escaping, directory names containing uppercase letters are not recognized
        self.assertEqual(list(childValues(FileStorage(self.directory))), ["^a"])

    def testPlainNaming(self):
        components = ["Room", "light level", "Grüße 🌱", "%61", "^a", "a.b"]
        storage = FileStorage(self.directory, naming=PlainDirectoryNaming())
        for index, component in enumerate(components):
            storage.acceptValue(Value(index), Path(["root", component]), time(1))
        self.assertEqual(set(os.listdir(self.file("root"))), set(components))
        expected = {component: Value(index) for index, component in enumerate(components)}
        reopened = FileStorage(self.directory, naming=PlainDirectoryNaming())
        self.assertEqual(childValues(reopened, Path(["root"])), expected)

    def testUnsupportedComponentsAreRejected(self):
        components = ["", ".", "..", ".hidden", "a/b", "samples.bin", "samples.txt", "samples-1.000.bin", "x" * 256]
        for index, component in enumerate(components):
            with self.subTest(component=component):
                self.directory = self.file(str(index))
                logger = RecordingLogger()
                storage = FileStorage(self.directory, naming=PlainDirectoryNaming(), logger=logger)
                storage.acceptValue(Value(1), Path(["root", component, "child"]), time(1))
                storage.acceptValue(Value(2), Path(["root", "valid"]), time(1))
                # Other samples are still stored
                self.assertEqual(childValues(storage, Path(["root"])), {"valid": Value(2)})
                self.assertEqual(values(storage, Path(["root", component, "child"])), [])
                self.assertEqual(os.listdir(self.file("root")), ["valid"])
                storage.delete(Path(["root", component]))
                self.assertEqual(values(storage, Path(["root", "valid"])), [Value(2)])
                self.assertEqual(len(logger.errors), 3)

    def testCustomFormat(self):
        class ValuesOnlyFormat(SampleFileFormat):
            """ Stores only the values, with all timestamps set to a fixed date """

            @property
            @override
            def fileName(self) -> str:
                return "values.jsonl"

            @override
            def encode(self, samples: list[Sample]) -> bytes:
                return b"".join(JsonEncoding().encodeValue(s.value) + b"\n" for s in samples)

            @override
            def decode(self, data: bytes) -> list[Sample]:
                return [Sample(JsonEncoding().decodeValue(line), time(0)) for line in data.splitlines()]

        storage = FileStorage(self.directory, ValuesOnlyFormat())
        storage.acceptValue(Value(1), Path(["a"]), time(1))
        storage.acceptValue(Value("x"), Path(["a"]), time(2))
        self.assertEqual(self.read("a", "values.jsonl"), b'["integer",1]\n["string","x"]\n')
        # The format stores no timestamps, so the second sample replaces the first one (same timestamp)
        self.assertEqual(values(storage, Path(["a"])), [Value("x")])
        # The file name of the format is reserved
        plain = FileStorage(self.directory, ValuesOnlyFormat(), PlainDirectoryNaming())
        plain.acceptValue(Value(1), Path(["values.jsonl"]), time(1))
        self.assertEqual(childValues(plain), {"a": Value("x")})

    def testCustomNaming(self):
        class LowercasedNaming(DirectoryNaming):
            """ Maps multiple directory names to the same component """

            @override
            def directoryName(self, component: str) -> str:
                return component.lower()

            @override
            def componentForDirectoryName(self, name: str) -> str:
                return name.lower()

        storage = FileStorage(self.directory, naming=LowercasedNaming())
        storage.acceptValue(Value(1), Path(["Room"]), time(1))
        self.assertEqual(os.listdir(self.directory), ["room"])
        self.assertEqual(values(storage, Path(["room"])), [Value(1)])
        self.assertEqual(childValues(storage), {"room": Value(1)})

    def testForeignFilesAreIgnored(self):
        storage = FileStorage(self.directory)
        storage.acceptValue(Value(1), Path(["a"]), time(1))
        self.write(b"", "a", ".DS_Store")
        os.makedirs(self.file("a", "Invalid"))
        self.assertEqual(storage.treeSync(Path(["a"])).children, {})
        # Directories with only foreign files are still removed when empty
        storage.delete(Path(["a"]))
        self.assertEqual(os.listdir(self.directory), [])

    def testCorruptedFilesAreNotOverwritten(self):
        path = Path(["a"])
        FileStorage(self.directory).acceptValue(Value(1), path, time(1))
        corrupted = bytes([1, 2, 3])
        # Write with a new instance, so that the newest timestamp is not known
        logger = RecordingLogger()
        storage = FileStorage(self.directory, logger=logger)
        self.write(corrupted, "a", "samples.bin")
        self.assertEqual(values(storage, path), [])
        storage.acceptValue(Value(2), path, time(2))
        self.assertEqual(self.read("a", "samples.bin"), corrupted)
        self.assertEqual(len(logger.errors), 2)

    def testLoggerCanWriteIntoTheStorage(self):
        class StoringLogger(NoLogger):
            storage: FileStorage

            @override
            def error(self, message: str, *args: object):
                return self.storage.accept(SampleTree.ofValue(message % args), Path(["log"]))

        logger = StoringLogger()
        logger.storage = FileStorage(self.directory, logger=logger)
        thread = threading.Thread(target=lambda: logger.storage.acceptValue(Value(1), Path(["x" * 300])), daemon=True)
        thread.start()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(values(logger.storage, Path(["log"]))), 1)


if __name__ == "__main__":
    unittest.main()
