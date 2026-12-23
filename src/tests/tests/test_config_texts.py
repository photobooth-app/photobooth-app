import json

from photobooth.services.config.config_texts import OUTPUT, collect_texts


def test_texts_for_translation_are_up_to_date():
    assert json.loads(OUTPUT.read_text(encoding="utf-8")) == collect_texts(), (
        "configuration texts changed, run: uv run python -m photobooth.services.config.config_texts"
    )


def test_texts_cover_what_the_form_shows():
    texts = collect_texts()

    assert "cameras" in texts  # drawer label
    assert "Retry Capture" in texts  # field title
    assert "Choose an enabled camera backend." in texts  # save message
    assert "System controls require longpress." in texts  # message passed through gpio_errors
