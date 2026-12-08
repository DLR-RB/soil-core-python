import sys
from abc import abstractmethod
from base64 import b64decode, b64encode
from enum import Enum
from json import dumps, loads
from math import isfinite, isinf, isnan
from typing import Any, override
from unicodedata import normalize

from ...data import Path, Sample, SampleTree, Timestamp, Value, ValueType
from ...messaging import Message, MessageEncoding, MessageType


class JsonKey(Enum):
    """ A key used in JSON encoding """

    MESSAGE_TYPE = 0
    VALUE_TYPE = 1
    PATH = 2
    COUNT = 3
    DEPTH = 4
    TIME = 5
    END = 6
    ID = 7
    SAMPLES = 8
    CHILDREN = 9
    VALUE = 10


_NON_FINITE = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf")}
""" The text representations of non-finite doubles """


class GenericJsonEncoding(MessageEncoding):
    """ A generic JSON encoder that can be subclassed to provide customization of keys and encoding logic """

    @abstractmethod
    def _fieldName(self, key: JsonKey) -> str:
        ...

    @abstractmethod
    def _encodeMessageType(self, type: MessageType) -> int | str:
        ...

    @abstractmethod
    def _decodeMessageType(self, raw: Any) -> MessageType:
        ...

    @abstractmethod
    def _encodeValueType(self, type: ValueType) -> int | str:
        ...

    @abstractmethod
    def _decodeValueType(self, raw: Any) -> ValueType:
        ...

    # MARK: MessageEncoding

    @override
    def encode(self, message: Message) -> bytes:
        converted = self._encodeMessage(message)
        return dumps(converted, allow_nan=False).encode('utf-8')

    @override
    def decode(self, data: bytes) -> Message:
        return self._decodeMessage(_parse(data))

    # MARK: Value encoding

    def encodeValue(self, value: Value) -> bytes:
        """ Encode a value including its type, as an array `[type, value]` """
        return _dumpCompact([self._encodeValueType(value.type), self._encodeValue(value)])

    def decodeValue(self, data: bytes) -> Value:
        """ Decode a value encoded with `encodeValue()` """
        raw = _parse(data)
        if not isinstance(raw, list) or len(raw) != 2: # pyright: ignore[reportUnknownArgumentType]
            raise ValueError("A tagged value must be an array of type and value")
        return self._decodeValueWithType(raw[1], raw[0])

    def encodeValueContent(self, value: Value) -> bytes:
        """ Encode only the content of a value, without its type """
        return _dumpCompact(self._encodeValue(value))

    def decodeValueContent(self, data: bytes, valueType: ValueType) -> Value:
        """ Decode the content of a value of the given type """
        return self._decodeContent(_parse(data), valueType)

    # MARK: Encoding

    def _encodeMessage(self, message: Message) -> dict[str, Any]:
        result:  dict[str, Any] = dict()
        # Only encode message type if not a data message
        if message.type != MessageType.DATA:
            result[self._fieldName(JsonKey.MESSAGE_TYPE)] = self._encodeMessageType(message.type)
        # If the path is absent, then it defaults to an empty path
        if not message.path.isEmpty:
            # Single-component paths are encoded as a plain string
            pathKey = self._fieldName(JsonKey.PATH)
            if len(message.path) == 1:
                result[pathKey] = message.path[0]
            else:
                result[pathKey] = message.path

        # There is a possibly invalid message where the `time` is set in addition to data being present
        # We ensure that the timestamp is not written into the message if any samples are provided
        # so that decoding does not fail
        # Data fields are only used in data messages
        if message.type == MessageType.DATA:
            self._encodeTree(message.data, result, message.time is None)

        if message.count is not None:
            result[self._fieldName(JsonKey.COUNT)] = message.count
        if message.depth is not None:
            result[self._fieldName(JsonKey.DEPTH)] = message.depth
        self._encodeTime(result, message.time)
        self._encodeTime(result, message.end, JsonKey.END)
        if message.id is not None:
            result[self._fieldName(JsonKey.ID)] = message.id
        return result

    def _encodeTime(self, container: dict[str, Any], time: Timestamp | None, key: JsonKey = JsonKey.TIME) -> None:
        if time is None:
            return
        container[self._fieldName(key)] = time.timeIntervalSince1970

    def _encodeTree(self, tree: SampleTree, container: dict[str, Any], canUseRoot: bool) -> None:
        samples = tree.samples
        if len(samples) == 1 and canUseRoot:
            # Encode a single sample at the top-level of the container,
            # but only if the 'time' field is not already used
            self._encodeSample(samples[0], container)
        elif len(samples) >= 1:
            container[self._fieldName(JsonKey.SAMPLES)] = [self._encodeSample(s, dict()) for s in samples]

        children = tree.children
        if len(children) == 0:
            return
        childList: dict[str, Any] = dict()
        for name, child in children.items():
            childContainer: dict[str, Any] = dict()
            self._encodeTree(child, childContainer, canUseRoot=True)
            childList[name] = childContainer
        container[self._fieldName(JsonKey.CHILDREN)] = childList

    def _encodeSample(self, sample: Sample, container: dict[str, Any]) -> dict[str, Any]:
        self._encodeValueInContainer(sample.value, container)
        self._encodeTime(container, sample.timestamp)
        return container

    def _encodeValueInContainer(self, value: Value, container: dict[str, Any]) -> None:
        valueType = value.type
        match valueType:
            case ValueType.INTEGER | ValueType.DATA | ValueType.LIST | ValueType.MAP:
                needsType = True
            case ValueType.DOUBLE:
                # Non-finite numbers are text, and would otherwise be decoded as strings
                needsType = not isfinite(value.value) # pyright: ignore[reportArgumentType]
            case ValueType.STRING | ValueType.NONE | ValueType.PATH:
                needsType = False
        if needsType:
            container[self._fieldName(JsonKey.VALUE_TYPE)] = self._encodeValueType(valueType)
        container[self._fieldName(JsonKey.VALUE)] = self._encodeValue(value)

    def _encodeValue(self, value: Value) -> Any:
        inner = value.value
        if isinstance(inner, bool):
            # Booleans are integers in SOIL
            return int(inner)
        elif isinstance(inner, float):
            if isnan(inner):
                return "nan"
            if isinf(inner):
                return "inf" if inner > 0 else "-inf"
            return inner
        elif isinstance(inner, bytes):
            return b64encode(inner).decode('ascii')
        elif isinstance(inner, Path):
            # Note: Path must be checked before list, because it is also a list
            return inner
        elif isinstance(inner, list):
            # Flatten nested values to [type, value, type, value, ...]
            items: list[Any] = []
            for element in inner:
                items.append(self._encodeValueType(element.type))
                items.append(self._encodeValue(element))
            return items
        elif isinstance(inner, dict):
            # Flatten nested values to [key, type, value, ...]
            items = []
            for key, element in inner.items():
                items.append(key)
                items.append(self._encodeValueType(element.type))
                items.append(self._encodeValue(element))
            return items
        else:
            return inner

    # MARK: Decoding

    def _decodeMessage(self, raw: Any) -> Message:
        if not isinstance(raw, dict):
            raise ValueError("Top-level JSON is not a dict")

        container: dict[str, Any] = raw # pyright: ignore[reportUnknownVariableType]

        type_msg = self._decodeMessageTypeFromContainer(container)
        path = self._decodePath(container)

        count = self._decodeUnsigned(container, JsonKey.COUNT)
        depth = self._decodeUnsigned(container, JsonKey.DEPTH)
        id = self._decodeInt(container, JsonKey.ID)
        end = self._decodeTime(container, JsonKey.END)

        # Data fields are ignored in all messages except data messages
        isData = type_msg == MessageType.DATA
        data = self._decodeTree(container) if isData else SampleTree()

        # Note: If a sample is encoded at the top level of a data message,
        # then the timestamp refers to it, and is ignored here
        time = None
        if not (isData and self._hasSample(container)):
            time = self._decodeTime(container)

        return Message(type_msg, path, data, count, depth, time, end, id)

    def _decodeMessageTypeFromContainer(self, container: dict[str, Any]) -> MessageType:
        rawType = container.get(self._fieldName(JsonKey.MESSAGE_TYPE))
        if rawType is None:
            return MessageType.DATA
        return self._decodeMessageType(rawType)

    def _decodePath(self, container: dict[str, Any]) -> Path:
        rawPath = container.get(self._fieldName(JsonKey.PATH))
        if rawPath is None:
            return Path()
        # Note: Single-component paths can be encoded as plain strings
        if isinstance(rawPath, str):
            return _createPathFromList([rawPath])
        if not isinstance(rawPath, list):
            raise ValueError("Message path must be a list of strings")
        return _createPathFromList(rawPath) # pyright: ignore[reportUnknownArgumentType]

    def _decodeInt(self, container: dict[str, Any], key: JsonKey) -> int | None:
        field = self._fieldName(key)
        raw = container.get(field)
        if raw is None:
            return None
        return _toInt(raw, f"Field '{field}'")

    def _decodeUnsigned(self, container: dict[str, Any], key: JsonKey) -> int | None:
        value = self._decodeInt(container, key)
        return None if value is None else max(value, 0)

    def _decodeTime(self, container: dict[str, Any], key: JsonKey = JsonKey.TIME) -> Timestamp | None:
        field = self._fieldName(key)
        raw = container.get(field)
        if raw is None:
            return None
        # Check boolean, since it is a subclass of int
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"Field '{field}' ({raw}) must be a number, not {type(raw)}")
        try:
            return Timestamp.fromTimeIntervalSince1970(float(raw))
        except (OverflowError, OSError, ValueError) as e:
            raise ValueError(f"Field '{field}' is not a supported timestamp: {e}") from e

    def _hasSample(self, container: dict[str, Any]) -> bool:
        """ Check if an object contains a sample, which requires a value or a type """
        return self._fieldName(JsonKey.VALUE) in container or self._fieldName(JsonKey.VALUE_TYPE) in container

    def _decodeTree(self, container: dict[str, Any]) -> SampleTree:
        samples = self._decodeSamples(container)

        # The value of the node counts as its first sample
        if self._hasSample(container):
            samples.insert(0, self._decodeSample(container))

        children = self._decodeChildren(container)
        # The sort is stable, so the last sample in the message wins for equal timestamps
        return SampleTree(sorted(samples), children)

    def _decodeChildren(self, container: dict[str, Any]) -> dict[str, SampleTree]:
        field = self._fieldName(JsonKey.CHILDREN)
        raw = container.get(field)
        if raw is None:
            return dict()
        if not isinstance(raw, dict):
            raise ValueError(f"Field '{field}' must be a dictionary, not {type(raw)}")

        children: dict[str, SampleTree] = dict()
        for name, child in raw.items(): # pyright: ignore[reportUnknownVariableType]
            if not isinstance(name, str):
                raise ValueError(f"Field '{field}' must have string keys, not {type(name)}") # pyright: ignore[reportUnknownArgumentType]
            if not isinstance(child, dict):
                raise ValueError(f"Field '{field}' must have dictionary values, not {type(child)}")  # pyright: ignore[reportUnknownArgumentType]
            # Equivalent names are the same node, and the last occurrence is used
            children[_normalizeName(name)] = self._decodeTree(child) # pyright: ignore[reportUnknownArgumentType]
        return children

    def _decodeSamples(self, container: dict[str, Any]) -> list[Sample]:
        field = self._fieldName(JsonKey.SAMPLES)
        raw = container.get(field)
        if raw is None:
            return list()
        if not isinstance(raw, list):
            raise ValueError(f"Field '{field}' must be a list, not {type(raw)}")
        samples = [self._decodeSampleFromListElement(e) for e in raw] # pyright: ignore[reportUnknownVariableType]
        return [sample for sample in samples if sample is not None]

    def _decodeSampleFromListElement(self, element: Any) -> Sample | None:
        if not isinstance(element, dict):
            raise ValueError(f'Sample must be represented as a dictionary, not {type(element)}')
        if not self._hasSample(element): # pyright: ignore[reportUnknownArgumentType]
            return None
        return self._decodeSample(element) # pyright: ignore[reportUnknownArgumentType]

    def _decodeSample(self, container: dict[str, Any]) -> Sample:
        value = self._decodeValueFromContainer(container)
        timestamp = self._decodeTime(container)
        return Sample(value, timestamp)

    def _decodeValueFromContainer(self, container: dict[str, Any]) -> Value:
        typeField = self._fieldName(JsonKey.VALUE_TYPE)
        valueField = self._fieldName(JsonKey.VALUE)
        rawValue = container.get(valueField)
        if typeField in container:
            # A missing value is only valid for the null type, which is checked here
            return self._decodeValueWithType(rawValue, container[typeField])
        # Detect the type from the value alone
        if rawValue is None:
            return Value(None)
        if isinstance(rawValue, str):
            return Value(rawValue)
        if isinstance(rawValue, bool):
            return Value(int(rawValue))
        if isinstance(rawValue, (int, float)):
            return Value(_toDouble(rawValue))
        if isinstance(rawValue, list):
            path = _createPathFromList(rawValue) # pyright: ignore[reportUnknownArgumentType]
            return Value(path)
        raise ValueError(f"Field '{valueField}' has unknown type {type(rawValue)}")

    def _decodeValueWithType(self, rawValue: Any, rawType: Any) -> Value:
        return self._decodeContent(rawValue, self._decodeValueType(rawType))

    def _decodeContent(self, rawValue: Any, valueType: ValueType) -> Value:
        match valueType:
            case ValueType.INTEGER:
                if isinstance(rawValue, bool):
                    return Value(int(rawValue))
                return Value(_toInt(rawValue, "Integer value"))
            case ValueType.DOUBLE:
                if isinstance(rawValue, str) and rawValue in _NON_FINITE:
                    return Value(_NON_FINITE[rawValue])
                if isinstance(rawValue, bool) or not isinstance(rawValue, (int, float)):
                    raise ValueError(f"Value type declares double, but value is {type(rawValue)}")
                return Value(_toDouble(rawValue))
            case ValueType.STRING:
                if not isinstance(rawValue, str):
                    raise ValueError(f"Value type declares string, but value is {type(rawValue)}")
                return Value(rawValue)
            case ValueType.DATA:
                if not isinstance(rawValue, str):
                    raise ValueError(f"Value type declares data, but value is {type(rawValue)}")
                try:
                    rawBytes = b64decode(rawValue, validate=True)
                except ValueError as e:
                    raise ValueError(f"Value data is not valid base64: {e}") from e
                return Value(rawBytes)
            case ValueType.PATH:
                if isinstance(rawValue, str):
                    return Value(_createPathFromList([rawValue]))
                if not isinstance(rawValue, list):
                    raise ValueError(f"Value type declares path, but value is {type(rawValue)}")
                path = _createPathFromList(rawValue) # pyright: ignore[reportUnknownArgumentType]
                return Value(path)
            case ValueType.LIST:
                # Lists are encoded as (type, value, type, value, ...)
                if not isinstance(rawValue, list):
                    raise ValueError(f"Value type declares list, but value is {type(rawValue)}")
                if len(rawValue) % 2 != 0: # pyright: ignore[reportUnknownArgumentType]
                    raise ValueError("List value must contain type/value pairs")
                items: list[Value] = []
                for i in range(0, len(rawValue), 2): # pyright: ignore[reportUnknownArgumentType]
                    items.append(self._decodeValueWithType(rawValue[i + 1], rawValue[i]))
                return Value(items)
            case ValueType.MAP:
                if not isinstance(rawValue, list):
                    raise ValueError(f"Value type declares map / dict, but value is {type(rawValue)}")
                if len(rawValue) % 3 != 0: # pyright: ignore[reportUnknownArgumentType]
                    raise ValueError("Map value must contain key/type/value triples")
                entries: dict[str, Value] = dict()
                for i in range(0, len(rawValue), 3): # pyright: ignore[reportUnknownArgumentType]
                    k, t, v = rawValue[i], rawValue[i + 1], rawValue[i + 2] # pyright: ignore[reportUnknownVariableType]
                    if not isinstance(k, str):
                        raise ValueError(f"Map keys must be strings, not {type(k)}") # pyright: ignore[reportUnknownArgumentType]
                    entries[_normalizeName(k)] = self._decodeValueWithType(v, t)
                return Value(entries)
            case ValueType.NONE:
                if rawValue is not None:
                    raise ValueError(f"Value type declares null, but value is: {rawValue}")
                return Value(None)

def _createPathFromList(rawValue: list[Any]) -> Path:
    for component in rawValue:
        if not isinstance(component, str):
            raise ValueError("Paths must be a list of strings")
    return Path(_normalizeName(component) for component in rawValue)


def _normalizeName(name: str) -> str:
    """ Convert a name to NFC, so that canonically equivalent names are equal """
    return normalize("NFC", name)


def _largestInt() -> int:
    """ The bound for integers that are too large to be parsed """
    digits = sys.get_int_max_str_digits() or sys.int_info.default_max_str_digits
    return 10 ** digits - 1


def _parseInt(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        # Python limits the number of digits it converts, so clamp the value
        return -_largestInt() if text.startswith("-") else _largestInt()


def _rejectConstant(text: str) -> float:
    raise ValueError(f"'{text}' is not valid JSON")


def _parse(data: bytes) -> Any:
    # Only UTF-8 is supported, so don't let `loads` detect other encodings
    return loads(data.decode("utf-8-sig"), parse_int=_parseInt, parse_constant=_rejectConstant)


def _dumpCompact(value: Any) -> bytes:
    return dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _toInt(raw: Any, name: str) -> int:
    """ Convert a JSON number representing a whole number to an integer """
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, float):
        # Numbers like `1e400` are parsed as infinity
        if isinf(raw):
            return _largestInt() if raw > 0 else -_largestInt()
        if raw.is_integer():
            return int(raw)
    raise ValueError(f"{name} ({raw}) must be an integer, not {type(raw)}")


def _toDouble(raw: int | float) -> float:
    try:
        return float(raw)
    except OverflowError:
        return float("inf") if raw > 0 else float("-inf")
