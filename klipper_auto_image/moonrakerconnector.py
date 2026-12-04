import asyncio
import json
import time

import websockets
from websockets import exceptions as ws_exceptions
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as ws_connect

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.exceptions import (
    MoonrakerConnectionError,
    MoonrakerError,
    MoonrakerRPCError,
)
from klipper_auto_image.utils import (
    KlippyState,
    KlippyStateUpdate,
    Message,
    MissingType,
    MoonrakerConnected,
    SubscriptionResponse,
    SubscriptionUpdate,
)

JSON_RPC_VERSION = "2.0"

CHECK_MOONRAKER_LOG = (
    "Moonraker might not be running. If this error persists, check the Moonraker logs."
)
UNKNOWN_MSG = "Unknown message in the websocket response!"
SUCCESSFUL_SUBSCRIPTION = "Successfully subscribed to printer state event"
RE_SUBSCRIBE_MOONRAKER = "Resubscribing to Moonraker printer status caused by an unregistered Moonraker restart"


class MoonrakerConnector:
    def __init__(self, ws_uri):
        self._notifications: asyncio.Queue[Message] = asyncio.Queue()
        self._pending_requests: dict[int, asyncio.Future[dict]] = {}
        self._next_id = 0
        self._ws: ClientConnection | None = None
        self._ws_uri = ws_uri
        self._connected = asyncio.Event()

    async def run(self):
        """
        connects to moonraker using a websocket, see
        https://websocket.org/guides/languages/python/
        and runs reader and monitor
        """
        delay = 1
        while True:
            try:
                await self._connect(self._ws_uri)
            except (ws_exceptions.InvalidHandshake, TimeoutError, OSError) as e:
                logger.debug("Could not connect (%r), retry in %ss", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
                continue

            connected_at = time.monotonic()
            await self._run_connection()  # start
            if time.monotonic() - connected_at > 10:
                delay = 1
            else:
                delay = min(delay * 2, 30)
            await asyncio.sleep(delay)

    async def wait_until_connected(self):
        await self._connected.wait()

    async def next_msg(self):
        return await self._notifications.get()

    async def subscribe(self, printer_objects: dict[str, list | None]):
        msg = await self._rpc_call(
            "printer.objects.subscribe", params={"objects": printer_objects}
        )
        # Example:
        # {
        #     "eventtime": 578243.57824499,
        #     "status": {
        #         "gcode_move": {
        #             "absolute_coordinates": true,
        #             "absolute_extrude": true,
        #             "extrude_factor": 1,
        #             "gcode_position": [0, 0, 0, 0],
        #             "homing_origin": [0, 0, 0, 0],
        #             "position": [0, 0, 0, 0],
        #             "speed": 1500,
        #             "speed_factor": 1
        #         },
        #         "toolhead": {
        #             "position": [0, 0, 0, 0],
        #             "status": "Ready"
        #         }
        #     }
        # }
        result = msg["result"]
        moonraker_time = result["eventtime"]
        status_of_objects = result["status"]
        return SubscriptionResponse(
            objects_status=status_of_objects, moonraker_time=moonraker_time
        )

    async def query(self, method: str, params: dict):
        return await self._rpc_call(method, params)

    def ws_active(self):
        return self._ws is not None and self._ws.state is websockets.State.OPEN

    async def _connect(self, ws_uri):
        self._ws = await ws_connect(ws_uri)
        self._connected.set()
        self._put_notification(MoonrakerConnected(True))
        logger.info(f"Client is connected to Moonraker Websocket at {ws_uri}")

    async def _close(self, ws):
        self._connected.clear()
        self._ws = None
        await ws.close()

    async def _run_connection(self):
        """
        Monitors server info endpoint and messages
        """
        cause = None
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self._ws_reader(self._ws))
                tg.create_task(self._server_info_monitor())
        except* ws_exceptions.ConnectionClosedOK as eg:
            for exc in eg.exceptions:
                logger.debug("Moonraker closed the connection: %s", exc)
            cause = eg
        except* ws_exceptions.ConnectionClosedError as eg:
            for exc in eg.exceptions:
                logger.info("Connection to Moonraker lost: %s", exc)
            cause = eg
        except* Exception as eg:
            logger.exception("Unexpected error in Moonraker connection")
            cause = eg
        finally:
            await self._close(self._ws)
            lost = MoonrakerConnectionError("Connection to Moonraker lost")
            lost.__cause__ = cause
            self._fail_all_pending(lost)
            self._put_notification(MoonrakerConnected(False))

    async def _ws_reader(self, ws):
        # Should never exit cleanly
        while True:
            raw = await ws.recv()
            try:
                self._dispatch(raw)
            except (ValueError, KeyError, TypeError) as e:
                logger.warning(
                    "Skipping malformed message from Moonraker (%r): %.200s", e, raw
                )

    def _dispatch(self, raw):
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            raise TypeError(f"expected a JSON object, got {type(msg).__name__}")

        msg_id = msg.get("id")
        if msg_id is not None:
            future = self._pending_requests.pop(msg_id, None)
            if future is None:
                logger.debug("Reply to unknown or abandoned request id %s", msg_id)
            elif not future.done():
                future.set_result(msg)
            return

        method = msg.get("method")
        if method is not None:
            for notification in self._handle_incoming_message(msg):
                self._put_notification(notification)

    def _handle_incoming_message(self, msg):
        """See:
        https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/?h=subscr#subscription-updates
        https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/#klippy-ready
        https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/#klippy-shutdown
        https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/#klippy-disconnected
        """
        method = msg.get("method")
        if method == "notify_status_update":  # subscription updates
            # Example:
            # {
            #     "jsonrpc": "2.0",
            #     "method": "notify_status_update",
            #     "params": [
            #         {
            #             "gcode_move": {
            #                 "speed": 1500,
            #             },
            #             "toolhead": {
            #                 "status": "Ready"
            #             }
            #         },
            #         578243.57824499
            #     ]
            # }
            objects_changed, moonraker_time = msg["params"]
            return [
                SubscriptionUpdate(
                    moonraker_time=moonraker_time,
                    objects_changed=objects_changed,
                )
            ]
        elif method == "notify_klippy_ready":  # automatic
            return [KlippyStateUpdate(klippy_state=KlippyState.READY)]
        elif method == "notify_klippy_shutdown":  # automatic
            return [KlippyStateUpdate(klippy_state=KlippyState.SHUTDOWN)]
        elif method == "notify_klippy_disconnected":  # automatic
            return [KlippyStateUpdate(klippy_state=KlippyState.DISCONNECTED)]
        return []

    def _put_notification(self, notification):
        self._notifications.put_nowait(notification)
        qsize = self._notifications.qsize()
        if qsize % 500 == 0:
            logger.warning("The message queue is growing ... Queue size: %s", qsize)

    async def _rpc_call(self, method, params=None):
        if not self.ws_active():
            raise MoonrakerConnectionError("Client is not connected to Moonraker")
        msg_id = self._allocate_id()
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending_requests[msg_id] = future
        try:
            await self._send_json(
                {
                    "jsonrpc": JSON_RPC_VERSION,
                    "method": method,
                    "params": params or {},
                    "id": msg_id,
                },
                self._ws,
            )
            response = await future
        finally:
            self._pending_requests.pop(msg_id, None)
        if "error" in response:
            err = response["error"]
            raise MoonrakerRPCError(method, err.get("code"), err.get("message", ""))
        if "result" not in response:
            raise MoonrakerRPCError(
                method, None, "Response had neither 'result' nor 'error'"
            )
        return response

    async def _send_json(self, payload, ws):
        try:
            await ws.send(json.dumps(payload))
        except ws_exceptions.ConnectionClosed as e:
            raise MoonrakerConnectionError(
                "Connection to Moonraker lost while sending"
            ) from e

    def _allocate_id(self):
        self._next_id += 1
        return self._next_id

    def _fail_all_pending(self, exc: Exception):
        for future in self._pending_requests.values():
            if not future.done():
                future.set_exception(exc)
        self._pending_requests.clear()

    async def _server_info_monitor(self):
        delay = 10
        while True:
            try:
                msg = await self._rpc_call("server.info")
            except MoonrakerError as e:
                logger.debug("Moonraker error: %s", e)
            else:
                result = msg["result"]
                klippy_state = result["klippy_state"]
                # klippy_connected = result["klippy_connected"]

                try:
                    normalised_state = KlippyState(klippy_state)
                except ValueError:
                    logger.warning("Unknown state: %s", klippy_state)
                    normalised_state = MissingType.MISSING
                # msg = ServerInfo(
                #     klippy_connected=klippy_connected, klippy_state=normalised_state
                # )  # two sent here!? will deal with this later
                # self._put_notification(msg)

                msg = KlippyStateUpdate(
                    klippy_state=normalised_state
                )  # two sent here!? will deal with this later
                self._put_notification(msg)

            await asyncio.sleep(delay)
