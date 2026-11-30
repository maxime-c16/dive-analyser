"""Evaluate the frozen forest from numeric tree arrays."""

import numpy as np


def probabilities(model, x):
    p = np.zeros(len(x))
    for tree in model:
        node = np.zeros(len(x), int)
        while True:
            feature = tree[node, 0].astype(int)
            active = np.flatnonzero(feature >= 0)
            if not len(active):
                break
            rows = node[active]
            right = x[active, feature[active]] > tree[rows, 1]
            node[active] = tree[rows, 2 + right.astype(int)].astype(int)
        p += tree[node, 4]
    return p / len(model)
