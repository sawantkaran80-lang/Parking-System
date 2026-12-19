"""EasyOCR reader and Indian license plate text cleaner/validator."""

import re
from typing import Any, List, Optional, Tuple

# Standard Indian registration format:
# 2 state letters + 2 district digits + 1-3 series letters + 4 digits (e.g. MH02AB1234).
INDIAN_PLATE_REGEX = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$")

# Common OCR confusions between visually similar letters and digits.
DIGIT_TO_LETTER = {
    "0": "O",
    "1": "I",
    "8": "B",
    "5": "S",
}

LETTER_TO_DIGIT = {
    "O": "0",
    "I": "1",
    "B": "8",
    "S": "5",
}


class PlateOCR:
    """Reads and cleans Indian vehicle registration numbers from cropped plate images."""

    def __init__(self, languages: Optional[List[str]] = None, gpu: bool = False):
        """Initialize EasyOCR settings (CPU by default for normal laptops)."""
        self.languages = languages or ["en"]
        self.gpu = gpu
        self._reader: Any = None

    @property
    def reader(self) -> Any:
        """Lazily load the EasyOCR Reader so module import stays fast and lightweight."""
        if self._reader is None:
            self._reader = self._load_reader()
        return self._reader

    def _load_reader(self) -> Any:
        """Create the EasyOCR Reader instance."""
        try:
            import easyocr
        except ImportError as exc:
            raise ImportError(
                "EasyOCR is required for PlateOCR. Install it with: pip install easyocr"
            ) from exc

        return easyocr.Reader(self.languages, gpu=self.gpu)

    @staticmethod
    def preprocess(plate_crop) -> Any:
        """
        Preprocess a cropped license plate image for better OCR accuracy:
        1. Convert BGR image to grayscale
        2. Upscale 2x using cubic interpolation
        3. Apply bilateral filter (smooths noise while keeping character edges sharp)
        4. Apply Gaussian adaptive thresholding for uneven gate lighting
        """
        if plate_crop is None or getattr(plate_crop, "size", 0) == 0:
            raise ValueError("plate_crop is empty or None.")

        try:
            import cv2
        except ImportError as exc:
            raise ImportError(
                "OpenCV is required for image preprocessing. Install it with: pip install opencv-python"
            ) from exc

        if len(plate_crop.shape) == 3:
            gray = cv2.cvtColor(plate_crop, cv2.COLOR_BGR2GRAY)
        else:
            gray = plate_crop

        resized = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        filtered = cv2.bilateralFilter(resized, d=11, sigmaColor=17, sigmaSpace=17)
        thresh = cv2.adaptiveThreshold(
            filtered,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            blockSize=11,
            C=2,
        )
        return thresh

    @staticmethod
    def is_valid_format(text: str) -> bool:
        """Check whether text matches Indian plate pattern: 2L + 2D + 1-3L + 4D."""
        return bool(INDIAN_PLATE_REGEX.match(text))

    @classmethod
    def clean_plate_text(cls, raw_text: str) -> Tuple[str, bool]:
        """
        Normalize raw OCR text and fix position-based O/0, I/1, B/8, S/5 confusions.

        Returns:
            (clean_text, is_valid_format)
        """
        if not raw_text:
            return "", False

        # Step 1: Uppercase and strip all spaces and special characters.
        cleaned = re.sub(r"[^A-Z0-9]", "", raw_text.upper())

        # Step 2: Strip optional 'IND' HSRP badge prefix if extra characters precede the plate.
        if cleaned.startswith("IND") and 12 <= len(cleaned) <= 14:
            cleaned = cleaned[3:]

        # Step 3: Apply position-aware correction only when length fits Indian plates (9-11 chars).
        if 9 <= len(cleaned) <= 11:
            chars = list(cleaned)

            # Positions 0..1 -> State code (2 letters)
            for idx in (0, 1):
                chars[idx] = DIGIT_TO_LETTER.get(chars[idx], chars[idx])

            # Positions 2..3 -> RTO district code (2 digits)
            for idx in (2, 3):
                chars[idx] = LETTER_TO_DIGIT.get(chars[idx], chars[idx])

            # Positions 4..-4 -> Series code (1 to 3 letters)
            for idx in range(4, len(chars) - 4):
                chars[idx] = DIGIT_TO_LETTER.get(chars[idx], chars[idx])

            # Last 4 positions -> Registration number (4 digits)
            for idx in range(len(chars) - 4, len(chars)):
                chars[idx] = LETTER_TO_DIGIT.get(chars[idx], chars[idx])

            cleaned = "".join(chars)

        return cleaned, cls.is_valid_format(cleaned)

    def read_plate(self, plate_crop) -> Tuple[str, float, bool]:
        """
        Preprocess a cropped plate image, run EasyOCR, clean text, and validate format.

        Returns:
            (clean_text, confidence, is_valid_format)
        """
        if plate_crop is None or getattr(plate_crop, "size", 0) == 0:
            return "", 0.0, False

        processed = self.preprocess(plate_crop)
        results = self.reader.readtext(processed)

        if not results:
            return "", 0.0, False

        # Combine multi-part EasyOCR detections (e.g., two-line plates) with length-weighted confidence.
        texts: List[str] = []
        weighted_conf_sum = 0.0
        total_weight = 0

        for item in results:
            # EasyOCR returns (bbox, text, confidence)
            if len(item) < 3:
                continue
            _, text_part, conf = item[0], str(item[1]), float(item[2])
            stripped = text_part.strip()
            if not stripped:
                continue
            texts.append(stripped)
            weight = len(stripped)
            weighted_conf_sum += conf * weight
            total_weight += weight

        if not texts or total_weight == 0:
            return "", 0.0, False

        combined_raw = " ".join(texts)
        avg_confidence = round(weighted_conf_sum / total_weight, 4)
        clean_text, is_valid = self.clean_plate_text(combined_raw)
        return clean_text, avg_confidence, is_valid
