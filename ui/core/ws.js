export function createWsClient({ onConnecting, onOpen, onClose, onEvent, onSendError }) {
  let ws = null;
  let reconnectAttempts = 0;
  let reconnectTimer = null;

  function connect() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws`;
    onConnecting?.();

    const socket = new WebSocket(wsUrl);
    ws = socket;

    socket.addEventListener("open", () => {
      reconnectAttempts = 0;
      onOpen?.();
    });

    socket.addEventListener("message", (msgEvent) => {
      try {
        const data = JSON.parse(msgEvent.data);
        onEvent?.(data);
      } catch (err) {
        console.error("Failed to parse server event:", err);
      }
    });

    socket.addEventListener("close", () => {
      ws = null;
      onClose?.();

      const delay = Math.min(500 * Math.pow(1.6, reconnectAttempts), 5000);
      reconnectAttempts += 1;
      reconnectTimer = setTimeout(connect, delay);
    });

    socket.addEventListener("error", () => {
      // Close handler schedules reconnect.
    });
  }

  function sendCommand(payload) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      onSendError?.("No connection to the server.");
      return false;
    }
    ws.send(JSON.stringify(payload));
    return true;
  }

  return {
    connect,
    sendCommand,
  };
}

