"""Self-check of fuse.features: leave-one-out author signals never see the work itself."""
import math

import fuse

rows = [{"work": w, "author": a, "label": l, "source": s} for w, a, l, s in [
    ("w1", "A", "1", "x"), ("w2", "A", "pending_human", "x"), ("w3", "B", "0", "douyin"), ("w4", "B", "1", "pixiv")]]
scores = {"w1": 0.9, "w2": 0.5, "w3": 0.1}  # w4 has no image score: dropped
kept, X = fuse.features(rows, scores)
assert [r["work"] for r in kept] == ["w1", "w2", "w3"]
mu = (fuse.logit(0.9) + 0 + fuse.logit(0.1)) / 3
assert math.isclose(X[0][1], (0 + 3 * mu) / 4)                  # w1's prior uses w2 only
assert X[0][2] == 0 and math.isclose(X[1][2], 1 / 4)             # w1's own AI label is not in its share
assert math.isclose(X[2][1], mu) and math.isclose(X[2][2], 1 / 4)  # w4 counts as a labeled sibling without a score
assert list(X[2][3:]) == [0, 1]
print("ok")
