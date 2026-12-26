import logging
from platform import node

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ...container import container
from ...services.recorder.audio_delay_calibration import RECORD_SECONDS, AudioDelayMeasurement, record_and_measure
from ...utils.exceptions import ProcessMachineOccupiedError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/audio-delay-calibration", tags=["admin"])

# the same page and video as the booth serves, for phones which cannot reach the booth
DOCS_URL = "https://photobooth-app.org/audio-delay-calibration/"


class AudioDelayInfo(BaseModel):
    booth_url: str  # test video served by this booth
    docs_url: str
    seconds: int  # length of the recording


@router.get("")
def api_get_audio_delay_info(request: Request) -> AudioDelayInfo:
    hostname = node()
    port = f":{request.url.port}" if request.url.port else ""

    return AudioDelayInfo(
        booth_url=f"{request.url.scheme}://{hostname}{port}/audio-delay-calibration/",
        docs_url=DOCS_URL,
        seconds=RECORD_SECONDS,
    )


@router.post("")
def api_measure_audio_delay() -> AudioDelayMeasurement:
    """Record a short video of the phone playing the test video and suggest the audio delay. Nothing is saved."""
    try:
        with container.processing_service.reserved():  # no guest can start a capture meanwhile
            return record_and_measure(container.acquisition_service)
    except ProcessMachineOccupiedError as exc:
        raise HTTPException(409, "The photobooth is busy.") from exc
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, "Recording failed, see the log.") from exc
