"""Проверка учебного примера с двумя совместимыми парами и одной несовместимой."""
import json

import numpy as np


def run():
    first = np.array([[1], [2], [3]]) + np.array([[10, 20, 30, 40]])
    second = np.zeros((2, 3), dtype=int) + np.array([10, 20, 30])
    np.testing.assert_array_equal(first, [[11, 21, 31, 41], [12, 22, 32, 42], [13, 23, 33, 43]])
    np.testing.assert_array_equal(second, [[10, 20, 30], [10, 20, 30]])
    try:
        np.zeros((2, 3)) + np.zeros((2,))
    except ValueError:
        incompatible = "ValueError"
    else:
        raise AssertionError("Несовместимая пара должна вызвать ValueError.")
    print(json.dumps({
        "first_shape": first.shape,
        "first_result": first.tolist(),
        "transfer_shape": second.shape,
        "incompatible_pair": incompatible,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
