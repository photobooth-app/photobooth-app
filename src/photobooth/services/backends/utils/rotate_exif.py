import io

import piexif

from photobooth.services.config.groups.cameras import Orientation


def parse_orientation(orientation_choice: Orientation) -> int:
    orientation = int(orientation_choice.split(":", 1)[0])
    if not 1 <= orientation <= 8:
        raise ValueError(f"invalid orientation choice {orientation_choice} results in invalid value: {orientation}.")
    return orientation


def set_exif_orientation(jpeg_image: bytes, orientation_choice: Orientation) -> bytes:
    """Set the EXIF orientation without recompressing the JPEG."""
    orientation = parse_orientation(orientation_choice)
    # piexif treats unrecognized bytes as a filename, turning a damaged frame into a filesystem error.
    if not jpeg_image.startswith(b"\xff\xd8"):
        raise ValueError("Invalid JPEG data")

    exif = piexif.load(jpeg_image)
    exif["0th"][piexif.ImageIFD.Orientation] = orientation
    output = io.BytesIO()
    piexif.insert(piexif.dump(exif), jpeg_image, output)
    return output.getvalue()
