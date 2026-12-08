from typing import override

from ...data import Value, ValueType
from ...messaging import Message, MessageEncoding
from .decode import MessageDecoder, decodeMessage
from .encode import MessageEncoder, encodeMessage


class BinaryEncoding(MessageEncoding):

    @override
    def encode(self, message: Message) -> bytes:
        """
        Convert a message to binary data for transmission.

        Parameters:
            message (Message):
                The message to encode

        Returns:
            (bytes)
                The binary data of the encoded message
        """
        return encodeMessage(message)


    @override
    def decode(self, data: bytes) -> Message:
        """
        Extract a message from binary data.

        Parameters:
            data(bytes)
                The encoded message

        Returns:
            Message
                The decoded message
        """
        return decodeMessage(data)

    # MARK: Value encoding

    def encodeValue(self, value: Value) -> bytes:
        """ Encode a value including its type, as the type byte followed by the content """
        encoder = MessageEncoder()
        encoder.encodeTypedValue(value)
        return encoder.bytes

    def decodeValue(self, data: bytes) -> Value:
        """ Decode a value encoded with `encodeValue()` """
        decoder = MessageDecoder(data)
        value = decoder.decodeTypedValue()
        decoder.expectEnd()
        return value

    def encodeValueContent(self, value: Value) -> bytes:
        """ Encode only the content of a value, without its type """
        encoder = MessageEncoder()
        encoder.encodeValue(value)
        return encoder.bytes

    def decodeValueContent(self, data: bytes, valueType: ValueType) -> Value:
        """ Decode the content of a value of the given type """
        decoder = MessageDecoder(data)
        value = decoder.decodeValue(valueType)
        decoder.expectEnd()
        return value
