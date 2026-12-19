"""Unit tests for anpr.ocr.PlateOCR text cleaning, format validation, and read_plate."""

from types import SimpleNamespace

import numpy as np
import pytest

from anpr.ocr import PlateOCR


@pytest.mark.parametrize(
    "raw_text, expected_clean, expected_valid",
    [
        # Lowercase, spaces, hyphens, and punctuation
        ("mh 02 ab-1234", "MH02AB1234", True),
        ("  dl.01*c 9988! ", "DL01C9988", True),
        ("KA-03-MG-4567", "KA03MG4567", True),
        ("mh12abc1234", "MH12ABC1234", True),
        # HSRP IND prefix stripped when full plate follows
        ("IND MH 02 AB 1234", "MH02AB1234", True),
        # Position-based O/0, I/1, B/8, S/5 corrections
        ("8R01AB1234", "BR01AB1234", True),        # 8 -> B in state code
        ("MHO2AB1234", "MH02AB1234", True),        # O -> 0 in RTO code
        ("MHI2AB1234", "MH12AB1234", True),        # I -> 1 in RTO code
        ("MHB5AB1234", "MH85AB1234", True),        # B -> 8, S -> 5 in RTO code
        ("DL0159988", "DL01S9988", True),          # 5 -> S in 1-letter series
        ("KA03084567", "KA03OB4567", True),        # 0 -> O, 8 -> B in 2-letter series
        ("MH121801234", "MH12IBO1234", True),      # 1 -> I, 8 -> B, 0 -> O in 3-letter series
        ("MH02ABOBIS", "MH02AB0815", True),        # O/B/I/S -> 0/8/1/5 in last 4 digits
        # Invalid formats
        ("", "", False),
        ("AB12", "AB12", False),
        ("INVALID123", "INVALID123", False),
        ("1234567890", "I234S67890", False),
        ("MH02ABCD1234", "MH02ABCD1234", False),   # 4 series letters not allowed
    ],
)
def test_clean_plate_text_sample_strings(raw_text, expected_clean, expected_valid):
    """clean_plate_text normalizes, applies positional fixes, and validates Indian format."""
    clean, is_valid = PlateOCR.clean_plate_text(raw_text)
    assert clean == expected_clean
    assert is_valid is expected_valid


def test_read_plate_combines_two_line_ocr_results(monkeypatch):
    """read_plate runs preprocessing, combines two-line EasyOCR results, and returns tuple."""
    ocr = PlateOCR(languages=["en"], gpu=False)
    fake_crop = np.zeros((40, 120, 3), dtype=np.uint8)
    fake_processed = np.zeros((80, 240), dtype=np.uint8)

    monkeypatch.setattr(PlateOCR, "preprocess", staticmethod(lambda img: fake_processed))
    ocr._reader = SimpleNamespace(
        readtext=lambda img: [
            ([[0, 0], [100, 0], [100, 30], [0, 30]], "MH O2", 0.90),
            ([[0, 35], [120, 35], [120, 75], [0, 75]], "AB I234", 0.80),
        ]
    )

    clean_text, confidence, is_valid = ocr.read_plate(fake_crop)
    assert clean_text == "MH02AB1234"
    assert is_valid is True
    # Length-weighted average: (0.90*5 + 0.80*7) / 12 = 10.1 / 12 = 0.8417
    assert confidence == pytest.approx(0.8417, abs=1e-4)


def test_read_plate_handles_empty_or_no_detections(monkeypatch):
    """read_plate returns ('', 0.0, False) for None/empty crops or blank OCR output."""
    ocr = PlateOCR()
    assert ocr.read_plate(None) == ("", 0.0, False)
    assert ocr.read_plate(np.array([], dtype=np.uint8)) == ("", 0.0, False)

    fake_crop = np.zeros((30, 90, 3), dtype=np.uint8)
    monkeypatch.setattr(PlateOCR, "preprocess", staticmethod(lambda img: img))
    ocr._reader = SimpleNamespace(readtext=lambda img: [])

    assert ocr.read_plate(fake_crop) == ("", 0.0, False)
