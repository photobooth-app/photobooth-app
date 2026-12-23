"""Messages shown in the configuration editor when saving fails.

Only constants: the name of each one is its translation key, the text is the English source.
"""

from typing import Final

ACTION_IDS_UNIQUE: Final = "Action IDs must be unique across capture and share actions."
BACKGROUND_IMAGE_MISSING: Final = "Choose a background image or disable the background."
CAMERA_BACKEND_IDS_UNIQUE: Final = "Camera backend IDs must be unique."
CAMERA_BACKEND_NOT_ENABLED: Final = "Choose an enabled camera backend."
CAMERA_BACKEND_NONE_ENABLED: Final = "Enable at least one camera backend."
CANVAS_BACKGROUND_IMAGE_MISSING: Final = "Choose a canvas background image or disable the background."
CANVAS_FOREGROUND_IMAGE_MISSING: Final = "Choose a foreground image or disable the foreground."
CAPTURE_BACKGROUND_IMAGE_MISSING: Final = "Choose a capture background image or disable the background."
CAPTURE_MISSING: Final = "Add at least one camera capture without a predefined image."
ELEMENT_FONT_MISSING: Final = "Choose a font for this text."
ELEMENT_IMAGE_MISSING: Final = "Choose an image for this element."
FRAME_IMAGE_MISSING: Final = "Choose a frame image or disable the frame."
FRAME_OVERLAY_IMAGE_MISSING: Final = "Choose a frame image or disable the overlay."
GPIO_LONGPRESS_PAIR: Final = "With a long press, choose either pressed or released for the short press."
GPIO_PIN_ASSIGNED: Final = "This GPIO input is already assigned."
GPIO_PIN_INVALID: Final = "Choose a BCM pin number from 0 to 27."
GPIO_SYSTEM_DEDICATED_PIN: Final = "System controls require a dedicated GPIO pin."
GPIO_SYSTEM_LONGPRESS: Final = "System controls require a long press."
TRIGGER_ACTION_MISSING: Final = "Choose an existing action."
TRIGGER_INPUT_ASSIGNED: Final = "This input is already assigned to an enabled trigger."
TRIGGER_KEY_MISSING: Final = "Choose a key."
TRIGGER_LABEL_MISSING: Final = "Provide a button label or icon."
WATERMARK_IMAGE_MISSING: Final = "Choose a watermark image or disable the watermark."
WORKFLOW_FILE_MISSING: Final = "Choose a workflow file to use ComfyUI."
