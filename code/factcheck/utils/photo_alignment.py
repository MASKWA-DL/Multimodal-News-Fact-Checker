"""Check whether a crop, rescale or recompression shares photographic detail.

These checks apply to retrieved pictures only. Hosting verification must still
compare the whole uploaded image. A successful alignment says nothing about
the truth of a caption or whether the rest of either picture has been edited.
"""
import cv2
import numpy as np
from PIL import Image, ImageOps


def _gray(image):
    reduced = ImageOps.exif_transpose(image).convert("L")
    reduced.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    return np.asarray(reduced)


def _distinct_matches(first, second):
    pairs = cv2.BFMatcher().knnMatch(first, second, k=2)
    return {m.queryIdx: m.trainIdx for m, n in pairs if m.distance < 0.75 * n.distance}


def align_photos(original, candidate):
    """Return measurements for a well-supported overlap, otherwise None.

    Require reciprocal feature matches, geometric consensus, broad spatial
    support and agreement of the actual aligned pixels. Repeated patterns,
    logos and small shared patches should not establish photo identity.
    """
    a, b = _gray(original), _gray(candidate)
    if min(*a.shape, *b.shape) < 64:
        return None
    sift = cv2.SIFT_create(nfeatures=1600, contrastThreshold=0.02)
    ka, da = sift.detectAndCompute(a, None)
    kb, db = sift.detectAndCompute(b, None)
    if min(len(ka), len(kb)) < 12:
        return None
    forward, reverse = _distinct_matches(da, db), _distinct_matches(db, da)
    pairs = [(ka[i].pt, kb[j].pt) for i, j in forward.items() if reverse.get(j) == i]
    if len(pairs) < 12:
        return None
    x, y = np.float32(pairs).transpose(1, 0, 2).copy()
    transform, mask = cv2.estimateAffinePartial2D(x, y, ransacReprojThreshold=3)
    if transform is None:
        return None
    inliers = mask.ravel().astype(bool)
    count = int(inliers.sum())
    if count < 12 or count < 0.6 * len(pairs):
        return None
    area = cv2.contourArea(cv2.convexHull(x[inliers]))
    scale_sq = float(np.linalg.det(transform[:, :2]))
    if scale_sq <= 0 or max(area / a.size, area * scale_sq / b.size) < 0.15:
        return None

    size = (a.shape[1], a.shape[0])
    flags = cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR
    valid = cv2.warpAffine(np.full_like(b, 255), transform, size, flags=flags) == 255
    coverage = float(valid.mean())
    candidate_coverage = min(1.0, float(valid.sum()) * scale_sq / b.size)
    if max(coverage, candidate_coverage) < 0.75 or min(coverage, candidate_coverage) < 0.2:
        return None
    aligned = cv2.warpAffine(b, transform, size, flags=flags)
    left, right = a[valid].astype(np.float32), aligned[valid].astype(np.float32)
    if min(left.std(), right.std()) < 8:
        return None
    correlation = float(np.corrcoef(left, right)[0, 1])
    error = float(np.abs(left - right).mean())
    diagnostics = {}
    if correlation < 0.94 or error > 15:
        # A small sub-pixel shift on high-frequency texture can leave a
        # large raw residual. Require *stronger* geometry, broad overlap,
        # raw similarity and a second comparison at matched resolution.
        if (count < 40 or count < 0.8 * len(pairs)
                or min(coverage, candidate_coverage) < 0.75
                or min(area / a.size, area * scale_sq / b.size) < 0.30
                or correlation < 0.85 or error > 25):
            return None
        interior = cv2.erode(valid.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        left = cv2.GaussianBlur(a, (5, 5), 1.2)[interior].astype(np.float32)
        right = cv2.GaussianBlur(aligned, (5, 5), 1.2)[interior].astype(np.float32)
        if not left.size or min(left.std(), right.std()) < 8:
            return None
        # Blurring two unrelated textures can make their backgrounds agree.
        # Check whether high-frequency detail itself agrees after the warp.
        detail_a = a[interior].astype(np.float32) - left
        detail_b = aligned[interior].astype(np.float32) - right
        if min(detail_a.std(), detail_b.std()) < 2:
            return None
        detail_corr = float(np.corrcoef(detail_a, detail_b)[0, 1])
        if detail_corr < 0.40:
            return None
        smooth_corr = float(np.corrcoef(left, right)[0, 1])
        smooth_error = float(np.abs(left - right).mean())
        if smooth_corr < 0.975 or smooth_error > 12:
            return None
        diagnostics = dict(detail_correlation=round(detail_corr, 4),
                           smoothed_correlation=round(smooth_corr, 4),
                           smoothed_mean_gray_error=round(smooth_error, 2))
    return dict(inliers=count, matches=len(pairs), input_coverage=round(coverage, 4),
                candidate_coverage=round(candidate_coverage, 4),
                correlation=round(correlation, 4), mean_gray_error=round(error, 2), **diagnostics)
