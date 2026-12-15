"""
Conversion between path components and directory names, used by `FileStorage`.
"""

import os
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import override

from .segments import SegmentFileNames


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

_EXTENSION = re.compile(r"\.[a-z0-9]{1,16}")
""" The extensions that are kept as-is by naming with `preserveExtension` """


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
    or with hidden files. With `preserveExtension`, the only exception is the extension of a component (see below).
    Note that escaping increases the length of the name, and file systems typically limit names to 255 bytes.
    """

    def __init__(self, escapeUppercaseLetters: bool = True, preserveExtension: bool = False) -> None:
        """
        Create an escaped directory naming.

        Parameters
        ----------
        escapeUppercaseLetters:
            Escape uppercase letters (e.g. `^a` for `A`).
            Disable this to get more readable directory names, but only if the file system is case-sensitive,
            since path components differing only in case (e.g. `a` and `A`) would otherwise share the same directory.
        preserveExtension:
            Keep the extension of a component as-is, and escape only the part before it
            (e.g. `Config.json` becomes `^config.json`, and `a.tar.gz` becomes `a%2Etar.gz`).
            This keeps file names recognizable by their extension (e.g. in `FileSystemStorage`).
            An extension is a `.` followed by 1 to 16 lowercase letters or digits, after a non-empty name.
            Components without such an extension (e.g. `a.PNG`, `.hidden` or `a.`) are escaped completely.
            Since the escaped name contains no other `.`, the extension is always the last one.
        """
        self.escapeUppercaseLetters = escapeUppercaseLetters
        self.preserveExtension = preserveExtension
        self._unescaped = _ALWAYS_UNESCAPED if escapeUppercaseLetters else _ALWAYS_UNESCAPED | _UPPERCASE

    @override
    def directoryName(self, component: str) -> str | None:
        if not component:
            return _EMPTY_COMPONENT
        if self.preserveExtension:
            index = component.rfind(".")
            if index > 0 and _EXTENSION.fullmatch(component, index):
                name = self._escape(component[:index])
                return None if name is None else name + component[index:]
        return self._escape(component)

    def _escape(self, component: str) -> str | None:
        """ Escape all characters of a component """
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
        extension = ""
        if self.preserveExtension:
            index = name.rfind(".")
            if index > 0 and _EXTENSION.fullmatch(name, index):
                name, extension = name[:index], name[index:]
        component = self._unescape(name)
        if component is None:
            return None
        component += extension
        # Reject non-canonical names (e.g. `%61` for `a`, or `^a` if uppercase letters are not escaped)
        if self.directoryName(component) != name + extension:
            return None
        return component

    def _unescape(self, name: str) -> str | None:
        """ Reverse the escaping of an ASCII name """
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
            return result.decode()
        except UnicodeDecodeError:
            return None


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


def validDirectoryName(naming: DirectoryNaming, component: str, reserved: Iterable[SegmentFileNames]) -> str | None:
    """
    Convert a path component to a directory name, if the name can be used for a node.

    Parameters
    ----------
    naming:
        The conversion between path components and directory names
    component:
        The path component of a node
    reserved:
        The names of the samples files (and their segments), which can't be used as directory names

    Returns
    -------
    The directory name, or `None`, if the naming doesn't support the component, or the name is not valid
    """
    name = naming.directoryName(component)
    if (
        not name
        or name.startswith(".")
        or any(separator and separator in name for separator in ("/", "\0", os.sep, os.altsep))
        or any(names.isSegmentName(name) for names in reserved)
    ):
        return None
    try:
        length = len(name.encode())
    except UnicodeEncodeError:
        return None
    return name if length <= 255 else None
