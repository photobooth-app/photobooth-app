import logging
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from photobooth.utils.multistereo_calibration.algorithms.simple import SimpleCalibrationUtil
from photobooth.utils.multistereo_calibration.charuco_board import generate_board, get_detector

logger = logging.getLogger(__name__)


@pytest.fixture
def dummy_charuco_images(tmp_path: Path):
    ref_board_img = generate_board((7, 5))

    image_paths: list[list[Path]] = []
    for cam_id in range(4):
        board_img = ref_board_img.copy()

        # --- Apply random offset + rotation ---
        h, w = board_img.shape[:2]
        center = (w // 2, h // 2)

        # Small random rotation in degrees
        angle = np.random.uniform(-5, 5)  # ±5°
        # Small random translation
        tx = np.random.randint(-20, 20)
        ty = np.random.randint(-20, 20)

        # Build affine transform
        M = cv2.getRotationMatrix2D(center, angle, 1.0)
        M[0, 2] += tx
        M[1, 2] += ty

        if cam_id != 0:
            warped = cv2.warpAffine(board_img, M, (w, h))
        else:
            warped = board_img

        image_path = tmp_path / f"charuco_cam{cam_id}.jpg"
        cv2.imwrite(str(image_path), warped)
        image_paths.append([image_path])

    return image_paths


def test_generate_board_even(tmp_path: Path):
    board = generate_board((8, 10))

    cv2.imwrite(f"{tmp_path}/charuco_board_generated.jpg", board)

    detector = get_detector((8, 10), square_length=40, marker_length=20)
    corners, ids, _, _ = detector.detectBoard(board)
    assert len(corners) == (8 - 1) * (10 - 1)
    assert len(ids) == (8 - 1) * (10 - 1)


def test_generate_board_odd(tmp_path: Path):
    board = generate_board((15, 9))

    cv2.imwrite(f"{tmp_path}/charuco_board_generated.jpg", board)

    detector = get_detector((15, 9), square_length=40, marker_length=20)
    corners, ids, _, _ = detector.detectBoard(board)
    assert len(corners) == (15 - 1) * (9 - 1)
    assert len(ids) == (15 - 1) * (9 - 1)


def test_calibration_util_calibrate(tmp_path: Path, dummy_charuco_images):
    cameras = dummy_charuco_images
    detector = get_detector((7, 5), square_length=40, marker_length=20)
    calibrator = SimpleCalibrationUtil()
    calibrator.calibrate_all(cameras, 0, detector)
    calibrator.save_calibration_data(tmp_path)
    calibrator.reset_calibration_data()

    calibrator.load_calibration_data(tmp_path)
    _ = calibrator.align_all([Image.open(item[0]) for item in cameras], True)

    calibrator2 = SimpleCalibrationUtil()
    calibrator2.load_calibration_data(tmp_path)
    _ = calibrator2.align_all([Image.open(item[0]) for item in cameras], True)


def test_calibration_util_multi_image_pairs_corners_per_capture(tmp_path: Path):
    """Multi-image calibration must pair corners per synchronized capture, not across different board poses."""
    board = generate_board((7, 5))
    h, w = board.shape[:2]

    # Known camera-1 -> camera-0 transform: pure translation (tx=30, ty=-20)
    # So cam1 sees the board shifted by (-30, +20) relative to cam0.
    H_cam0_to_cam1 = np.array([[1.0, 0.0, -30.0], [0.0, 1.0, 20.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    H_expected_cam1_to_cam0 = np.linalg.inv(H_cam0_to_cam1)

    # Create two distinctly different board poses (rotated + shifted in world space)
    pose_transforms = [
        cv2.getRotationMatrix2D((w // 2, h // 2), -8.0, 0.85),
        cv2.getRotationMatrix2D((w // 2, h // 2), 10.0, 0.85),
    ]
    pose_transforms[0][0, 2] -= 40
    pose_transforms[1][0, 2] += 40

    cam0_files: list[Path] = []
    cam1_files: list[Path] = []

    for idx, M_pose in enumerate(pose_transforms):
        cam0_img = cv2.warpAffine(board, M_pose, (w, h), borderValue=255)
        cam1_img = cv2.warpPerspective(cam0_img, H_cam0_to_cam1, (w, h), borderValue=255)

        # Occlude left half of pose 1 in cam1 only so IDs detected in pose 0 vs pose 1 differ between cameras
        if idx == 1:
            cam1_img[:, : w // 2] = 255

        p0 = tmp_path / f"cam0_pose{idx}.jpg"
        p1 = tmp_path / f"cam1_pose{idx}.jpg"
        cv2.imwrite(str(p0), cam0_img)
        cv2.imwrite(str(p1), cam1_img)
        cam0_files.append(p0)
        cam1_files.append(p1)

    detector = get_detector((7, 5), square_length=20, marker_length=15)
    calibrator = SimpleCalibrationUtil()
    calibrator.calibrate_all([cam0_files, cam1_files], ref_idx=0, detector=detector)

    H_estimated = calibrator._caldataalign[1].H
    H_estimated = H_estimated / H_estimated[2, 2]
    assert np.allclose(H_estimated, H_expected_cam1_to_cam0, atol=2.0)


def test_generate_board_and_detector_share_aruco_dictionary():
    # 24x24 board requires 288 markers (> 250), proving get_detector uses the same DICT_4X4_1000 as generate_board
    board = generate_board((24, 24), square_length_mm=10, marker_length_mm=7.5)
    detector = get_detector((24, 24), square_length=10, marker_length=7.5)
    corners, ids, _, _ = detector.detectBoard(board)
    assert ids is not None and corners is not None
    assert len(ids) > 250


def test_compute_common_crop_rounds_inward():
    calibrator = SimpleCalibrationUtil()
    calibrator.identity_all(number_cameras=2, img_width=100, img_height=100)
    # Fractional shift (+0.4, +0.4) -> warped left=0.4 (ceil->1), right=100.4 (min with 100 -> 100)
    # Fractional shift (-0.4, -0.4) -> warped left=-0.4 (max with 0 -> 0), right=99.6 (floor->99)
    calibrator._caldataalign[0].H = np.array([[1.0, 0.0, 0.4], [0.0, 1.0, 0.4], [0.0, 0.0, 1.0]])
    calibrator._caldataalign[1].H = np.array([[1.0, 0.0, -0.4], [0.0, 1.0, -0.4], [0.0, 0.0, 1.0]])

    images = [Image.new("RGB", (100, 100), (200, 200, 200)), Image.new("RGB", (100, 100), (200, 200, 200))]
    aligned = calibrator.align_all(images, crop=True)

    # Inward rounding crops to (1, 1, 99, 99) -> 98x98 with no black warped border pixels
    assert [img.size for img in aligned] == [(98, 98), (98, 98)]


def test_calibration_util_save_with_fewer_cameras(tmp_path: Path):
    """The files of cameras that are not there anymore must not stay, otherwise the number of images never fits again."""
    calibrator = SimpleCalibrationUtil()
    calibrator.identity_all(4, 100, 80)
    calibrator.save_calibration_data(tmp_path)
    calibrator.identity_all(3, 100, 80)
    calibrator.save_calibration_data(tmp_path)

    loaded = SimpleCalibrationUtil()
    loaded.load_calibration_data(tmp_path)

    assert len(loaded.align_all([Image.new("RGB", (100, 80)) for _ in range(3)], crop=True)) == 3
