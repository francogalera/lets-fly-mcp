"""Where a value breaks a JSON Schema, for the server's arguments and the selftest's live replies. Python 3.9 and the
standard library: the host runs it too."""


def problems(value, schema, path=""):
    """Where value breaks schema, as (path, message) pairs; empty when it fits."""
    kind = schema.get("type")
    if kind and not _is(value, kind):
        return [(path, f"{path or 'value'}: expected {kind}")]
    if "anyOf" in schema:
        return _closest(value, schema["anyOf"], path)
    if "enum" in schema and value not in schema["enum"]:
        return [(path, f"{path}: must be one of {', '.join(schema['enum'])}")]
    if "minimum" in schema and value < schema["minimum"] or "maximum" in schema and value > schema["maximum"]:
        return [(path, f"{path}: out of range ({schema.get('minimum')} to {schema.get('maximum')})")]
    if "maxLength" in schema and len(value) > schema["maxLength"]:
        return [(path, f"{path}: longer than {schema['maxLength']} characters")]
    if kind == "array":
        return [p for i, v in enumerate(value) for p in problems(v, schema["items"], f"{path}[{i}]")]
    if kind != "object":
        return []
    props, extra = schema.get("properties", {}), schema.get("additionalProperties", True)
    at = {k: f"{path}.{k}" if path else k for k in [*value, *schema.get("required", [])]}
    found = [(at[k], f"{at[k]}: unknown parameter") for k in value if k not in props and extra is False]
    found += [(at[k], f"{at[k]}: missing") for k in schema.get("required", []) if k not in value]
    for k, v in value.items():
        rule = props.get(k, extra if isinstance(extra, dict) else None)
        found += problems(v, rule, at[k]) if rule else []
    return found


def _closest(value, branches, path):
    """The problems of the branch that fits, else of the one sharing most keys with value, then with fewest."""
    keys = set(value) if isinstance(value, dict) else set()
    found = [(problems(value, b, path), len(keys & set(b.get("properties", {})))) for b in branches]
    return min(found, key=lambda f: (bool(f[0]), -f[1], len(f[0])))[0]


def _is(value, kind):
    if kind in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, {"string": str, "boolean": bool, "integer": int, "number": (int, float), "array": list,
                              "object": dict, "null": type(None)}[kind])
