"""
Tests for the extension handling of `EscapedDirectoryNaming`.
"""

import unittest

from soil.storage.file import EscapedDirectoryNaming


class EscapedNamingExtensionTests(unittest.TestCase):

    def test_defaultEscapesDots(self) -> None:
        naming = EscapedDirectoryNaming()
        self.assertEqual(naming.directoryName("a.json"), "a%2Ejson")
        self.assertIsNone(naming.componentForDirectoryName("a.json"))

    def test_preservesLastExtension(self) -> None:
        naming = EscapedDirectoryNaming(preserveExtension=True)
        expected = {
            "a.json": "a.json",
            "Config.json": "^config.json",
            "a.tar.gz": "a%2Etar.gz",
            "a b.c": "a%20b.c",
            "ä.x1": "%C3%A4.x1",
            "v1.2": "v1.2",
            "a.PNG": "a%2E^p^n^g",
            "a.": "a%2E",
            ".hidden": "%2Ehidden",
            "a.b c": "a%2Eb%20c",
            "a." + "x" * 17: "a%2E" + "x" * 17,
            "a." + "x" * 16: "a." + "x" * 16,
            "": "%",
            ".": "%2E",
            "..": "%2E%2E",
        }
        for component, name in expected.items():
            self.assertEqual(naming.directoryName(component), name, component)
            self.assertEqual(naming.componentForDirectoryName(name), component, name)

    def test_rejectsNonCanonicalNames(self) -> None:
        naming = EscapedDirectoryNaming(preserveExtension=True)
        for name in ["a%2Ejson", ".json", "%.json", "a.JSON", "a.b.c", "a.", "A.json", "%61.json", "a..json"]:
            self.assertIsNone(naming.componentForDirectoryName(name), name)

    def test_withoutEscapedUppercase(self) -> None:
        naming = EscapedDirectoryNaming(escapeUppercaseLetters=False, preserveExtension=True)
        self.assertEqual(naming.directoryName("Config.json"), "Config.json")
        self.assertEqual(naming.directoryName("Config.JSON"), "Config%2EJSON")
        self.assertEqual(naming.componentForDirectoryName("Config.json"), "Config.json")


if __name__ == "__main__":
    unittest.main()
