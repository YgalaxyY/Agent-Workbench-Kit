"""Deliberately small, typed tools for Workbench."""
SHAPE = {
    "type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 10_000},
    "maxItems": 8,
}
PAIR = {
    "type": "object", "properties": {"a": SHAPE, "b": SHAPE},
    "required": ["a", "b"], "additionalProperties": False,
}
TOOL_REQUEST = {
    "type": "object", "properties": {
        "pairs": {"type": "array", "items": PAIR, "minItems": 1, "maxItems": 4},
    }, "required": ["pairs"], "additionalProperties": False,
}


class ToolError(ValueError):
    """A tool request was outside the supported input."""


def broadcasting(arguments):
    if not isinstance(arguments, dict) or set(arguments) != {"pairs"}:
        raise ToolError("Ожидается объект с парами форм.")
    pairs = arguments["pairs"]
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= 4:
        raise ToolError("Передай от одной до четырёх пар форм.")
    for pair in pairs:
        if (not isinstance(pair, dict) or set(pair) != {"a", "b"}
                or any(not isinstance(shape, list) or len(shape) > 8
                       or any(type(axis) is not int or not 0 <= axis <= 10_000 for axis in shape)
                       for shape in pair.values())):
            raise ToolError("Укажи две формы из целых неотрицательных размеров.")
    try:
        from numpy import broadcast_shapes
    except ImportError as error:
        raise ToolError("Для инструмента broadcasting установи NumPy в окружении запуска.") from error
    results = []
    for pair in pairs:
        try:
            outcome = {"shape": list(broadcast_shapes(tuple(pair["a"]), tuple(pair["b"])))}
        except ValueError:
            outcome = {"error": "ValueError"}
        results.append({**pair, **outcome})
    return results
