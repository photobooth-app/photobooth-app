import logging
from collections.abc import Generator

import pytest
from PIL import Image

from photobooth.utils.rembg.rembg import remove
from photobooth.utils.rembg.session_factory import new_session
from photobooth.utils.rembg.sessions import sessions_names
from photobooth.utils.rembg.sessions.base import BaseSession
from tests import ASSETS_PATH

logger = logging.getLogger(name=None)


@pytest.fixture(params=sessions_names)
def _session(request) -> Generator[BaseSession, None, None]:
    sess = new_session(request.param)
    yield sess


def make_session_and_remove(img, model: str):
    session = new_session(model)
    return remove(img=img, session=session)


@pytest.mark.benchmark(group="rembg_mask_only")
def test_models_remove_mask(benchmark, _session: BaseSession):
    input_image = Image.open(ASSETS_PATH / "input_lores.jpg")
    input_image.load()

    mask = benchmark(remove, img=input_image, session=_session, only_mask=True)
    assert mask.size == input_image.size and mask.mode == "L"


@pytest.mark.benchmark(group="rembg_cutout")
def test_models_remove_cutout(benchmark, _session: BaseSession):
    input_image = Image.open(ASSETS_PATH / "input_lores.jpg")
    input_image.load()

    result = benchmark(remove, img=input_image, session=_session)
    assert result.size == input_image.size and result.mode == "RGBA"


@pytest.mark.benchmark(group="rembg_cutout_with_session_creation")
def test_models_remove_cutout_new_sess(benchmark, _session: BaseSession):
    input_image = Image.open(ASSETS_PATH / "input_lores.jpg")
    input_image.load()

    # reusing a session is cheaper, we confirm by recreating a new session every time.
    result = benchmark(make_session_and_remove, img=input_image, model=_session.name())
    assert result.size == input_image.size and result.mode == "RGBA"
