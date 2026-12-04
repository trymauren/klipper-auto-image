#!/usr/bin/env python
import asyncio

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.cameramanager import CameraManager
from klipper_auto_image.controller import Controller
from klipper_auto_image.datacapturemanager import DataCaptureManager
from klipper_auto_image.moonrakerconnector import MoonrakerConnector
from klipper_auto_image.parsing_utils import get_config
from klipper_auto_image.statemachine import PrinterStateMachine


async def _run(cfg) -> None:
    printer_state_machine = PrinterStateMachine(cfg.post_printing_time)
    data_capture_manager = DataCaptureManager(cfg.printer_objects)
    moonraker_connector = MoonrakerConnector(cfg.ws_uri)
    frame_queue = asyncio.Queue(maxsize=10)
    camera_manager = CameraManager(cfg.cam, cfg.fps, frame_queue=frame_queue)
    controller = Controller(
        moonraker_connector=moonraker_connector,
        state_machine=printer_state_machine,
        data_capture_manager=data_capture_manager,
        camera_manager=camera_manager,
        defect_detectors=[],
        printer_objects=cfg.printer_objects,
        output_dir=cfg.output_dir,
        frame_queue=frame_queue,
    )
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(moonraker_connector.run())
            tg.create_task(controller.run())
            tg.create_task(camera_manager.run())
            # tg.create_task(defect_detector.run())
    except Exception:
        logger.info("Task group failed, shutting down")
        raise


def run() -> None:
    cfg = get_config()
    logger.setup_logging(log_level=cfg.loglevel)
    asyncio.run(_run(cfg))


if __name__ == "__main__":
    run()
