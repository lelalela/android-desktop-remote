"""Cross-platform single-instance guard using Qt local sockets."""

from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket


DEFAULT_SERVER_NAME = "phone-remote-single-instance"


class SingleInstanceGuard(QObject):
    """Ensures only one app instance runs and forwards wakeup signals to it."""

    activate_requested = pyqtSignal()

    def __init__(self, server_name: str = DEFAULT_SERVER_NAME) -> None:
        super().__init__()
        self._server_name = server_name
        self._server: QLocalServer | None = None

    def try_notify_running(self, timeout_ms: int = 300) -> bool:
        """If an instance is already listening, ask it to show its window and return True."""
        socket = QLocalSocket()
        socket.connectToServer(self._server_name)
        if not socket.waitForConnected(timeout_ms):
            return False

        socket.write(b"SHOW\n")
        socket.waitForBytesWritten(timeout_ms)
        socket.disconnectFromServer()
        return True

    def start_server(self) -> bool:
        """Start listening for activation messages, clearing stale sockets if needed."""
        server = QLocalServer(self)
        server.newConnection.connect(self._on_new_connection)
        if not server.listen(self._server_name):
            QLocalServer.removeServer(self._server_name)
            if not server.listen(self._server_name):
                return False
        self._server = server
        return True

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            conn.waitForReadyRead(100)
            payload = bytes(conn.readAll()).decode("utf-8", errors="ignore")
            conn.close()
            if "SHOW" in payload or not payload.strip():
                self.activate_requested.emit()

    def close(self) -> None:
        """Close the local server socket on application exit."""
        if self._server is not None:
            self._server.close()
            self._server = None
