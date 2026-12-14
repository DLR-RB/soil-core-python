from datetime import UTC, datetime, timedelta

from .convertible import ValueConvertible
from .value import Value


class Timestamp(datetime, ValueConvertible):
    """
    A SOIL timestamp.

    All timestamps are in UTC. A timestamp created without a time zone
    is interpreted as UTC, so timestamps can always be compared.
    """

    def __new__(cls, *args, **kwargs):  # type: ignore
        instance = super().__new__(cls, *args, **kwargs)  # type: ignore
        if instance.tzinfo is None:
            instance = super().__new__(  # type: ignore
                cls,
                instance.year, instance.month, instance.day,
                instance.hour, instance.minute, instance.second,
                instance.microsecond,
                tzinfo=UTC,
                fold=instance.fold,
            )
        return instance

    @classmethod
    def current(cls) -> 'Timestamp':
        """ The current time in UTC """
        return cls.now(tz=UTC)

    def adding(self, interval: float) -> 'Timestamp':
        """ Create a new timestamp by adding the given interval to this timestamp """
        seconds = self.timeIntervalSince1970 + interval
        return Timestamp.fromTimeIntervalSince1970(seconds)

    @property
    def timeIntervalSince1970(self) -> float:
        """ The seconds since 1.1.1970 """
        return self.timestamp()

    @classmethod
    def fromTimeIntervalSince1970(cls, seconds: float) -> 'Timestamp':
        """ Create a timestamp from the seconds since 1.1.1970 """
        # Note: We don't use: cls.fromtimestamp(seconds, UTC)
        # because this would rely on the platforms C library,
        # and on Windows it has problems with negative dates,
        # so Timestamp.fromTimeIntervalSince1970(-100000, UTC)
        # would likely fail
        epoch = cls(1970, 1, 1, tzinfo=UTC)
        return epoch + timedelta(seconds=seconds)

    @classmethod
    def fromTimeIntervalSince1970Clamped(cls, seconds: float) -> 'Timestamp':
        """
        Create a timestamp from the seconds since 1.1.1970, limited to the supported range.

        Values outside of the range (including infinity) result in the earliest
        or latest timestamp, which are in the years 1 and 9999.
        This is used to decode timestamps received from other components.

        Raises
        ------
        ValueError
            If ``seconds`` is NaN.
        """
        try:
            return cls.fromTimeIntervalSince1970(seconds)
        except OverflowError:
            if seconds > 0:
                return cls(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
            return cls(1, 1, 1, tzinfo=UTC)

    @classmethod
    def fromDatetime(cls, dt: datetime) -> 'Timestamp':
        """ Create a timestamp from a datetime object (without a time zone, UTC is assumed) """
        return cls(
            dt.year, dt.month, dt.day,
            dt.hour, dt.minute, dt.second,
            dt.microsecond,
            tzinfo = dt.tzinfo,
            fold = dt.fold,
        )

    def format(self) -> str:
        """ Convert the timestamp to a string with the date and time """
        return self.strftime("%d.%m.%Y %H:%M:%S")

    def isVeryCloseTo(self, other: 'Timestamp', maxDifference: float = 0.001) -> bool:
        return abs(self.timestamp() - other.timestamp()) < maxDifference


    @classmethod
    def fromValue(cls, value: Value) -> 'Timestamp':
        """
        Create a timestamp from a DOUBLE value (seconds since 1970).

        Raises
        ------
        TypeError
            If ``value`` is not a ``Value``.
        ValueError
            If ``value`` is not a DOUBLE.
        """
        seconds = value.doubleValue
        if seconds is None:
            raise ValueError(f"expected a DOUBLE value, got {value.type}")
        return cls.fromTimeIntervalSince1970(seconds)

    def toValue(self) -> Value:
        """ Convert timestamp into value type"""
        return Value(self.timeIntervalSince1970)