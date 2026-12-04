import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
import onnxruntime
from PIL import Image

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.image_utils import encode_bgr_array_to_jpeg_bytes

TZ = ZoneInfo("Europe/Oslo")


class MissingType(Enum):
    MISSING = "MISSING"


class KlippyState(Enum):
    DISCONNECTED = "disconnected"  # Moonraker
    STARTUP = "startup"  # Klippy
    READY = "ready"  # Klippy
    ERROR = "error"  # Klippy
    SHUTDOWN = "shutdown"  # Klippy


class JobState(Enum):
    STANDBY = "standby"
    PRINTING = "printing"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    ERROR = "error"


class State(Enum):
    UNKNOWN = "unknown"
    IDLE = "idle"
    PRINTING = "printing"
    PAUSED = "paused"
    POST_PRINTING = "post_printing"


JOB_ENDED = {JobState.STANDBY, JobState.COMPLETE, JobState.CANCELLED, JobState.ERROR}
KLIPPY_DOWN = {KlippyState.DISCONNECTED, KlippyState.SHUTDOWN, KlippyState.ERROR}
ACTIVE = {State.PRINTING, State.PAUSED, State.POST_PRINTING}


@dataclass
class Message:
    pass


@dataclass
class SubscriptionMessage:
    pass


@dataclass
class StateUpdate(Message):
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class StateMachineMemory:
    klippy_state: KlippyState | None | MissingType = MissingType.MISSING
    job_state: JobState | None | MissingType = MissingType.MISSING
    filename: str | None | MissingType = MissingType.MISSING
    total_duration: float | None | MissingType = MissingType.MISSING
    print_duration: float | None | MissingType = MissingType.MISSING
    total_layer: int | None | MissingType = MissingType.MISSING
    current_layer: int | None | MissingType = MissingType.MISSING
    moonraker_connected: bool | MissingType = MissingType.MISSING

    def get_fields(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @property
    def job_ended(self):
        return self.job_state in JOB_ENDED

    @property
    def job_printing(self):
        return self.job_state == JobState.PRINTING

    @property
    def job_paused(self):
        return self.job_state == JobState.PAUSED

    @property
    def klippy_down(self):
        return self.klippy_state in KLIPPY_DOWN


@dataclass
class Tick(StateUpdate):
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))


@dataclass
class JobStateUpdate(StateUpdate):
    job_state: JobState
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))

    def __str__(self):
        return f"Printjob state: {self.job_state}"


@dataclass
class KlippyStateUpdate(StateUpdate):
    klippy_state: KlippyState | MissingType
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))

    def __str__(self):
        return f"Klippy state: {self.klippy_state}"


@dataclass(kw_only=True)
class StateMachineUpdate(StateUpdate):
    klippy_state: KlippyState | None | MissingType = MissingType.MISSING
    job_state: JobState | None | MissingType = MissingType.MISSING
    registered_time: datetime | None | MissingType = MissingType.MISSING
    moonraker_time: float | None | MissingType = MissingType.MISSING
    objects: dict[str, dict[str, Any]] | None | MissingType = MissingType.MISSING
    filename: str | None | MissingType = MissingType.MISSING
    total_duration: float | None | MissingType = MissingType.MISSING
    print_duration: float | None | MissingType = MissingType.MISSING
    total_layer: int | None | MissingType = MissingType.MISSING
    current_layer: int | None | MissingType = MissingType.MISSING
    moonraker_connected: bool | MissingType = MissingType.MISSING

    def __post_init__(self):
        if self.objects not in (MissingType.MISSING, None):
            print_stats = self.objects.get("print_stats", {})
            info = print_stats.get("info", {})
            self.filename = print_stats.get("filename", MissingType.MISSING)
            self.total_duration = print_stats.get("total_duration", MissingType.MISSING)
            self.print_duration = print_stats.get("print_duration", MissingType.MISSING)
            self.total_layer = info.get("total_layer", MissingType.MISSING)
            self.current_layer = info.get("current_layer", MissingType.MISSING)
            if self.job_state is MissingType.MISSING:
                raw_state = print_stats.get("state", MissingType.MISSING)
                if raw_state is not MissingType.MISSING:
                    try:
                        self.job_state = JobState(raw_state)
                    except ValueError:
                        logger.warning("Unknown print_stats state: %r", raw_state)

    def changes(self) -> dict[str, Any]:
        ret = {}
        for f in fields(StateMachineMemory):
            value = getattr(self, f.name)
            if value is not MissingType.MISSING:
                ret[f.name] = value

        return ret


@dataclass
class PrinterObjectsUpdate(Message):
    moonraker_time: float
    objects_changed: dict | None | MissingType = MissingType.MISSING
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))

    @property
    def objects(self):
        if self.objects_changed in [None, MissingType.MISSING]:
            return {}
        return self.objects_changed

    def __str__(self):
        return f"Printer objects status: {self.objects}. Moonraker time: {self.moonraker_time}"


@dataclass
class QueryResponse(PrinterObjectsUpdate):
    pass


@dataclass
class SubscriptionUpdate(PrinterObjectsUpdate):
    pass


@dataclass
class SubscriptionResponse(PrinterObjectsUpdate):
    objects_status: dict | None | MissingType = MissingType.MISSING

    @property
    def objects(self):
        if self.objects_status in [None, MissingType.MISSING]:
            return {}
        return self.objects_status


@dataclass
class ServerInfo(Message):
    klippy_connected: bool
    klippy_state: KlippyState | MissingType
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))

    def __str__(self):
        return f"Klippy connected: {self.klippy_connected}. Klippy state: {self.klippy_state}"

    @property
    def ready(self):
        return self.klippy_connected and (self.klippy_state == KlippyState.READY)


@dataclass
class MoonrakerConnected(Message):
    connection_up: bool
    registered_time: datetime = field(default_factory=lambda: datetime.now(TZ))

    def __str__(self):
        return f"Moonraker connected: {self.connection_up}"


@dataclass(frozen=True)
class Action:
    pass


@dataclass(frozen=True)
class StartSession(Action):
    session_id: UUID
    started_at: datetime


@dataclass(frozen=True)
class StartCapture(Action):
    session_id: UUID
    started_at: datetime


@dataclass(frozen=True)
class EndSession(Action):
    session_id: UUID


@dataclass(frozen=True)
class StopCapture(Action):
    pass


@dataclass
class PrintSession:
    started_at: datetime
    print_session_id: UUID
    data_out_dir: Path
    metadata_saved: bool = False


@dataclass
class Frame:
    frame_id: UUID
    frame_timestamp: datetime
    frame: np.ndarray  # BGR uint8
    cam_name: str
    path: Path

    def to_opencv(self):
        return np.array(self.frame)[:, :, ::-1].copy()

    def to_jpeg(self, q=85) -> bytes:
        return encode_bgr_array_to_jpeg_bytes(self.frame, q)

    def to_pil(self):
        return Image.fromarray(self.frame[..., ::-1])


@dataclass
class Detection:
    pass


@dataclass
class FrameDetection(Detection):
    frame_id: UUID
    detection_id: UUID
    frame_timestamp: datetime
    detections_timestamp: datetime
    detection_frame: np.ndarray
    cam_name: str
    path: Path


@dataclass
class EmptyFrameDetection(Detection):
    pass


class DefectDetector(ABC):
    @abstractmethod
    async def run(self):
        pass

    @abstractmethod
    async def next_result(self) -> Detection:
        pass


class ImageDefectDetector(DefectDetector):
    def __init__(self, session: onnxruntime.InferenceSession):
        super().__init__()
        self._inputs: asyncio.Queue[Frame] = asyncio.Queue(maxsize=10_000)
        self._results: asyncio.Queue[FrameDetection] = asyncio.Queue(maxsize=10_000)
        self._session = session
        self._most_recent_result: FrameDetection | Frame | None = None

    async def run(self):
        while True:
            frame = await self._inputs.get()
            frame_with_detections = self._defect_detection(frame)
            if isinstance(frame_with_detections, FrameDetection):
                self._most_recent_result = frame_with_detections.detection_frame
                await self._results.put(frame_with_detections)
            else:
                self._most_recent_result = frame

    async def push_frame(self, frame: Frame):
        await self._inputs.put(frame)

    async def next_result(self):
        detection = await self._results.get()
        return detection

    def get_latest_result(self):
        return self._most_recent_result

    @abstractmethod
    def _defect_detection(self, frame: Frame) -> Detection:
        pass


class Model:
    pass


class ObicoModel(Model):
    pass
