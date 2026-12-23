import secrets
import sys
from platform import node
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from ...services.config.baseconfig import BaseConfig, new_item_default
from ...services.config.enabled_if import enabled_if
from ...services.config.ui_labels import ui_labels

hostname = node() if node() != "" else "localhost"


class Common(BaseModel):
    model_config = ConfigDict(
        json_schema_extra=enabled_if("enabled", enabled_share_links=("enabled_custom_qr_url",), enabled_custom_qr_url=("custom_qr_url",))
    )

    enabled: bool = Field(
        default=False,
        description="Enable media file synchronization (global switch).",
    )

    full_sync_interval: int = Field(
        default=5,
        description="Interval for full sync in minutes.",
    )

    usb_drive_change_monitor: bool = Field(
        title="USB Drive Detection",
        default=True,
        description="Check whether a USB drive was attached to the computer and immediately trigger a full sync. The drive must also be configured in the Remotes section.",
    )

    enabled_share_links: bool = Field(
        title="Enable Share Links",
        default=True,
        description="Global switch to enable the share link generation for QR codes in this plugin.",
    )

    enabled_custom_qr_url: bool = Field(
        title="Use Custom QR URL",
        default=False,
        description="If you have your own solution/custom setup (local hotspot, ...), enable this option and the custom QR URL is displayed as QR code in the frontend.",
    )
    custom_qr_url: str = Field(
        title="Custom QR URL",
        default=f"http://{hostname}:8000/sharepage/#?url=http://{hostname}:8000/media/full/{{identifier}}?rev={{revision}}",
        description="URL shown as a QR code for downloading the image. You have to sync the files yourself or give users access, e.g. via a hotspot. {identifier} is replaced by the item's ID, {filename} by the file name in the photobooth data and {revision} by the item's revision (for cache busting).",
    )


class RcloneConfig(BaseModel):
    model_config = SettingsConfigDict(title="Rclone Instance Settings", json_schema_extra=enabled_if(rclone_enable_logging=("rclone_log_level",)))

    rclone_enable_logging: bool = Field(
        default=True,
        description="Enable logging to log/rclone.log.",
    )
    rclone_log_level: Literal["DEBUG", "INFO", "NOTICE", "ERROR"] = Field(
        default="NOTICE",
        description="Log verbosity.",
    )

    rclone_transfers: int = Field(
        default=4,
        ge=1,
        le=8,
        description="Maximum number of concurrent transfers. Ensure your server can handle this many simultaneous connections, including those for the checkers.",
    )

    rclone_checkers: int = Field(
        default=4,
        ge=1,
        le=8,
        description="Maximum number of concurrent checkers. Ensure your server can handle this many simultaneous connections, including those for the transfers.",
    )

    enable_webui: bool = Field(
        title="Enable Web UI",
        default=True,
        description="Enable the web interface of Rclone. For security, it is only accessible from the device running the app by default, usually via http://localhost:5573/login?url=http://localhost:5572",
    )

    # webui_allow_remote_access: bool = Field(
    #     default=False,
    #     description="If the webui is enabled, it will be bound to localhost by default, accessible only from the same device running the app. Enable remote access to connect from other network devices. WARNING: Enable only if the network is accessed only by trusted devices!",
    # )


class ShareConfig(BaseModel):
    model_config = ConfigDict(title="Share Link", json_schema_extra=enabled_if("enabled", use_sharepage=("sharepage_url",)))

    enabled: bool = Field(
        default=False,
        description="Enable to generate a link displayed as QR code. You can have multiple QR codes, but it is recommended to enable only one.",
    )

    manual_public_link: str | None = Field(  # str instead HttpUrl because otherwise {}-placeholder would be encoded by pydantic
        default=None,
        description="Public URL under which the files on the remote are reachable; {filename} is replaced by the file name. If empty, Rclone tries to create a public link (only some storage types support this, e.g. S3).",
    )

    use_sharepage: bool = Field(
        default=True,
        description="Using the sharepage improves the guests' experience when viewing media items after scanning the QR code. When enabled, the sharepage URL needs to point to a public webspace; HTTPS is preferred for full functionality.",
    )
    sharepage_url: str | None = Field(
        title="Sharepage URL",
        default=None,
        description="URL used to build the links for QR codes pointing to the sharepage (if enabled above).",
    )


class OndemandShareConfig(BaseModel):
    model_config = ConfigDict(title="On-Demand Share", json_schema_extra=enabled_if("enabled", keep=("description",)))

    enabled: bool = Field(
        default=False,
        description="Enable synchronization on this remote",
    )
    description: str = Field(
        default="default description",
        description="",
    )
    name: str = Field(
        default="",
        description="Name of the remote given during configuration, including the ':' at the end. You need to set up the remote separately using the Rclone web UI at http://localhost:5573/. To sync to local folders set '/' (Linux) or 'C:\\' (Windows) and use the subfolder as target.",
        json_schema_extra={"list_api": "/api/admin/enumerate/rclone_remotes"},
    )
    subdir: str = Field(
        title="Subfolder",
        default="tmp/subdir",
        description="Folder on the remote to sync to. The sharepage (subdir/index.html) and media files (subdir/media/) are placed in it. WARNING: This directory is owned by the app - it will delete unknown files!",
    )
    apikey: str = Field(
        title="API Key",
        json_schema_extra={"writeOnly": True},
        default_factory=lambda: secrets.token_hex(16),
        description="Random key that is used to protect the api.php endpoint against unauthorized use.",
    )
    baseurl: str = Field(
        title="Base URL",
        default="http://localhost/",
        description="URL used to build the links for QR codes pointing to the sharepage (if enabled above).",
    )


class RemoteConfig(BaseModel):
    model_config = ConfigDict(title="Remote", json_schema_extra=enabled_if("enabled", keep=("description",)))

    enabled: bool = Field(
        default=False,
        description="Enable synchronization on this remote",
    )
    description: str = Field(
        default="default description",
        description="",
    )
    name: str = Field(
        default="",
        description="Name of the remote given during configuration, including the ':' at the end. You need to set up the remote separately using the Rclone web UI at http://localhost:5573/. To sync to local folders set '/' (Linux) or 'C:\\' (Windows) and use the subfolder as target.",
        json_schema_extra={"list_api": "/api/admin/enumerate/rclone_remotes"},
    )
    subdir: str = Field(
        title="Subfolder",
        default="",
        description="Folder on the remote to sync to. The sharepage (subdir/index.html) and media files (subdir/media/) are placed in it. WARNING: This directory is owned by the app - it will delete unknown files!",
    )
    copy_only_mode: bool = Field(
        default=False,
        description="Only copy files to this remote instead of full synchronization. Files are not deleted on the remote, you need to do the housekeeping on your own.",
    )

    enable_immediate_sync: bool = Field(
        default=True,
        description="Sync immediately when media is added, modified or deleted in the gallery. Enable this for QR code sharing.",
    )
    enable_regular_sync: bool = Field(
        default=True,
        description="Check media folder every X minutes and synchronize any missing files.",
    )
    enable_sharepage_sync: bool = Field(
        default=True,
        description="Copy the sharepage-file (index.html) to the remote on startup.",
    )

    shareconfig: ShareConfig


class SynchronizerConfig(BaseConfig):
    model_config = SettingsConfigDict(
        title="Synchronizer and Share-Link Generation",
        json_file=f"{CONFIG_PATH}plugin_synchronizer.json",
        env_prefix="synchronizer-",
        json_schema_extra=ui_labels(
            "Synchronizer", common="Common", rclone_config="Rclone", remotes="Remotes", ondemandshareconfig="On-Demand Share"
        ),
    )

    common: Common = Common()

    rclone_config: RcloneConfig = RcloneConfig()

    remotes: list[RemoteConfig] = Field(
        json_schema_extra=new_item_default(RemoteConfig(shareconfig=ShareConfig())),
        default=[
            RemoteConfig(
                enabled=False,
                description="demo localremote",
                name="C:\\" if sys.platform == "win32" else "/",
                subdir="tmp/localsync",
                shareconfig=ShareConfig(),
            )
        ],
    )

    ondemandshareconfig: OndemandShareConfig = OndemandShareConfig(
        enabled=False,
        description="demo localremote",
        name="C:\\" if sys.platform == "win32" else "/",
        subdir="var/www/html/ondemandshare/",
        baseurl="http://localhost/ondemandshare/",
    )
