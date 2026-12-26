import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ...container import container
from ...services.recorder.audio_delay_calibration import RECORD_SECONDS, AudioDelayMeasurement, record_and_measure
from ...utils.exceptions import ProcessMachineOccupiedError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/audio-delay-calibration", tags=["admin"])

# the page of the documentation with the test video, the booth does not serve it
DOCS_URL = "https://photobooth-app.org/setup/configuration/audio_delay_calibration"


class AudioDelayInfo(BaseModel):
    docs_url: str
    seconds: int  # length of the recording


@router.get("")
def api_get_audio_delay_info() -> AudioDelayInfo:
    return AudioDelayInfo(docs_url=DOCS_URL, seconds=RECORD_SECONDS)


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
