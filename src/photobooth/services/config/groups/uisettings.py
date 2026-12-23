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
        title="Show Gallery on Home Screen",
        default=True,
        description="Show a button to the gallery on the home screen.",
    )
    show_admin_on_frontpage: bool = Field(
        title="Show Admin on Home Screen",
        default=True,
        description="Show button to admin center, usually only during setup.",
    )
    admin_button_invisible: bool = Field(
        default=False,
        description="If the button is shown, it can still be made invisible. If enabled, the button is fully transparent; click it 5 times in quick succession (less than 500 ms apart) to open the admin login.",
    )

    show_frontpage_timeout: int = Field(
        title="Return to Home Screen (min)",
        default=5,
        ge=1,
        description="Idle timeout in minutes after which the app returns to the home screen.",
    )
    enable_automatic_slideshow: bool = Field(
        default=True,
        description="Enable a random slideshow after some time without any user interaction.",
    )
    show_automatic_slideshow_timeout: int = Field(
        title="Slideshow Delay (s)",
        default=300,
        ge=30,
        description="Timeout in seconds after which the slideshow starts.",
    )

    enable_livestream_when_idle: bool = Field(
        title="Enable Live Preview When Idle",
        default=True,
        description="When idle, the camera's live preview is displayed permanently.",
    )
    enable_livestream_when_active: bool = Field(
        title="Enable Live Preview When Active",
        default=True,
        description="When countdown or capture is active, the camera's live preview is displayed.",
    )
    livestream_mirror_effect: bool = Field(
        title="Live Preview Mirror Effect",
        default=True,
        description="Flip the live preview horizontally to create a mirror effect that feels more natural to users.",
    )
    livestream_blurredbackground: bool = Field(
        title="Blurred Background",
        default=True,
        description="Show a blurred full-screen copy behind the live preview. This can look nice if the preview resolution does not match the screen's aspect ratio. Check the CPU usage on low-powered devices.",
    )
    livestream_blurredbackground_high_framerate: bool = Field(
        title="Blurred Background (High Frame Rate)",
        default=False,
        description="To save CPU, the blurred background refreshes only every 300ms/3.3fps. If the app runs on a powerful computer, you can enable the higher frame rate, refreshing every 50ms/20fps.",
        json_schema_extra={"computeIntense": True},
    )

    livestream_frameoverlay: FrameOverlay = Field(
        title="Live Preview Frame Overlay",
        description="Overlay a frame image on top of the live preview.",
        default=FrameOverlay(
            enable=True,
            image=Path("userdata/demoassets/frames/frame_image_photobooth-app.png"),
            mirror_effect=True,
        ),
    )

    FRONTPAGE_TEXT: str = Field(
        title="Home Screen Text",
        default='<div class="fixed-center text-h2 text-weight-bold text-center text-white" style="text-shadow: 4px 4px 4px #666;">Hey!<br>Let\'s take some pictures! <br>📷</div>',
        description="Text/HTML displayed on the home screen.",
    )

    TAKEPIC_MSG_TIME: float = Field(
        title="Message Lead Time (s)",
        default=0.5,
        description="How many seconds before the end of the countdown the message appears.",
    )
    TAKEPIC_MSG_TEXT: str = Field(
        title="Countdown Message",
        default="😃",
        description="Message to display at the end of the capture countdown.",
    )

    AUTOCLOSE_NEW_ITEM_ARRIVED: int = Field(
        title="Auto-Close New Item Popup (s)",
        default=30,
        description="Seconds after which the popup for a new item closes automatically.",
    )

    GALLERY_EMPTY_MSG: str = Field(
        title="Empty Gallery Message",
        default='<div class="fixed-center text-h2 text-weight-bold text-center text-white" style="text-shadow: 4px 4px 4px #666;">Empty, Zero, Nada! 🤷‍♂️<br>Let\'s take some pictures! <br>📷💕</div>',
        description="Message displayed if gallery is empty.",
    )
    gallery_show_qrcode: bool = Field(
        title="Show QR Code in Gallery",
        default=True,
        description="Show a QR code in the gallery. The link comes from the Synchronizer plugin: either a generated share link or your own custom QR URL.",
    )
    qrcode_text_above: str = Field(
        title="Text Above QR Code",
        default="👋 Download your photo!",
        description="Display text above the QR code.",
    )
    qrcode_text_below: str = Field(
        title="Text Below QR Code",
        default="Scan above code with your phone.",
        description="Display text below the QR code.",
    )
    qrcode_link_codes: bool = Field(
        title="Clickable QR Code",
        default=False,
        description="Makes the QR code clickable. Useful for testing; disable it on a live system so users can't leave the app.",
    )

    gallery_show_filter: bool = Field(
        title="Show Filters in Gallery",
        default=True,
        description="Show the filters provided by plugins. The Pilgram2 filters are included; see the documentation to write your own plugin.",
    )
    gallery_show_download: bool = Field(
        title="Show Download in Gallery",
        default=True,
        description="Show a download button in gallery.",
    )
    gallery_show_delete: bool = Field(
        title="Show Delete in Gallery",
        default=True,
        description="Show a delete button in gallery.",
    )
    gallery_show_shareprint: bool = Field(
        title="Show Share and Print in Gallery",
        default=True,
        description="Show the share/print buttons in gallery.",
    )
    itempresenter_show_trigger_last_action_again: bool = Field(
        title='Show "Repeat Last Action" Button',
        default=True,
        description="Show a button to directly trigger the last action again in the presenter after a capture has been taken.",
    )

    keyboard_navigation_enabled: bool = Field(
        default=False,
        description="Enable navigating the user interface (start page, gallery, slideshow, ...) with the arrow keys and confirming the selection with enter. Admin pages are not affected. Keys assigned to keyboard triggers take precedence.",
    )
