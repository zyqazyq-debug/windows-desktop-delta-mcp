"""Offline only. Pass a single recipe definition on stdin or select --demo."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from desktop_core.recipe_preview import parameter_schema, preview_recipe
from desktop_core.recipe_spec import Recipe

MAX_BYTES = 1_048_576


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid_arguments")


def _unique(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("duplicate_key")
        obj[key] = value
    return obj


def _invalid(_value):
    raise ValueError("non_finite_number")


def _decode(payload):
    if len(payload) > MAX_BYTES:
        raise ValueError("too_large")
    return Recipe.model_validate(json.loads(payload.decode("utf-8-sig"),
                                           object_pairs_hook=_unique, parse_constant=_invalid))


def _demo():
    # Only the bundled example gets synthetic page IDs. Never fill or repair
    # unknown IDs from a user-supplied definition.
    template = Path(__file__).with_name("OrderLookup.template.json").read_bytes()

    def replace(match):
        token = match[0]
        digest = hashlib.sha256(b"demo-preview/" + token).hexdigest()
        return digest[:64 if token == b"@app_id@" else 24].encode("ascii")

    return _decode(re.sub(rb"@[a-z_]+@", replace, template))


def main(argv=None):
    parser = _Arguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--demo", action="store_true", help="use the bundled fictional order workflow")
    parser.add_argument("--case", action="append", help="branch name, repeated in path order")
    parser.add_argument("--steps", action="store_true", help="include declared steps and parameter roles")
    parser.add_argument("--schema", action="store_true", help="include JSON Schema for the parameters object")
    failure = "invalid_arguments"
    try:
        args = parser.parse_args(argv)
        if args.case and (len(args.case) > 16 or
                          any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", c) for c in args.case)):
            raise ValueError("invalid_arguments")
        failure = "invalid_recipe"
        if args.demo:
            recipe = _demo()
        else:
            if sys.stdin is None or sys.stdin.isatty():
                raise ValueError("pipe_required")
            recipe = _decode(sys.stdin.buffer.read(MAX_BYTES + 1))
        failure = "invalid_path"
        result = preview_recipe(recipe, cases=args.case, details=args.steps)
        if args.schema:
            result["parameter_schema"] = parameter_schema(recipe)
        result["input"] = "fictional_demo" if args.demo else "definition"
    except (ValueError, OSError, RecursionError, OverflowError):
        # Parser exceptions can contain labels, user arguments and even complete recipes.
        result = {"schema": "recipe-preview/v1", "mode": "static", "executed": False, "error": failure}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
