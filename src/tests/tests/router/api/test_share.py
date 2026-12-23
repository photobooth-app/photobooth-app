import subprocess
from collections.abc import Generator
from unittest import mock
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from photobooth.appconfig import appconfig
from photobooth.container import container
from photobooth.services.collection import MediacollectionService

from ...util import backdate_last_share


@pytest.fixture(scope="module")
def modules_client(client) -> Generator[TestClient, None, None]:
    appconfig.share.sharing_enabled = True

    container.reload()
    yield client


@pytest.fixture(autouse=True)
def fixture_reset():
    container.share_service.limit_counter_reset_all()


@patch("subprocess.run")
def test_print_latest(mock_run: mock.Mock, modules_client: TestClient):
    # enable printing

    container.processing_service.trigger_action(appconfig.actions.image[0].id)
    container.processing_service.wait_until_job_finished()

    response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")

    assert response.status_code == 200
    mock_run.assert_called()


@patch("subprocess.run")
def test_print_specific_id(mock_run: mock.Mock, modules_client: TestClient):
    # get an image to print
    container.processing_service.trigger_action(appconfig.actions.image[0].id)
    container.processing_service.wait_until_job_finished()
    mediaitem = container.mediacollection_service.get_item_latest()

    response = modules_client.post(f"/share/actions/{mediaitem.id}/{appconfig.share.actions[0].id}")

    assert response.status_code == 200
    mock_run.assert_called()


@patch("subprocess.run")
def test_print_exception(mock_run: mock.Mock, modules_client: TestClient):
    # ensure 500 is sent if exception during enabled printing service (process command fails for example)
    mock_run.side_effect = subprocess.CalledProcessError(1, ["echo"], stderr=b"private command output")

    container.processing_service.trigger_action(appconfig.actions.image[0].id)
    container.processing_service.wait_until_job_finished()

    response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")

    assert response.status_code == 500
    assert response.json()["detail"] == "Share command failed."
    assert "private command output" not in response.text
    mock_run.assert_called()


@patch("subprocess.run")
def test_print_check_blocking(mock_run: mock.Mock, modules_client: TestClient):
    # get config
    share_blocked_time = 3600  # far longer than any stall of a slow runner, so only backdating moves the clock
    appconfig.share.actions[0].processing.share_blocked_time = share_blocked_time
    container.processing_service.trigger_action(appconfig.actions.image[0].id)
    container.processing_service.wait_until_job_finished()

    # initial request so the next one after half of the block time is blocked.
    modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")

    mock_run.assert_called()
    calls_before_blocked = mock_run.call_count

    backdate_last_share(appconfig.share.actions[0].id, share_blocked_time / 2)

    response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")  # should be blocked and error

    assert response.status_code == 200  # gives 200 nowadays, triggers separate event.
    assert mock_run.call_count == calls_before_blocked

    # the block time elapsed, printing is fine again
    backdate_last_share(appconfig.share.actions[0].id, share_blocked_time / 2)

    response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")  # should give no error again

    assert response.status_code == 200
    assert mock_run.call_count > calls_before_blocked


def test_latest_filenotfound_exception(modules_client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = FileNotFoundError()

    with patch.object(MediacollectionService, "get_item_latest", error_mock):
        response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}")
        assert response.status_code == 404
        assert "detail" in response.json()


def test_id_filenotfound_exception(modules_client: TestClient):
    response = modules_client.post(f"/share/actions/{uuid4()}/{appconfig.share.actions[0].id}")
    assert response.status_code == 404
    assert "detail" in response.json()


def test_share_routes_reject_unconfigured_parameters(modules_client: TestClient):
    container.processing_service.trigger_action(appconfig.actions.image[0].id)
    container.processing_service.wait_until_job_finished()
    mediaitem = container.mediacollection_service.get_item_latest()

    latest_response = modules_client.post(f"/share/actions/latest/{appconfig.share.actions[0].id}", json={"unexpected": "value"})
    specific_response = modules_client.post(f"/share/actions/{mediaitem.id}/{appconfig.share.actions[0].id}", json={"unexpected": "value"})

    assert latest_response.status_code == 422
    assert specific_response.status_code == 422
