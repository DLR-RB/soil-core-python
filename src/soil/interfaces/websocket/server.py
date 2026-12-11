import asyncio
from collections.abc import Awaitable, Callable

import websockets
from websockets import ServerConnection

from ...logging import Logger, NoLogger
from .connection import WebSocketConnection


class WebSocketServer:
    """
    A class to provide a web socket server.

    This class expects frame-based communication using bytes
    """

    def __init__(self, *,
        host: str = 'localhost',
        port: int,
        path: str | None = None,
        logger: Logger | None = None
    ) -> None:
        self.host = host
        self.port = port
        if path is not None:
            self.path = "/" + path.lstrip("/").rstrip("/") # Ensure a single slash leading the path
        else:
            self.path = None
        self.log = logger or NoLogger()
        self._connectionListener: Callable[[WebSocketConnection], Awaitable[None]] | None = None
        self._server = None

    def onConnection(
        self,
        consumer: Callable[[WebSocketConnection], Awaitable[None]] | None,
    ) -> None:
        """
        Register a consumer of incoming connections.

        :param consumer: The new consumer of incoming connections.
        """
        self._connectionListener = consumer

    @property
    def isRunning(self) -> bool:
        """
        Indicate if the server is running.

        :return: True if the server is running.
        """
        return self._server is not None and self._server.is_serving()

    async def serve(self) -> bool:
        """
        Start the websocket server.
        """
        if self.isRunning:
            self.log.info("Already started")
            return True
        try:
            self._server = await websockets.serve(self._handler, self.host, self.port)
            self.port = self._server.sockets[0].getsockname()[1]
            self.log.info(f"Listening on ws://{self._connectionUri}")
            return True
        except Exception as e:
            self.log.error(f"Failed to start on ws://{self._connectionUri}: {e}")
            return False
        

    @property
    def _connectionUri(self) -> str:
        base = f"{self.host}:{self.port}"
        if self.path is None:
            return base
        return base + self.path

    async def _handler(self, websocket: ServerConnection):
        """
        Handles each incoming connection.
        """
        if self.path is not None:
            if websocket.request is None:
                self.log.warning("Ignoring connection without a request")
                return
            if websocket.request.path != self.path: # Path contains leading slash
                self.log.warning(f"Ignoring connection on invalid path: {websocket.request.path}")
                await websocket.close(code=1008, reason="Invalid path")
                return
            
        self.log.info(f"New client connected: {websocket.remote_address} ({websocket.state})")
        if self._connectionListener is None:
            self.log.warning("No handler registered for connected client")
            return
        connection = WebSocketConnection(websocket, logger=self.log)
        await self._connectionListener(connection)
        await websocket.wait_closed()

    async def close(self) -> None:
        if self._server is None:
            return
        server, self._server = self._server, None
        # Only stop listening, keep established connections open.
        # websockets' Server.close() defers this to a background task (and would
        # wait for all handlers), so on Windows the port can still accept
        # connections right after close(). Close the listening sockets directly.
        server.server.close()
        # Let websockets do its own cleanup in the background (not awaited, as it
        # waits for all connection handlers), without closing open connections.
        server.close(close_connections=False)
        await asyncio.sleep(0) # Let the loop process the closed sockets
