"""
Sample nodes for the blueprint app.

Pipeline idea:
  make_empty_array(x, y) -> fill_random(empty) -> Display
"""

import numpy as np

def make_empty_array(x: int, y: int) -> np.ndarray:
    """Create an empty (uninitialized) array with shape (x, y).

    Args:
      x (int): Number of rows.
      y (int): Number of columns.

    Returns:
      numpy.ndarray: Empty array with shape (x, y).
    """
    return np.empty((int(x), int(y)), dtype=float)


def fill_random(a: np.ndarray) -> np.ndarray:
    """Return a new array filled with random values in [0, 1) matching 'a' shape.

    Args:
      a (numpy.ndarray): Typically an empty array (shape source).

    Returns:
      numpy.ndarray: Randomly filled array with the same shape as 'a'.
    """
    return np.random.random(a.shape)
