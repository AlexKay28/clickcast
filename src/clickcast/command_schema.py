"""Export registered CLI parameters without parsing or invoking a command."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from enum import Enum
from pathlib import PurePath
from typing import Any, get_args

from typer import Typer
from typer.core import TyperOption
from typer.main import get_command

_SCHEMA_VERSION = 1


def _type_schema(param: Any) -> dict[str, Any]:
    # Typer 0.26+ uses its own type descriptor. Earlier releases attach a
    # Click ParamType to each parameter.
    descriptor = getattr(param, "type_descriptor", None)
    if descriptor is not None:
        choices = descriptor.choices
        if descriptor.is_tuple:
            result: dict[str, Any] = {
                "type": "tuple",
                "items": [_annotation_name(item) for item in get_args(descriptor.annotation)],
            }
        else:
            result = {"type": _annotation_name(descriptor.annotation)}
        type_info = descriptor.parameter_info
    else:
        type_info = param.type
        choices = getattr(type_info, "choices", None)
        result = {"type": type_info.name.removesuffix(" range")}
        if hasattr(type_info, "types"):
            result["items"] = [item.name for item in type_info.types]
    if choices is not None:
        result.update(
            type="choice",
            choices=[
                str(choice.value if isinstance(choice, Enum) else choice) for choice in choices
            ],
            case_sensitive=type_info.case_sensitive,
        )

    bounds = {
        label: value
        for label in ("min", "max")
        if (value := getattr(type_info, label, None)) is not None
    }
    if bounds:
        result["range"] = {
            **bounds,
            "min_open": getattr(type_info, "min_open", False),
            "max_open": getattr(type_info, "max_open", False),
            "clamp": getattr(type_info, "clamp", False),
        }
    if result["type"] in {"path", "file", "directory"}:
        result["path_constraints"] = {
            label: getattr(type_info, label)
            for label in ("exists", "file_okay", "dir_okay", "readable", "writable", "allow_dash")
            if hasattr(type_info, label)
        }
    return result


def _annotation_name(annotation: Any) -> str:
    args = get_args(annotation)
    if args and getattr(annotation, "__origin__", None) is list:
        annotation = args[0]
    name = getattr(annotation, "__name__", "custom")
    return {"str": "text", "int": "integer", "bool": "boolean", "Path": "path"}.get(name, name)


def _static_default(value: Any) -> Any:
    if isinstance(value, Enum):
        return _static_default(value.value)
    if isinstance(value, PurePath) and not value.is_absolute():
        return str(value)
    if type(value) in (str, bool, int) or value is None:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) in (list, tuple):
        return [_static_default(item) for item in value]
    raise ValueError("Unsupported default value")


def _default_schema(param: Any, *, dynamic: bool) -> dict[str, Any]:
    value = param.default
    if dynamic or param.envvar or callable(value):
        return {"kind": "dynamic"}
    if param.required or value is None:
        return {"kind": "none"}
    if getattr(param, "hide_input", False) or getattr(param, "show_default", None) is False:
        return {"kind": "omitted"}
    try:
        return {"kind": "static", "value": _static_default(value)}
    except ValueError:
        return {"kind": "omitted"}


def build_command_schema(
    app: Typer,
    path: str,
    *,
    config_defaults: Mapping[str, Collection[str]] | None = None,
) -> dict[str, Any]:
    """Describe the command at a space-separated path through the Typer app."""
    parts = path.split()
    if not parts:
        raise ValueError("A command path is required.")
    command: Any = get_command(app)
    auto_envvar = bool(command.context_settings.get("auto_envvar_prefix"))
    for part in parts:
        command = getattr(command, "commands", {}).get(part)
        if command is None:
            raise ValueError(f"Unknown command {path!r}.")
        context_settings = command.context_settings
        auto_envvar = bool(context_settings.get("auto_envvar_prefix", auto_envvar))

    configurable = (config_defaults or {}).get(" ".join(parts), ())
    parameters = []
    position = 0
    for param in command.params:
        option = isinstance(param, TyperOption)
        count = option and param.count
        flag = option and param.is_flag
        spec: dict[str, Any] = {
            "name": param.name,
            "kind": "option" if option else "argument",
            "required": param.required,
            "repeatable": bool(param.multiple or param.nargs == -1 or count),
            "nargs": 0 if flag or count else param.nargs,
            **_type_schema(param),
            "default": _default_schema(
                param,
                dynamic=param.name in configurable
                or (auto_envvar and option and param.allow_from_autoenv),
            ),
        }
        if param.help:
            spec["help"] = param.help
        if option:
            spec.update(
                options=list(param.opts),
                secondary_options=list(param.secondary_opts),
                flag=flag,
                count=count,
            )
        else:
            spec["position"] = position
            position += 1
        parameters.append(spec)

    return {
        "schema_version": _SCHEMA_VERSION,
        "command": parts,
        "help": command.help or "",
        "parameters": parameters,
    }
