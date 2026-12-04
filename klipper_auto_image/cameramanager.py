import asyncio
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.image_utils import ImageDecodeError, decode_bytes_to_bgr_array
from klipper_auto_image.utils import TZ, Frame, PrintSession

DEFAULT_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class Camera:
    name: str
    uri: str


# LLM Generated:
class CameraManager:
    """
    Captures a snapshot from every camera at a fixed interval while capturing is on.

    The controller drives it with start_session()/end_session() and
    start_capture()/stop_capture(). If a frame queue is given, every saved image is
    also decoded and put in the queue (e.g. for defect detection). When the queue
    is full, the oldest frame is dropped to avoid stalling caused by a full queue
    """

    def __init__(
        self,
        cams: list[dict],
        fps: float,
        frame_queue: asyncio.Queue[Frame] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,  # for tests
    ):
        self._cams = [Camera(name=cam["name"], uri=cam["uri"]) for cam in cams]
        self._interval = 1 / fps
        self._timeout = min(DEFAULT_TIMEOUT_SECONDS, self._interval)
        self._frame_queue = frame_queue
        self._transport = transport

        self._session: PrintSession | None = None
        self._frame_index = 0
        self._capturing = False
        self._capture_changed = asyncio.Event()
        self._failing: dict[str, bool] = {cam.name: False for cam in self._cams}

        logger.info("Will capture images from the following cameras:")
        for cam in self._cams:
            logger.info("%s (%s)", cam.name, cam.uri)

    def start_session(self, session: PrintSession):
        self._session = session
        self._frame_index = 0
        for cam in self._cams:
            cam_dir = session.data_out_dir / cam.name
            try:
                cam_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                logger.warning("Could not create directory %s: %s", cam_dir, e)

    def end_session(self):
        self.stop_capture()
        self._session = None

    def start_capture(self):
        self._capturing = True
        self._capture_changed.set()

    def stop_capture(self):
        self._capturing = False
        self._capture_changed.set()

    async def run(self):
        async with httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport
        ) as client:
            while True:
                if not self._capturing:
                    await self._wait_for_capture_change()
                    continue
                await self._capture_until_changed(client)

    async def _capture_until_changed(self, client: httpx.AsyncClient):
        # First frame immediately, then every interval. Returns as soon as capture
        # is started or stopped again, so a new session restarts the schedule.
        next_shot = time.monotonic()
        while True:
            await self._capture_round(client)
            next_shot += self._interval
            now = time.monotonic()
            if next_shot < now:
                # Fell behind: skip the missed shots instead of firing them back to back
                logger.debug("Capture fell behind schedule, skipping missed frames")
                next_shot = now + self._interval
            if await self._wait_for_capture_change(timeout=next_shot - now):
                return

    async def _wait_for_capture_change(self, timeout: float | None = None) -> bool:
        """Waits until capture is started/stopped or the timeout passes. Returns
        True if capture changed."""
        self._capture_changed.clear()
        try:
            await asyncio.wait_for(self._capture_changed.wait(), timeout)
        except TimeoutError:
            return False
        return True

    async def _capture_round(self, client: httpx.AsyncClient):
        # Keep a local reference: the session may end while the round is running,
        # and its images must still go to its own folder
        session = self._session
        if session is None:
            logger.warning("Capture is on but no session is active, skipping frame")
            return
        self._frame_index += 1
        frame_index = self._frame_index
        taken_at = datetime.now(TZ)
        await asyncio.gather(
            *(
                self._capture_camera(client, cam, session, frame_index, taken_at)
                for cam in self._cams
            )
        )

    async def _capture_camera(
        self,
        client: httpx.AsyncClient,
        cam: Camera,
        session: PrintSession,
        frame_index: int,
        taken_at: datetime,
    ):
        try:
            response = await client.get(cam.uri)
            response.raise_for_status()
        except httpx.HTTPError as e:
            self._mark_failing(cam, e)
            return
        except Exception:
            logger.exception("Unexpected error fetching from camera %s", cam.name)
            return
        self._mark_working(cam)

        data = response.content
        stamp = (
            taken_at.strftime("%Y%m%dT%H%M%S") + f".{taken_at.microsecond // 1000:03d}"
        )
        path = (
            session.data_out_dir
            / cam.name
            / f"frame_{frame_index:06d}_{cam.name}_{stamp}.jpg"
        )
        try:
            await asyncio.to_thread(path.write_bytes, data)
        except OSError as e:
            logger.warning("Could not write image %s: %s", path, e)
            return
        logger.debug("Captured %s", path)

        if self._frame_queue is not None:
            await self._queue_frame(
                self._frame_queue, cam, session, taken_at, path, data
            )

    async def _queue_frame(self, queue, cam, session, taken_at, path, data):
        try:
            image = await asyncio.to_thread(decode_bytes_to_bgr_array, data)
        except ImageDecodeError as e:
            logger.warning("Could not decode image from camera %s: %s", cam.name, e)
            return
        frame = Frame(
            frame_id=session.print_session_id,
            frame_timestamp=taken_at,
            frame=image,
            cam_name=cam.name,
            path=path,
        )
        if queue.full():
            queue.get_nowait()  # drop the oldest frame
        queue.put_nowait(frame)

    def _mark_failing(self, cam: Camera, error: Exception):
        reason = f"{type(error).__name__}: {error}"
        if not self._failing[cam.name]:
            logger.warning("Camera %s (%s) failed: %s", cam.name, cam.uri, reason)
            self._failing[cam.name] = True
        else:
            logger.debug("Camera %s still failing: %s", cam.name, reason)

    def _mark_working(self, cam: Camera):
        if self._failing[cam.name]:
            logger.info("Camera %s is working again", cam.name)
            self._failing[cam.name] = False
