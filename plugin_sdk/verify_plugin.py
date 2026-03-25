from __future__ import annotations

import argparse
import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any


def _load_sdk(sdk_dir: Path):
    if str(sdk_dir) not in sys.path:
        sys.path.insert(0, str(sdk_dir))
    import labdaq_plugin_sdk as sdk  # noqa: PLC0415

    return sdk


def _import_plugin_module(plugin_file: Path) -> None:
    module_hash = hashlib.sha1(str(plugin_file.resolve()).encode("utf-8")).hexdigest()[:12]
    module_name = f"_labdaq_sdk_verify_{plugin_file.stem}_{module_hash}"
    spec = importlib.util.spec_from_file_location(module_name, plugin_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create import spec for {plugin_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise


def _default_param_value(param: dict[str, Any]) -> Any:
    if "default" in param and param.get("default") is not None:
        return param.get("default")
    ptype = str(param.get("type") or "str").strip().lower()
    if ptype == "float":
        return 0.0
    if ptype == "int":
        return 0
    if ptype == "bool":
        return False
    if ptype == "choice":
        choices = param.get("choices") or []
        if not choices:
            return ""
        first = choices[0]
        if isinstance(first, dict):
            return first.get("value")
        return first
    return ""


def _build_validation_config(plugin_type: str, schema: dict[str, Any]) -> dict[str, Any]:
    inputs = [
        f"input_{index + 1}"
        for index, _item in enumerate(list(schema.get("inputs", [])))
    ]
    outputs = [
        {"id": f"output_{index + 1}", "kind": "time_series"}
        for index, _item in enumerate(list(schema.get("outputs", [])))
    ]
    params: dict[str, Any] = {}
    for raw_param in list(schema.get("params", [])):
        if not isinstance(raw_param, dict):
            continue
        name = str(raw_param.get("name") or "").strip()
        if not name:
            continue
        params[name] = _default_param_value(raw_param)
    return {
        "id": f"verify_{plugin_type}",
        "type": plugin_type,
        "inputs": inputs,
        "outputs": outputs,
        "params": params,
    }


def _ensure_list_of_strings(name: str, values: Any) -> None:
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list, got {type(values).__name__}")
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} must contain non-empty strings")


def verify_plugin_file(plugin_file: Path) -> tuple[bool, list[str]]:
    sdk_dir = Path(__file__).resolve().parent
    sdk = _load_sdk(sdk_dir)
    sdk.clear_registered_plugins()

    if str(plugin_file.parent) not in sys.path:
        sys.path.insert(0, str(plugin_file.parent))

    messages: list[str] = []
    try:
        _import_plugin_module(plugin_file)
    except Exception as exc:
        return False, [f"Import failed: {exc}"]

    registered = sdk.get_registered_plugin_classes()
    if not registered:
        return False, ["No plugin type was registered. Add @register_plugin(\"your_type\")."]

    for plugin_type, plugin_class in sorted(registered.items()):
        try:
            schema = plugin_class.describe()
        except Exception as exc:
            return False, [f"{plugin_type}: describe() failed: {exc}"]
        if not isinstance(schema, dict):
            return False, [f"{plugin_type}: describe() must return a dict."]
        for required_key in ("description", "inputs", "outputs", "params"):
            if required_key not in schema:
                return False, [f"{plugin_type}: describe() is missing '{required_key}'."]
        validation_config = _build_validation_config(plugin_type, schema)
        try:
            instance = plugin_class(validation_config)
        except Exception as exc:
            return False, [f"{plugin_type}: could not instantiate plugin: {exc}"]
        try:
            _ensure_list_of_strings("input_signals", list(instance.input_signals))
            _ensure_list_of_strings("output_signals", list(instance.output_signals))
        except Exception as exc:
            return False, [f"{plugin_type}: invalid signal declarations: {exc}"]
        messages.append(
            f"{plugin_type}: OK | inputs={len(instance.input_signals)} | outputs={len(instance.output_signals)} | params={len(schema.get('params', []))}"
        )
    return True, messages


def _iter_targets(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    if target.is_dir():
        return sorted(
            item
            for item in target.iterdir()
            if item.is_file() and item.suffix.lower() == ".py" and item.name != "__init__.py"
        )
    raise FileNotFoundError(f"Target not found: {target}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify that a LabDAQ plugin file or folder has the expected structure."
    )
    parser.add_argument("target", help="Path to a plugin .py file or a folder containing plugin files.")
    args = parser.parse_args(argv)

    target = Path(args.target).expanduser().resolve()
    try:
        targets = _iter_targets(target)
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1

    if not targets:
        print("ERROR: No plugin files were found.")
        return 1

    overall_ok = True
    for plugin_file in targets:
        ok, messages = verify_plugin_file(plugin_file)
        status = "OK" if ok else "ERROR"
        print(f"[{status}] {plugin_file}")
        for message in messages:
            print(f"  - {message}")
        if not ok:
            overall_ok = False

    if overall_ok:
        print("Verification passed.")
        return 0

    print("Verification failed.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
