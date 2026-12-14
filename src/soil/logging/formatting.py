def formatMessage(message: str, args: tuple[object, ...]) -> str:
    """
    Insert the arguments into a log message using `%` formatting.

    Never raises, so that a faulty log call can't interrupt the code which is
    being logged. If formatting fails, the unformatted message is returned
    together with the error and the arguments.

    :param message: The message with `%` placeholders
    :param args: The arguments for the placeholders
    :return: The formatted message
    """
    try:
        return message % args
    except Exception as error:
        try:
            details = f"{type(error).__name__}: {error}; arguments: {args!r}"
        except Exception:
            # The arguments or the error can't be converted to a string
            details = f"{type(error).__name__}; arguments can't be displayed"
        return f"{message} [formatting error: {details}]"
