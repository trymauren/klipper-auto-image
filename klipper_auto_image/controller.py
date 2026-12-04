# import asyncio
import asyncio

# from collections import defaultdict
import datetime
import json
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import anyio

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.cameramanager import CameraManager
from klipper_auto_image.datacapturemanager import DataCaptureManager
from klipper_auto_image.exceptions import (
    MoonrakerError,
)

# from klipper_auto_image.defectdetection import DefectDetector
from klipper_auto_image.moonrakerconnector import MoonrakerConnector
from klipper_auto_image.statemachine import PrinterStateMachine
from klipper_auto_image.utils import (
    Action,
    DefectDetector,
    EndSession,
    ImageDefectDetector,
    KlippyState,
    KlippyStateUpdate,
    Message,
    MissingType,
    MoonrakerConnected,
    PrintSession,
    StartCapture,
    StartSession,
    StopCapture,
    SubscriptionResponse,
    SubscriptionUpdate,
    Tick,
)

TZ = ZoneInfo("Europe/Oslo")
METADATA_RETRY_INTERVAL = 5


class Controller:
    def __init__(
        self,
        state_machine: PrinterStateMachine,
        data_capture_manager: DataCaptureManager,
        moonraker_connector: MoonrakerConnector,
        camera_manager: CameraManager,
        defect_detectors: list[DefectDetector],
        printer_objects: dict,
        output_dir: Path,
        frame_queue=None,
    ):
        self._data_capture_manager = data_capture_manager
        self._state_machine = state_machine
        self._moonraker_connector = moonraker_connector
        self._camera_manager = camera_manager
        self._defect_detectors = defect_detectors
        self._printer_objects = printer_objects
        self._output_dir = output_dir
        self._frame_queue = frame_queue
        self._capturing = False
        self._metadata_task = None
        self._metadata_last_attempt = datetime.datetime.min.replace(tzinfo=TZ)
        self._klippy_state = MissingType.MISSING
        self._print_session = MissingType.MISSING

    async def run(self):
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self._moonraker_connector_loop())
            if len(self._defect_detectors):
                for detector in self._defect_detectors:
                    if isinstance(detector, ImageDefectDetector):
                        tg.create_task(self._frame_transfer_loop(detector))
                tg.create_task(self._read_detections_loop())

    async def _moonraker_connector_loop(self):

        while True:
            try:
                msg = await asyncio.wait_for(
                    self._moonraker_connector.next_msg(), timeout=1.0
                )
            except TimeoutError:
                msg = Tick(registered_time=datetime.datetime.now(TZ))

            try:
                await self._handle_msg(msg)
            except Exception:
                logger.exception("Failed to handle %s", msg)

    async def _handle_msg(self, msg: Message):
        actions = self._state_machine.apply(msg)
        await self._execute(actions)

        if (
            isinstance(msg, (SubscriptionResponse, SubscriptionUpdate))
            and self._capturing
            and self._print_session != MissingType.MISSING
        ):
            self._data_capture_manager.push_data(msg)

        if isinstance(msg, MoonrakerConnected) and not msg.connection_up:
            self._klippy_state = MissingType.MISSING

        elif isinstance(msg, KlippyStateUpdate):
            if (
                self._klippy_state != KlippyState.READY
                and msg.klippy_state == KlippyState.READY
            ):
                await self.subscribe()

            self._klippy_state = msg.klippy_state

        if (
            self._print_session != MissingType.MISSING
            and not self._print_session.metadata_saved
            and (self._metadata_task is None or self._metadata_task.done())
            and datetime.datetime.now(TZ) - self._metadata_last_attempt
            >= datetime.timedelta(seconds=METADATA_RETRY_INTERVAL)
        ):
            self._metadata_last_attempt = datetime.datetime.now(TZ)
            self._metadata_task = asyncio.create_task(self.update_metadata())

    async def subscribe(self):
        try:
            msg = await self._moonraker_connector.query("printer.objects.list", {})
            available_objects = msg["result"]["objects"]
            logger.info(
                "Available printer objects:\n%s\nTo log data for these objects, add them to the configuration file.",
                "\n".join(sorted(available_objects)),
            )
            new_printer_objects = {}
            for key, val in self._printer_objects.items():
                if key not in available_objects:
                    logger.info(
                        "Configured printer object %s is not available. Ignoring it.",
                        key,
                    )
                else:
                    new_printer_objects[key] = val
            logger.info(
                "Will subscribe to the following objects:\n%s",
                "\n".join(sorted(new_printer_objects)),
            )
            objects = {**new_printer_objects, "print_stats": None}
            response = await self._moonraker_connector.subscribe(objects)
        except MoonrakerError as e:
            logger.debug("Failed to subscribe: %s", e)
        else:
            await self._handle_msg(response)

    async def _execute(self, actions: list[Action]):
        for action in actions:
            if isinstance(action, StartSession):
                await self._start_session(action.session_id, action.started_at)
            elif isinstance(action, EndSession):
                await self._end_session()
            elif isinstance(action, StartCapture):
                await self._start_capture()
            elif isinstance(action, StopCapture):
                await self._stop_capture()

    async def _start_session(self, session_id: UUID, started_at: datetime.datetime):
        logger.debug("Preparing new print session")
        output_dir = self._output_dir / started_at.strftime("%Y%m%d-%H%M%S")
        self._print_session = PrintSession(
            started_at=started_at,
            print_session_id=session_id,
            data_out_dir=output_dir,
        )
        self._print_session.data_out_dir.mkdir(parents=True, exist_ok=True)
        self._data_capture_manager.start_session(self._print_session)
        self._camera_manager.start_session(self._print_session)

    async def _end_session(self):
        logger.debug("Ending print session")
        if self._print_session == MissingType.MISSING:
            logger.error("No active session to end!")
            return
        # file_path = self._print_session.data_out_dir / "sensor_data.json"
        # await self._data_capture_manager.dump_data(file_path)
        self._data_capture_manager.end_session()
        self._camera_manager.end_session()
        self._print_session = MissingType.MISSING

    async def _start_capture(self):
        logger.debug("Starting capture")
        self._camera_manager.start_capture()
        self._capturing = True

    async def _stop_capture(self):
        logger.debug("Stopping capture")
        self._camera_manager.stop_capture()
        self._capturing = False

    async def update_metadata(self):
        try:  # scheduled taks, must wrap the whole body to catch
            if self._print_session == MissingType.MISSING:
                return
            session = self._print_session
            method = "server.history.list"
            params = {"limit": 1, "order": "desc"}
            try:
                msg = await self._moonraker_connector.query(method, params)
            except MoonrakerError as e:
                logger.debug("Moonraker error: %s", e)
                return

            jobs = msg.get("result", {}).get("jobs", [])
            metadata = jobs[0] if jobs else None
            if metadata is not None:
                logger.debug("Metadata: %s", metadata)
                file_dir = session.data_out_dir
                file_dir.mkdir(parents=True, exist_ok=True)
                file_path = file_dir / "metadata.json"
                async with await anyio.open_file(
                    file_path, "w", encoding="utf-8"
                ) as fp:
                    await fp.write(json.dumps(metadata, ensure_ascii=False, indent=4))
                session.metadata_saved = True
                logger.debug("Saved metadata to %s", file_path)
        except Exception:
            logger.exception("Failed to save metadata")

    async def _frame_transfer_loop(self, detector):
        if self._frame_queue is None:
            logger.info("No queue supplied, will not perform defect detection")
            return
        while True:
            frame = await self._frame_queue.get()
            await detector.push_frame(frame)

    async def _read_detections_loop(self):

        # async def _write_detection_to_file(detection: FrameDetection):
        #     file_dir = self._print_session.data_out_dir / "detections"
        #     file_dir.mkdir(parents=True, exist_ok=True)
        #     file_path = (
        #         file_dir
        #         / f"detection_by_{detection.cam_name}_uuid_{detection.detection_id}_time_{detection.detections_timestamp.strftime('%Y%m%d-%H%M%S')}.png"
        #     )
        #     await asyncio.to_thread(
        #         opencv.imwrite, file_path, detection.detection_image
        #     )

        while True:
            for defect_detector in self._defect_detectors:
                logger.info("Waiting for detections")
                detection = await defect_detector.next_result()
                logger.info("New detection!")
                # await _write_detection_to_file(detection)
