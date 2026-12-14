import io
import unittest
from contextlib import redirect_stdout

from soil.data import Path
from soil.data.value import Value
from soil.logging import LogLevel, PrintLogger, SimpleLogger
from soil.logging.default import DefaultLogger
from soil.logging.formatting import formatMessage
from soil.logging.hierarchical import HierarchicalLogger
from soil.storage.memory import InMemoryStorage

BRACES = "connected to {}:{}"
ARGS = ("127.0.0.1", 12345)


class Unprintable:

    def __repr__(self):
        raise RuntimeError("no representation")


class TestFormatMessage(unittest.TestCase):

    def test_FormatsArguments(self):
        self.assertEqual(formatMessage("%s:%d", ARGS), "127.0.0.1:12345")

    def test_FailureKeepsMessageAndArguments(self):
        cases = [
            (BRACES, ARGS),          # Wrong placeholder style
            ("%s and %s", (1,)),     # Too few arguments
            ("%d", ("text",)),       # Wrong type
            ("100% sure %s", (1,)),  # Invalid placeholder
        ]
        for message, args in cases:
            with self.subTest(message = message):
                result = formatMessage(message, args)

                self.assertTrue(result.startswith(f"{message} [formatting error: "), result)
                self.assertIn(repr(args), result)

    def test_UnprintableArgumentsDoNotRaise(self):
        result = formatMessage("{}", (Unprintable(),))

        self.assertIn("arguments can't be displayed", result)


class TestLoggersDoNotRaise(unittest.IsolatedAsyncioTestCase):

    async def test_PrintLogger(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await PrintLogger().error(BRACES, *ARGS)

        self.assertIn(formatMessage(BRACES, ARGS), output.getvalue())

    async def test_StoringLoggers(self):
        path = Path.of("log")
        factories = {
            "simple": lambda storage: SimpleLogger(path, storage),
            "default": lambda storage: DefaultLogger(path, storage, LogLevel.WARNING),
            "hierarchical": lambda storage: HierarchicalLogger(storage, path = path),
        }
        cases = [
            ("%s:%d", "127.0.0.1:12345"),
            (BRACES, formatMessage(BRACES, ARGS)),
        ]
        for name, factory in factories.items():
            for message, expected in cases:
                with self.subTest(logger = name, message = message):
                    storage = InMemoryStorage()
                    self.addAsyncCleanup(storage.shutdown)

                    await factory(storage).error(message, *ARGS)

                    value = await storage.currentValue(path.appending(LogLevel.ERROR.stringValue))
                    self.assertEqual(value, Value(expected))

    async def test_HierarchicalLoggerDoesNotFormatDiscardedMessages(self):
        conversions = []

        class Recorder:
            def __str__(self):
                conversions.append(self)
                return "text"

        storage = InMemoryStorage()
        self.addAsyncCleanup(storage.shutdown)
        logger = HierarchicalLogger(storage)

        await logger.debug("%s", Recorder())
        self.assertEqual(conversions, [])

        await logger.error("%s", Recorder())
        self.assertEqual(len(conversions), 1)

    async def test_LogFormat(self):
        storage = InMemoryStorage()
        self.addAsyncCleanup(storage.shutdown)

        await SimpleLogger(Path.of("log"), storage).logFormat(LogLevel.ERROR, BRACES, *ARGS)

        value = await storage.currentValue(Path.of("log", LogLevel.ERROR.stringValue))
        self.assertEqual(value, Value(formatMessage(BRACES, ARGS)))
