"""Use generated fixtures rather than news content or dataset-specific identifiers."""
import unittest

import cv2
import numpy as np
from PIL import Image

from factcheck.utils.photo_alignment import align_photos


class ResampledPhotographTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(136)
        tones = self.rng.integers(25, 232, (12, 14), dtype=np.uint8)
        self.background = cv2.resize(tones, (512, 448), interpolation=cv2.INTER_CUBIC)

    def texture(self, std):
        noise = self.rng.normal(0, std, self.background.shape)
        return np.clip(self.background + noise, 0, 255).astype(np.uint8)

    def test_resized_fine_texture_requires_geometry_and_fine_detail(self):
        original = self.texture(32)
        smaller = cv2.resize(original, (378, 331), interpolation=cv2.INTER_AREA)
        result = align_photos(Image.fromarray(original), Image.fromarray(smaller))
        self.assertIsNotNone(result)
        self.assertGreater(result["detail_correlation"], 0.4)
        self.assertGreater(result["smoothed_correlation"], 0.975)
        self.assertGreater(result["input_coverage"], 0.9)

    def test_shared_background_does_not_make_different_textures_match(self):
        first, second = self.texture(20), self.texture(20)
        self.assertIsNone(align_photos(Image.fromarray(first), Image.fromarray(second)))
