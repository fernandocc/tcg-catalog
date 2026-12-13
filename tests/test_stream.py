"""Phone stream handling: the crop rectangle's coordinate chain (scanner portrait -> stream landscape ->
phone video, landscape or portrait phone), the camera server's JPEG pass-through, and that the scanner
still recognises cards in 'fast' (1280-wide) and greyed-out (cropped) frames.

    ./venv/bin/python -m unittest tests.test_stream -v
"""
import sys
import unittest

import cv2
import numpy as np
from PIL import Image

from tests import camera_sim as sim
from tests.camera_sim import ROOT, ls

sys.path.insert(0, str(ROOT / "tools"))
import phone_cam_server as cam  # noqa: E402


def _grey_outside(img, rect):
    """What the phone page does with a crop: paint everything outside rect (0-1) flat grey."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = rect
    out = np.full_like(img, 128)
    ys, ye, xs, xe = int(y0 * h), int(round(y1 * h)), int(x0 * w), int(round(x1 * w))
    out[ys:ye, xs:xe] = img[ys:ye, xs:xe]
    return out


class CropCoordinates(unittest.TestCase):
    def _portrait_frame_with_box(self, box, shape=(1920, 1080)):
        f = np.zeros(shape + (3,), np.uint8)
        x, y, w, h = box
        f[y:y + h, x:x + w] = 255
        return f

    def test_landscape_phone(self):
        well = (120, 330, 840, 1260)
        portrait = self._portrait_frame_with_box(well)
        stream = cv2.rotate(portrait, cv2.ROTATE_90_COUNTERCLOCKWISE)        # what the server streams
        rect = cam.phone_crop(*ls.crop_for(well, portrait.shape, pad=0), portrait=False)
        kept = _grey_outside(stream, rect)
        back = cv2.rotate(kept, cv2.ROTATE_90_CLOCKWISE)                     # what the scanner then sees
        x, y, w, h = well
        self.assertTrue((back[y + 2:y + h - 2, x + 2:x + w - 2] == 255).all(), "well cut off by the crop")
        self.assertLess(np.count_nonzero(kept == 255), stream.size * 0.6)

    def test_portrait_phone(self):
        # the phone sends portrait video; the server turns it counter-clockwise into the landscape stream
        well = (100, 300, 860, 1300)
        scanner_view = self._portrait_frame_with_box(well)
        stream = cv2.rotate(scanner_view, cv2.ROTATE_90_COUNTERCLOCKWISE)
        phone = cv2.rotate(stream, cv2.ROTATE_90_CLOCKWISE)                  # the phone's own (portrait) video
        self.assertTrue(np.array_equal(cv2.rotate(phone, cv2.ROTATE_90_COUNTERCLOCKWISE), stream))
        rect = cam.phone_crop(*ls.crop_for(well, scanner_view.shape, pad=0), portrait=True)
        back = cv2.rotate(cv2.rotate(_grey_outside(phone, rect), cv2.ROTATE_90_COUNTERCLOCKWISE), cv2.ROTATE_90_CLOCKWISE)
        x, y, w, h = well
        self.assertTrue((back[y + 2:y + h - 2, x + 2:x + w - 2] == 255).all(), "well cut off by the crop")

    def test_padding_and_clipping(self):
        u0, v0, u1, v1 = ls.crop_for((0, 0, 1080, 1920), (1920, 1080), pad=0.2)
        self.assertEqual((u0, v0, u1, v1), (0.0, 0.0, 1.0, 1.0))


class CameraServer(unittest.TestCase):
    def test_jpeg_size(self):
        for w, h in ((1920, 1080), (1280, 720), (1080, 1920)):
            ok, buf = cv2.imencode(".jpg", np.zeros((h, w, 3), np.uint8))
            self.assertEqual(cam.jpeg_size(buf.tobytes()), (w, h))
        self.assertIsNone(cam.jpeg_size(b"not a jpeg"))

    def test_landscape_passes_through_untouched(self):
        ok, buf = cv2.imencode(".jpg", np.random.default_rng(1).integers(0, 255, (720, 1280, 3), dtype=np.uint8))
        out, portrait = cam.normalize(buf.tobytes())
        self.assertEqual(out, buf.tobytes())
        self.assertFalse(portrait)

    def test_portrait_is_turned(self):
        ok, buf = cv2.imencode(".jpg", np.zeros((1920, 1080, 3), np.uint8))
        out, portrait = cam.normalize(buf.tobytes())
        self.assertTrue(portrait)
        self.assertEqual(cam.jpeg_size(out), (1920, 1080))
        self.assertEqual(cam.normalize(b"garbage"), (None, False))


@unittest.skipUnless(sim.have_catalog(), "needs collection.db and image_cache/")
class StreamFrames(unittest.TestCase):
    """Synthetic rig frames as the scanner gets them from the 'fast' stream and with the phone crop on."""

    @classmethod
    def setUpClass(cls):
        import scan_bench as sb
        cls.sb, cls.index = sb, sim.load_index()

    def _adds(self, frames):
        ls.reset_state()
        matcher = ls.CardMatcher(self.index, image_dir=sim.IMAGES)
        held, committed = None, None
        for f in frames:
            corners, _ = ls.detect_card(f)
            prev = ls._smooth_prev
            corners = ls.smooth_corners(corners)
            committed, _ = matcher.frame(None if corners is None else ls.warp_card(f, corners),
                                         steady=corners is not None and corners is prev)
            if committed is not None:
                break
        return committed

    def test_fast_stream_and_crop(self):
        for k in sim.sample_rows(self.index, 6, seed=33):
            cid = self.index["card_ids"][k]
            full, _ = self.sb.build_frame(sim.card_picture(cid), 1.5, (6, -4))
            small = cv2.resize(full, (720, 1280), interpolation=cv2.INTER_AREA)            # 'fast': 1280-wide stream
            got = self._adds([small] * 6)
            self.assertIsNotNone(got, f"{cid}: not added from a 1280-wide frame")
            self.assertEqual(self.index["ident"][got], self.index["ident"][k])
            # lock the well on full frames, then continue on greyed-out ones as the phone sends them
            ls.reset_state()
            for _ in range(ls.WELL_LOCK_AGREE + 1):
                ls.detect_card(full)
            self.assertTrue(ls.well_is_locked())
            well = ls._last_well
            stream_rect = ls.crop_for(well, full.shape)
            stream = cv2.rotate(full, cv2.ROTATE_90_COUNTERCLOCKWISE)
            greyed = cv2.rotate(_grey_outside(stream, cam.phone_crop(*stream_rect, portrait=False)), cv2.ROTATE_90_CLOCKWISE)
            for _ in range(3 * ls.WELL_LOCK_RECHECK):
                corners, w2 = ls.detect_card(greyed)
                self.assertIsNotNone(corners, f"{cid}: card lost in a cropped frame")
            self.assertTrue(ls.well_is_locked(), "well tracker let go of the well in cropped frames")

    def test_crop_shrinks_frames(self):
        """The real rig has textured Slinger plastic around the well (the synthetic frames are flat grey
        there, which would hide the effect): with texture outside the well, greying it must shrink the JPEG."""
        cid = self.index["card_ids"][sim.sample_rows(self.index, 1, seed=34)[0]]
        full, _ = self.sb.build_frame(sim.card_picture(cid), 0.5, (0, 0))
        x, y, w, h = self.sb.WELL
        texture = np.random.default_rng(4).integers(90, 200, full.shape, dtype=np.uint8)
        texture = cv2.GaussianBlur(texture, (0, 0), 1.2)
        rig = texture.copy()
        rig[y:y + h, x:x + w] = full[y:y + h, x:x + w]
        stream = cv2.rotate(rig, cv2.ROTATE_90_COUNTERCLOCKWISE)
        greyed = _grey_outside(stream, cam.phone_crop(*ls.crop_for((x, y, w, h), rig.shape), portrait=False))
        a = len(cv2.imencode(".jpg", stream, [cv2.IMWRITE_JPEG_QUALITY, 85])[1])
        b = len(cv2.imencode(".jpg", greyed, [cv2.IMWRITE_JPEG_QUALITY, 85])[1])
        print(f"\n  textured rig frame: {a // 1024} KB full, {b // 1024} KB cropped ({100 * b // a}%)")
        self.assertLess(b, 0.8 * a)


class UprightRotation(unittest.TestCase):
    def test_matches_pil_transpose(self):
        img = np.random.default_rng(2).integers(0, 255, (342, 245, 3), dtype=np.uint8)
        pil = Image.fromarray(img)
        for r, rot in enumerate(ls.ROTATIONS):
            want = np.asarray(pil if rot is None else pil.transpose(rot))
            self.assertTrue(np.array_equal(ls._upright(img, r), want), f"rotation {r}")


if __name__ == "__main__":
    unittest.main()
