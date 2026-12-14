"""
Conversion between path components and directory names, used by `FileStorage`.
"""

from abc import ABC, abstractmethod
from typing import override


class DirectoryNaming(ABC):
    """
    A conversion between path components and directory names, used by `FileStorage`.

    Implementations must follow these rules:
    - The conversion must be reversible: `componentForDirectoryName(directoryName(c)) == c`
    - Different components must produce different directory names, also on the file system in use
      (e.g. if it is case-insensitive)
    - Directory names must be valid on the file system in use

    `FileStorage` additionally rejects directory names that can't be used for nodes:
    - Empty names, and names containing a path separator or a null character
    - Names starting with `.`, which are reserved for hidden files (e.g. `.DS_Store`, or temporary files)
    - The name of the samples file of the format in use, and the default names `samples.bin` and `samples.txt`
      (including the names of their segments)
    - Names longer than 255 bytes (UTF-8)

    Components without a valid directory name can't be stored, and the error is reported to the logger of the storage.
    When reading, `FileStorage` ignores directories for which the conversion doesn't produce the same name again,
    so that non-canonical names are never mapped to the same component as another directory.
    """

    @abstractmethod
    def directoryName(self, component: str) -> str | None:
        """
        Convert a path component to a directory name.

        Parameters
        ----------
        component:
            The path component of a node

        Returns
        -------
        The name of the directory for the node, or `None`, if the component is not supported
        """

    @abstractmethod
    def componentForDirectoryName(self, name: str) -> str | None:
        """
        Convert a directory name back to a path component.

        Parameters
        ----------
        name:
            The name of a directory in the storage

        Returns
        -------
        The path component, or `None`, if the name was not produced by `directoryName()`
        """


_EMPTY_COMPONENT = "%"
""" The directory name representing an empty path component """

_UPPERCASE_MARKER = ord("^")
""" The marker preceding an escaped uppercase letter """

_PERCENT_MARKER = ord("%")
""" The marker preceding a percent-encoded byte """

_HEX_DIGITS = b"0123456789ABCDEF"

_LOWERCASE = frozenset(b"abcdefghijklmnopqrstuvwxyz")
_UPPERCASE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_ALWAYS_UNESCAPED = _LOWERCASE | frozenset(b"0123456789-_")


class EscapedDirectoryNaming(DirectoryNaming):
    """
    A directory naming that escapes special characters, so that any path component can be stored.

    Path components are escaped as follows:
    - Lowercase ASCII letters, digits, `-` and `_` are used as-is
    - Uppercase ASCII letters are written as `^` followed by the lowercase letter
      (to support case-insensitive file systems), or used as-is, if `escapeUppercaseLetters` is disabled
    - All other bytes of the UTF-8 representation are percent-encoded (e.g. `.` becomes `%2E`)
    - An empty component is written as `%`

    Since `.` is always escaped, directory names never collide with the samples files, with `.` or `..`,
    or with hidden files.
    Note that escaping increases the length of the name, and file systems typically limit names to 255 bytes.
    """

    def __init__(self, escapeUppercaseLetters: bool = True) -> None:
        """
        Create an escaped directory naming.

        Parameters
        ----------
        escapeUppercaseLetters:
            Escape uppercase letters (e.g. `^a` for `A`).
            Disable this to get more readable directory names, but only if the file system is case-sensitive,
            since path components differing only in case (e.g. `a` and `A`) would otherwise share the same directory.
        """
        self.escapeUppercaseLetters = escapeUppercaseLetters
        self._unescaped = _ALWAYS_UNESCAPED if escapeUppercaseLetters else _ALWAYS_UNESCAPED | _UPPERCASE

    @override
    def directoryName(self, component: str) -> str | None:
        if not component:
            return _EMPTY_COMPONENT
        try:
            encoded = component.encode()
        except UnicodeEncodeError:
            # Surrogates can't be encoded
            return None
        result = bytearray()
        for byte in encoded:
            if byte in self._unescaped:
                result.append(byte)
            elif byte in _UPPERCASE:
                result.append(_UPPERCASE_MARKER)
                result.append(byte + 32)
            else:
                result += b"%%%02X" % byte
        return result.decode("ascii")

    @override
    def componentForDirectoryName(self, name: str) -> str | None:
        if name == _EMPTY_COMPONENT:
            return ""
        if not name.isascii():
            return None
        data = name.encode("ascii")
        result = bytearray()
        index = 0
        while index < len(data):
            byte = data[index]
            if byte in self._unescaped:
                result.append(byte)
                index += 1
            elif byte == _UPPERCASE_MARKER:
                if index + 1 >= len(data) or data[index + 1] not in _LOWERCASE:
                    return None
                result.append(data[index + 1] - 32)
                index += 2
            elif byte == _PERCENT_MARKER:
                digits = data[index + 1:index + 3]
                if len(digits) != 2 or any(digit not in _HEX_DIGITS for digit in digits):
                    return None
                result.append(int(digits, 16))
                index += 3
            else:
                return None
        try:
            component = result.decode()
        except UnicodeDecodeError:
            return None
        # Reject non-canonical names (e.g. `%61` for `a`, or `^a` if uppercase letters are not escaped)
        if self.directoryName(component) != name:
            return None
        return component


class PlainDirectoryNaming(DirectoryNaming):
    """
    A directory naming that uses path components as directory names without changes.

    This produces the most readable directory names, but only supports components that are valid directory names:
    Components must not be empty, must not start with `.`, must not contain path separators or null characters,
    and must not be the name of a samples file (`samples.bin` or `samples.txt`).
    Other components are rejected by `FileStorage`, and the error is reported to the logger.

    Note: On case-insensitive file systems, components differing only in case (e.g. `a` and `A`) share the same directory.
    Use this naming only if all components are known to be compatible with the file system.
    """

    @override
    def directoryName(self, component: str) -> str | None:
        return component

    @override
    def componentForDirectoryName(self, name: str) -> str | None:
        return name
