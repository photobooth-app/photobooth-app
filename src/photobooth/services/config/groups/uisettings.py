from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_extra_types.color import Color

from ..enabled_if import enabled_if
from ..models.frameoverlay import FrameOverlay
from ..serializer import HexColor


class GroupUiSettings(BaseModel):
    """Personalize the booth's UI."""

    model_config = ConfigDict(
        title="Personalize the User Interface",
        json_schema_extra=enabled_if(
            show_admin_on_frontpage=("admin_button_invisible",),
            enable_automatic_slideshow=("show_automatic_slideshow_timeout",),
            livestream_blurredbackground=("livestream_blurredbackground_high_framerate",),
            gallery_show_qrcode=("qrcode_text_above", "qrcode_text_below", "qrcode_link_codes"),
        ),
    )

    PRIMARY_COLOR: HexColor = Field(
        default=Color("#196cb0"),
        description="Primary color (e.g. buttons, title bar).",
    )

    SECONDARY_COLOR: HexColor = Field(
        default=Color("#4283b8"),
        description="Secondary color (countdown, accents).",
    )

    theme: Literal["system", "light", "dark"] = Field(
        default="system",
        description="Specify the theme for the app. Set to system for automatic switching based on system/browser settings or force the light/dark theme.",
    )

    show_gallery_on_frontpage: bool = Field(
        default=True,
        description="Show button to gallery on frontpage.",
    )
    show_admin_on_frontpage: bool = Field(
        default=True,
        description="Show button to admin center, usually only during setup.",
    )
    admin_button_invisible: bool = Field(
        default=False,
        description="If button is shown, it can still be rendered invisible. If enabled, the button is 100% transparent and 5 clicks each within 500ms are required to access the admin login.",
    )

    show_frontpage_timeout: int = Field(
        default=5,
        ge=1,
        description="Idle timeout in minutes after which the app switches to the frontpage again.",
    )
    enable_automatic_slideshow: bool = Field(
        default=True,
        description="Enable a random slideshow after some time without any user interaction.",
    )
    show_automatic_slideshow_timeout: int = Field(
        default=300,
        ge=30,
        description="Timeout in seconds after which the slideshow starts.",
    )

    enable_livestream_when_idle: bool = Field(
        default=True,
        description="When idle, the cameras livestream is displayed permanently.",
    )
    enable_livestream_when_active: bool = Field(
        default=True,
        description="When countdown or capture is active, the cameras livestream is displayed.",
    )
    livestream_mirror_effect: bool = Field(
        default=True,
        description="Flip livestream horizontally to create a mirror effect feeling more natural to users.",
    )
    livestream_blurredbackground: bool = Field(
        default=True,
        description="Display the livestream blurred in the background of the actual livestream covering the full screen. This might look nice if the livestream resolution does not match the screen's aspect ratio. Check cpu usage on low power devices.",
    )
    livestream_blurredbackground_high_framerate: bool = Field(
        default=False,
        description="To save CPU, the blurred background refreshes only every 300ms/3.3fps. If the app runs on a beefy computer, you can enable the higher framerate refreshing every 50ms/20fps.",
        json_schema_extra={"computeIntense": True},
    )

    livestream_frameoverlay: FrameOverlay = Field(
        title="Livestream Frame Overlay",
        description="Overlay a frame image on top of the live preview stream.",
        default=FrameOverlay(
            enable=True,
            image=Path("userdata/demoassets/frames/frame_image_photobooth-app.png"),
            mirror_effect=True,
        ),
    )

    FRONTPAGE_TEXT: str = Field(
        default='<div class="fixed-center text-h2 text-weight-bold text-center text-white" style="text-shadow: 4px 4px 4px #666;">Hey!<br>Let\'s take some pictures! <br>📷</div>',
        description="Text/HTML displayed on frontpage.",
    )

    TAKEPIC_MSG_TIME: float = Field(
        default=0.5,
        description="Seconds before the end of the countdown from which on the message is shown.",
    )
    TAKEPIC_MSG_TEXT: str = Field(
        default="😃",
        description="Message to display at the end of the capture countdown.",
    )

    AUTOCLOSE_NEW_ITEM_ARRIVED: int = Field(
        default=30,
        description="Timeout in seconds a new item popup closes automatically.",
    )

    GALLERY_EMPTY_MSG: str = Field(
        default='<div class="fixed-center text-h2 text-weight-bold text-center text-white" style="text-shadow: 4px 4px 4px #666;">Empty, Zero, Nada! 🤷‍♂️<br>Let\'s take some pictures! <br>📷💕</div>',
        description="Message displayed if gallery is empty.",
    )
    gallery_show_qrcode: bool = Field(
        default=True,
        description="Show QR code in gallery. If shareservice is enabled the URL is automatically generated, if not go to share config and provide URL.",
    )
    qrcode_text_above: str = Field(
        default="👋 Download your photo!",
        description="Display text above the QR code.",
    )
    qrcode_text_below: str = Field(
        default="Scan above code with your phone.",
        description="Display text below the QR code.",
    )
    qrcode_link_codes: bool = Field(
        default=False,
        description="Clickable link is added to the QR code itself. This can be helpful for testing but should be disabled on a production system to avoid users escape out of the app.",
    )

    gallery_show_filter: bool = Field(
        default=True,
        description="Show filter provided by plugins. Pilgram2 filter are included in the app. See documentation to extend and build your own plugin.",
    )
    gallery_show_download: bool = Field(
        default=True,
        description="Show a download button in gallery.",
    )
    gallery_show_delete: bool = Field(
        default=True,
        description="Show a delete button in gallery.",
    )
    gallery_show_shareprint: bool = Field(
        default=True,
        description="Show the share/print buttons in gallery.",
    )
    itempresenter_show_trigger_last_action_again: bool = Field(
        default=True,
        description="Show a button to directly trigger the last action again in the presenter after a capture has been taken.",
    )

    keyboard_navigation_enabled: bool = Field(
        default=False,
        description="Enable navigating the user interface (start page, gallery, slideshow, ...) with the arrow keys and confirming the selection with enter. Admin pages are not affected. Keys assigned to keyboard triggers take precedence.",
    )
