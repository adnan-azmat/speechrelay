"""Version-independent array payloads for private parent/child pipes."""

import numpy as np


def pack(value):
    if isinstance(value, np.ndarray):
        if value.dtype.hasobject:
            raise ValueError("object arrays are not pipe payloads")
        return {"__array__": (value.dtype.str, value.shape, value.tobytes())}
    if isinstance(value, dict):
        return {key: pack(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return tuple(pack(item) for item in value)
    return value


def unpack(value):
    if isinstance(value, dict):
        if set(value) == {"__array__"}:
            dtype, shape, data = value["__array__"]
            return np.frombuffer(data, dtype=dtype).reshape(shape).copy()
        return {key: unpack(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return tuple(unpack(item) for item in value)
    return value
