import json

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.utils import (
    PrintSession,
    SubscriptionResponse,
    SubscriptionUpdate,
)


class DataCaptureManager:
    def __init__(self, printer_objects):
        self._printer_objects = printer_objects
        self._file = None
        self._last_known_reading = {}

    def _close_file(self):
        if self._file is not None:
            self._file.close()
            self._file = None

    def start_session(self, session: PrintSession):
        logger.debug("New data capture session started")
        self._close_file()
        file_path = session.data_out_dir / "sensor_data.jsonl"
        try:
            self._file = open(file_path, "w", buffering=1, encoding="utf-8")  # noqa: SIM115
        except OSError as e:
            logger.warning("Error when opening file: %s", e)

    def end_session(self):
        self._close_file()

    def push_data(self, msg: SubscriptionUpdate | SubscriptionResponse):
        if self._file is None:
            return
        for object_name, fields in msg.objects.items():
            if object_name not in self._printer_objects:
                continue
            # Get the previously recorded values (a dict) for the printer object at hand.
            # If the printer object has no previous recording, an empty dict is returned.
            # Example:
            # current = {"temperature": 214.8, "target": 215.0, "power": 0.40}
            # current.update({"temperature": 214.9})
            # current will then be {"temperature": 214.9, "target": 215.0, "power": 0.40}
            current = self._last_known_reading.setdefault(object_name, {})
            current.update(fields)
            recording = {
                "object": object_name,
                "eventtime": msg.moonraker_time,
                "time": msg.registered_time.isoformat(),
                "values": current,
            }
            try:
                self._file.write(json.dumps(recording) + "\n")
            except OSError as e:
                logger.warning("Write error: %s", e)
