"""
Tests for the segments of `FileStorage`, ported from `FileStorageSegmentTests` of soil-core-swift.
"""

import os
import random
import unittest

from soil.data import Path, Sample, SampleTree, Timestamp, Value
from soil.storage import InMemoryStorage
from soil.storage.file import BinarySampleFileFormat, FileStorage, TextSampleFileFormat

from .test_file_storage import FileStorageTestCase, RecordingLogger, pruned, values

BASE = 1764240000


def time(offset: float) -> Timestamp:
    return Timestamp.fromTimeIntervalSince1970(BASE + offset)


def integers(*numbers: int) -> list[Value]:
    return [Value(number) for number in numbers]


class FileStorageSegmentTests(FileStorageTestCase):

    def fileNames(self) -> list[str]:
        return sorted(os.listdir(self.directory))

    def fill(self, storage: FileStorage, offsets: list[float]) -> None:
        for index, offset in enumerate(offsets):
            storage.acceptValue(Value(index), timestamp=time(offset))

    def testAppendingStartsNewSegments(self):
        logger = RecordingLogger()
        # Each binary sample of an integer < 64 has 14 bytes
        storage = FileStorage(self.directory, maximumFileSize=30, logger=logger)
        self.fill(storage, [i + 0.25 for i in range(5)])
        self.assertEqual(
            self.fileNames(),
            ["samples-1764240002.250.bin", "samples-1764240004.250.bin", "samples.bin"],
        )
        for name in self.fileNames():
            self.assertLessEqual(os.path.getsize(self.file(name)), 30)
        self.assertEqual(values(storage), integers(*range(5)))
        self.assertEqual(values(FileStorage(self.directory, maximumFileSize=30)), integers(*range(5)))
        self.assertEqual(logger.errors, [])

    def testSamplesWithinTheSameMillisecondAreNotSplit(self):
        storage = FileStorage(self.directory, maximumFileSize=30)
        self.fill(storage, [i / 10000 for i in range(5)])
        # Out-of-order insertion, which rewrites the segment
        storage.acceptValue(Value(-1), timestamp=time(0.00005))
        self.assertEqual(self.fileNames(), ["samples.bin"])
        self.assertEqual(values(storage), integers(0, -1, 1, 2, 3, 4))

    def testInsertingOlderSamplesSplitsSegments(self):
        logger = RecordingLogger()
        storage = FileStorage(self.directory, maximumFileSize=100, logger=logger)
        # Insert in descending order, so that each sample is inserted into the first segment
        for index in reversed(range(50)):
            storage.acceptValue(Value(index), timestamp=time(index))
        self.assertGreater(len(self.fileNames()), 7)
        for name in self.fileNames():
            self.assertLessEqual(os.path.getsize(self.file(name)), 100 + 14)
        self.assertEqual(values(storage), integers(*range(50)))
        self.assertEqual(logger.errors, [])

    def testMaximumFileSizeCanBeChanged(self):
        self.fill(FileStorage(self.directory, maximumFileSize=None), [float(i) for i in range(50)])
        self.assertEqual(self.fileNames(), ["samples.bin"])
        # Rewriting the file with a limit splits it
        limited = FileStorage(self.directory, maximumFileSize=100)
        limited.acceptValue(Value(-1), timestamp=time(-1))
        self.assertGreater(len(self.fileNames()), 7)
        self.assertEqual(values(limited), integers(-1, *range(50)))
        # Segments are also read without limit
        self.assertEqual(len(values(FileStorage(self.directory, maximumFileSize=None))), 51)

    def testNegativeTimestamps(self):
        storage = FileStorage(self.directory, maximumFileSize=1)
        for index, seconds in enumerate([-2.5, -1.0005, 0]):
            storage.acceptValue(Value(index), timestamp=Timestamp.fromTimeIntervalSince1970(seconds))
        self.assertEqual(self.fileNames(), ["samples--1.001.bin", "samples-0.000.bin", "samples.bin"])
        self.assertEqual(values(FileStorage(self.directory, maximumFileSize=1)), integers(0, 1, 2))

    def makeCorruptedStorage(self, logger: RecordingLogger) -> FileStorage:
        """ Create a storage with three segments, and corrupt the middle one """
        self.fill(FileStorage(self.directory, maximumFileSize=30), [float(i) for i in range(6)])
        self.write(b"\xff", "samples-1764240002.000.bin")
        return FileStorage(self.directory, maximumFileSize=30, logger=logger)

    def testOnlyRequiredSegmentsAreRead(self):
        logger = RecordingLogger()
        storage = self.makeCorruptedStorage(logger)
        self.assertEqual(storage.treeSync(end=Timestamp.current(), limitPerNode=1).samples[0].value, Value(5))
        # The segment starting at 2 s may contain samples up to 4 s, so it can only be skipped for later intervals
        self.assertEqual([s.value for s in storage.treeSync(start=time(4)).samples], integers(5))
        self.assertEqual([s.value for s in storage.treeSync(end=time(1)).samples], integers(1, 0))
        self.assertEqual(logger.errors, [])
        # Reading all samples skips the corrupted segment
        self.assertEqual(values(storage), integers(0, 1, 4, 5))
        self.assertEqual(len(logger.errors), 1)

    def testCoveredSegmentsAreDeletedWithoutReading(self):
        logger = RecordingLogger()
        storage = self.makeCorruptedStorage(logger)
        storage.delete(start=time(0.5), end=time(4))
        self.assertEqual(logger.errors, [])
        self.assertEqual(self.fileNames(), ["samples-1764240004.000.bin", "samples.bin"])
        self.assertEqual(values(storage), integers(0, 5))
        # Inserting samples before the first remaining segment recreates the first segment
        storage.delete(end=time(0))
        storage.acceptValue(Value(-1), timestamp=time(-1))
        self.assertEqual(values(storage), integers(-1, 5))
        self.assertEqual(logger.errors, [])


class FileStorageRandomTests(FileStorageTestCase):

    async def testRandomOperationsMatchInMemoryStorage(self):
        cases = [
            (BinarySampleFileFormat(), 1),
            (BinarySampleFileFormat(), 40),
            (BinarySampleFileFormat(), 200),
            (BinarySampleFileFormat(), None),
            (TextSampleFileFormat(), 60),
            (TextSampleFileFormat(), 300),
        ]
        for seed, (format, maximumFileSize) in enumerate(cases):
            with self.subTest(format=type(format).__name__, maximumFileSize=maximumFileSize):
                await self.runRandomOperations(format, maximumFileSize, seed)

    async def runRandomOperations(self, format, maximumFileSize: int | None, seed: int):
        directory = self.file(str(seed))
        logger = RecordingLogger()

        def makeStorage() -> FileStorage:
            return FileStorage(directory, format, maximumFileSize=maximumFileSize, logger=logger)

        storage = makeStorage()
        reference = InMemoryStorage()
        self.addAsyncCleanup(reference.shutdown)
        generator = random.Random(seed)
        paths = [Path(), Path(["a"]), Path(["a", "b"]), Path(["c"])]

        def randomTime() -> Timestamp:
            # Multiples of 1/8 s, so that equal timestamps are common
            return time(generator.randrange(400) / 8)

        def randomBound() -> Timestamp | None:
            return None if generator.random() < 0.5 else randomTime()

        async def accept(samples: list[Sample], path: Path):
            storage.accept(SampleTree(samples), path)
            await reference.accept(SampleTree(samples), path)

        newest = 0.0
        for step in range(400):
            path = generator.choice(paths)
            operation = generator.randrange(10)
            if operation < 4:
                # Append recent samples
                newest += generator.randrange(3) / 8
                await accept([Sample(step * 10 + i, time(newest)) for i in range(generator.randint(1, 3))], path)
            elif operation < 7:
                # Insert samples at random times, possibly unsorted
                await accept([Sample(f"{step}-{i}", randomTime()) for i in range(generator.randint(1, 4))], path)
            elif operation == 7:
                arguments = (path, randomBound(), randomBound(), generator.choice([None, 0, 1]),
                             generator.choice([None, None, 0, 1, 3]))
                await storage.delete(*arguments)
                await reference.delete(*arguments)
            elif operation == 8:
                # Reopen the storage, so that cached state is discarded
                storage = makeStorage()
            # Compare a random query
            query = (path, randomBound(), randomBound(), None, generator.choice([None, 1, 2, 5]))
            result = pruned(await storage.tree(*query))
            expected = pruned(await reference.tree(*query))
            self.assertEqual(result, expected, f"Step {step}: {query}\n{result}\n!=\n{expected}")
        self.assertEqual(logger.errors, [])


if __name__ == "__main__":
    unittest.main()
