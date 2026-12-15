"""
Tests for `FileSystemStorage`.
"""

import os
import tempfile
import unittest
from typing import override

from soil.data import Path, Sample, SampleTree, Timestamp, Value, ValueType
from soil.storage.file import (
    EscapedDirectoryNaming,
    FileExtensions,
    FileStorage,
    FileSystemStorage,
)


def time(offset: float) -> Timestamp:
    return Timestamp.fromTimeIntervalSince1970(1_700_000_000 + offset)


def modified(file: str) -> int:
    return os.stat(file).st_mtime_ns


class FileSystemStorageTests(unittest.IsolatedAsyncioTestCase):

    @override
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.directory = os.path.join(self._temp.name, "data")
        self.storage = FileSystemStorage(self.directory)

    def file(self, *names: str) -> str:
        return os.path.join(self.directory, *names)

    def read(self, *names: str) -> bytes:
        with open(self.file(*names), "rb") as handle:
            return handle.read()

    def write(self, name: str, content: bytes, offset: float = 0) -> None:
        os.makedirs(os.path.dirname(self.file(name)), exist_ok=True)
        with open(self.file(name), "wb") as handle:
            handle.write(content)
        ns = int((1_700_000_000 + offset) * 1e9)
        os.utime(self.file(name), ns=(ns, ns))

    # MARK: Writing

    async def test_typesAndFileNames(self) -> None:
        values = {"s": "text", "i": 42, "f": 2.5, "n": None, "d": b"\x00\xff\n"}
        for name, value in values.items():
            self.storage.accept(SampleTree([Sample(value, time(1))]), Path(["room", name]))
        self.assertEqual(sorted(os.listdir(self.file("room"))), ["d.bin", "f.float", "i.int", "n.null", "s.txt"])
        self.assertEqual(self.read("room", "i.int"), b"42")
        self.assertEqual(self.read("room", "d.bin"), b"\x00\xff\n")
        tree = await self.storage.tree(Path(["room"]))
        for name, value in values.items():
            self.assertEqual(tree.children[name].samples, [Sample(value, time(1))])

    async def test_timestampIsModificationTime(self) -> None:
        stamp = Timestamp.fromTimeIntervalSince1970(1_700_000_000.123456)
        self.storage.accept(SampleTree([Sample(1, stamp)]), Path(["a"]))
        self.assertEqual(modified(self.file("a.int")), 1_700_000_000_123_456_000)
        self.assertEqual((await self.storage.tree(Path(["a"]))).samples[0].time, stamp)

    async def test_timestampRange(self) -> None:
        # Some file systems (e.g. in CI containers) clamp modification times to 1901, so only test the supported range
        probe = self.file("probe")
        self.write("probe", b"")
        os.utime(probe, ns=(0, -62135596800 * 1_000_000_000))
        earliest = os.stat(probe).st_mtime_ns <= -62135596800 * 1_000_000_000
        os.remove(probe)
        stamps = [Timestamp.fromTimeIntervalSince1970(-5.5)]
        if earliest:
            stamps.append(Timestamp.fromTimeIntervalSince1970(-62135596800.0))
        for index, stamp in enumerate(stamps):
            storage = FileSystemStorage(self.file(f"range{index}"))
            storage.accept(SampleTree([Sample(1, stamp)]), Path(["a"]))
            self.assertEqual((await storage.tree(Path(["a"]))).samples[0].time, stamp)

    async def test_keepsNewestSample(self) -> None:
        path = Path(["a"])
        self.storage.accept(SampleTree([Sample(1, time(1)), Sample(3, time(3)), Sample(2, time(2))]), path)
        self.storage.accept(SampleTree([Sample(0, time(0))]), path)  # older, discarded
        self.assertEqual((await self.storage.tree(path)).samples, [Sample(3, time(3))])
        self.storage.accept(SampleTree([Sample(4, time(3))]), path)  # same timestamp replaces
        self.assertEqual((await self.storage.tree(path)).samples, [Sample(4, time(3))])

    async def test_withoutTimestampUsesCurrentTime(self) -> None:
        before = Timestamp.current()
        self.storage.accept(SampleTree([Sample(1)]), Path(["a"]))
        stored = (await self.storage.tree(Path(["a"]))).samples[0].time
        self.assertTrue(before.timestamp() - 0.01 <= stored.timestamp() <= Timestamp.current().timestamp() + 0.01)

    async def test_typeChangeRemovesOldFile(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(1))]), Path(["a"]))
        self.storage.accept(SampleTree([Sample("x", time(2))]), Path(["a"]))
        self.assertEqual(os.listdir(self.directory), ["a.txt"])

    async def test_valueAndChildren(self) -> None:
        tree = SampleTree([Sample(1, time(1))], {"b": SampleTree([Sample("x", time(2))])})
        self.storage.accept(SampleTree(children={"a": tree}))
        self.assertEqual(sorted(os.listdir(self.directory)), ["a", "a.int"])
        self.assertEqual(await FileSystemStorage(self.directory).tree(), SampleTree(children={"a": tree}))

    async def test_rootValueIsRejected(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(1))]))
        self.assertFalse(os.path.exists(self.directory))
        self.assertTrue((await self.storage.tree()).isEmpty)

    async def test_unsupportedValuesAreRejected(self) -> None:
        self.storage.accept(SampleTree([Sample(Path(["a"]), time(1))]), Path(["a"]))
        self.storage.accept(SampleTree([Sample([Value(1)], time(1))]), Path(["b"]))
        self.assertFalse(os.path.exists(self.directory))

    async def test_invalidComponentsAreRejected(self) -> None:
        for component in ("", ".hidden", "a/b"):
            self.storage.accept(SampleTree([Sample(1, time(1))]), Path([component]))
        self.assertFalse(os.path.exists(self.directory))

    # MARK: Reading

    async def test_readsExistingFilesVerbatim(self) -> None:
        self.write("notes.txt", "héllo\n".encode(), 1)
        self.write("count.int", b" 7\n", 2)
        self.write("level.float", b"1e3", 3)
        self.write("empty.null", b"ignored", 4)
        self.write("config.json", b'{"a": 1}', 5)
        self.write("photo.png", b"\x89PNG", 6)
        self.write("README", b"readme", 7)
        self.write(".DS_Store", b"x", 8)
        self.write("sub/a.bin", b"\x01", 9)
        tree = await self.storage.tree()
        self.assertEqual(sorted(tree.children), ["README", "config.json", "count", "empty", "level", "notes", "photo.png", "sub"])
        self.assertEqual(tree.children["notes"].samples, [Sample("héllo\n", time(1))])
        self.assertEqual(tree.children["count"].samples, [Sample(7, time(2))])
        self.assertEqual(tree.children["level"].samples, [Sample(1000.0, time(3))])
        self.assertEqual(tree.children["empty"].samples, [Sample(None, time(4))])
        self.assertEqual(tree.children["config.json"].samples, [Sample('{"a": 1}', time(5))])
        self.assertEqual(tree.children["photo.png"].samples, [Sample(b"\x89PNG", time(6))])
        self.assertEqual(tree.children["README"].samples, [Sample(b"readme", time(7))])
        self.assertEqual(tree.children["sub"].children["a"].samples, [Sample(b"\x01", time(9))])

    async def test_invalidContentIsIgnored(self) -> None:
        self.write("a.int", b"abc")
        self.write("b.txt", b"\xff\xfe")
        tree = await self.storage.tree()
        self.assertEqual(tree.children["a"].samples, [])
        self.assertEqual(tree.children["b"].samples, [])

    async def test_newestFileOfNodeWins(self) -> None:
        self.write("a.int", b"1", 1)
        self.write("a.txt", b"two", 2)
        self.assertEqual((await self.storage.tree(Path(["a"]))).samples, [Sample("two", time(2))])

    async def test_writeKeepsExistingFileNames(self) -> None:
        self.write("config.json", b"old", 1)
        self.write("README", b"old", 1)
        self.storage.accept(SampleTree([Sample("new", time(2))]), Path(["config.json"]))
        self.storage.accept(SampleTree([Sample(b"new", time(2))]), Path(["README"]))
        self.storage.accept(SampleTree([Sample(b"png", time(2))]), Path(["photo.png"]))
        self.storage.accept(SampleTree([Sample("x", time(2))]), Path(["new.json"]))
        self.storage.accept(SampleTree([Sample(1, time(2))]), Path(["a.json"]))
        self.assertEqual(sorted(os.listdir(self.directory)), ["README", "a.json.int", "config.json", "new.json", "photo.png"])
        self.assertEqual(self.read("config.json"), b"new")
        self.assertEqual((await self.storage.tree(Path(["a.json"]))).samples, [Sample(1, time(2))])

    async def test_dottedComponentsRoundTrip(self) -> None:
        for component, value in [("a.int", "x"), ("a.int", 1), ("v1.2", b"x"), ("b.json", b"x")]:
            storage = FileSystemStorage(self.file(f"{len(component)}{type(value).__name__}"))
            storage.accept(SampleTree([Sample(value, time(1))]), Path([component]))
            self.assertEqual((await storage.tree(Path([component]))).samples, [Sample(value, time(1))])

    async def test_intervalAndLimit(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(5))]), Path(["a"]))
        path = Path(["a"])
        self.assertEqual((await self.storage.tree(path, start=time(5))).samples, [])
        self.assertEqual(len((await self.storage.tree(path, start=time(4), end=time(5))).samples), 1)
        self.assertEqual((await self.storage.tree(path, end=time(4))).samples, [])
        self.assertEqual((await self.storage.tree(path, limitPerNode=0)).samples, [])
        self.assertEqual((await self.storage.tree(depth=0)).children, {})

    async def test_missingPath(self) -> None:
        self.assertTrue((await self.storage.tree(Path(["nothing", "here"]))).isEmpty)

    async def test_customExtensions(self) -> None:
        extensions = FileExtensions(typed={".s": ValueType.STRING, ".i": ValueType.INTEGER, ".f": ValueType.DOUBLE,
                                           ".n": ValueType.NONE, ".d": ValueType.DATA}, text=frozenset())
        storage = FileSystemStorage(self.directory, extensions=extensions)
        storage.accept(SampleTree([Sample(1, time(1))]), Path(["a"]))
        self.assertEqual(os.listdir(self.directory), ["a.i"])
        with self.assertRaises(ValueError):
            FileExtensions(typed={".txt": ValueType.STRING})

    # MARK: Deleting

    async def test_deleteRemovesFilesAndDirectories(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(1))]), Path(["a", "b", "c"]))
        self.storage.accept(SampleTree([Sample(2, time(2))]), Path(["a"]))
        self.storage.delete(Path(["a", "b", "c"]))
        self.assertEqual(os.listdir(self.directory), ["a.int"])
        self.storage.delete(Path(["a"]), start=time(5))  # outside of the interval
        self.assertEqual(os.listdir(self.directory), ["a.int"])
        self.storage.delete()
        self.assertEqual(os.listdir(self.directory), [])  # The root directory is kept

    async def test_deleteDepthAndCount(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(1))], {"b": SampleTree([Sample(2, time(1))])}), Path(["a"]))
        self.storage.delete(Path(["a"]), count=0)
        self.assertEqual((await self.storage.tree()).totalNumberOfSamples, 2)
        self.storage.delete(Path(["a"]), depth=0)
        self.assertEqual(sorted(os.listdir(self.directory)), ["a"])
        self.assertEqual((await self.storage.tree()).totalNumberOfSamples, 1)

    async def test_deleteKeepsDirectoriesWithOtherContent(self) -> None:
        self.storage.accept(SampleTree([Sample(1, time(1))]), Path(["a", "b"]))
        self.write("a/.keep", b"")
        self.storage.delete(Path(["a", "b"]))
        self.assertEqual(os.listdir(self.file("a")), [".keep"])

    async def test_deleteRemovesShadowedFiles(self) -> None:
        self.write("a.int", b"1", 1)
        self.write("a.txt", b"two", 2)
        self.storage.delete(Path(["a"]))
        self.assertEqual(os.listdir(self.directory), [])

    # MARK: Compatibility

    async def test_unrelatedToFileStorageLayout(self) -> None:
        """ The files of a `FileStorage` are data files, with arbitrary node names """
        FileStorage(self.directory).accept(SampleTree([Sample(1, time(1))]), Path(["a"]))
        tree = await self.storage.tree()
        self.assertEqual(sorted(tree.children["a"].children), ["samples"])

    # MARK: Naming

    async def test_escapedNamingPreservesExtensions(self) -> None:
        storage = FileSystemStorage(self.directory, EscapedDirectoryNaming(preserveExtension=True))
        values = {"Config.json": "x", "a.tar.gz": b"x", "Photo.PNG": b"x", "v1.2": 1, "Name": "n", ".hidden": 1, "a.": 2, "": 3}
        for component, value in values.items():
            storage.accept(SampleTree([Sample(value, time(1))]), Path(["d.x", component]))
        self.assertEqual(
            sorted(os.listdir(self.file("d.x"))),
            ["%.int", "%2Ehidden.int", "^config.json", "^name.txt", "^photo%2E^p^n^g.bin", "a%2E.int", "a%2Etar.gz", "v1.2.int"],
        )
        tree = await FileSystemStorage(self.directory, EscapedDirectoryNaming(preserveExtension=True)).tree()
        self.assertEqual(tree.children["d.x"].children.keys(), values.keys())
        for component, value in values.items():
            self.assertEqual(tree.children["d.x"].children[component].samples, [Sample(value, time(1))])


if __name__ == "__main__":
    unittest.main()
