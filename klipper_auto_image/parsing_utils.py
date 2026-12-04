import argparse
import logging
import tomllib
import urllib.parse
from pathlib import Path

from klipper_auto_image import exceptions


def parse_cam_arg(value):
    """Parses a command line camera given as name=uri"""
    name, sep, uri = value.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(
            f"Camera must be given as name=uri, got '{value}'"
        )
    return {"name": name, "uri": uri}


def build_parser():
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--ws_uri", type=str, default=None)
    p.add_argument(
        "--cam",
        type=parse_cam_arg,
        nargs="+",
        action="extend",
        default=None,
        help="Camera(s) as name=uri, e.g. --cam nozzle=http://127.0.0.1:8001/snapshot",
    )
    p.add_argument("--fps", type=float, default=1.0)
    p.add_argument("--output_dir", type=Path, default=Path("/tmp"))
    p.add_argument("--post_printing_time", type=int, default=10)
    # Only settable from the config file, as [[printer_object]] tables
    p.set_defaults(printer_object=[])

    # Logging verbose/debug
    p.add_argument(
        "-d",
        "--debug",
        help="Print lots of debugging statements",
        action="store_const",
        dest="loglevel",
        const=logging.DEBUG,
        default=logging.WARNING,
    )
    p.add_argument(
        "-v",
        "--verbose",
        help="Be verbose",
        action="store_const",
        dest="loglevel",
        const=logging.INFO,
    )
    return p


def get_config(argv=None):
    """
    Builds argument parser and parses args from config file and command line.
    Command line overrides config. argv= overrides command line and config for
    testing purposes.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.config is not None:  # only in systemd / explicit case
        try:
            with open(args.config, "rb") as f:
                cfg = tomllib.load(f)
        except OSError as exc:
            raise exceptions.InvalidConfigError(
                f"Unable to read config file '{args.config}': {exc}"
            ) from exc
        except tomllib.TOMLDecodeError as exc:
            raise exceptions.InvalidConfigError(
                f"Config file '{args.config}' is not valid TOML: {exc}"
            ) from exc
        # convert "-" to "_" without erroring
        cfg = {k.replace("-", "_"): v for k, v in cfg.items()}
        parser.set_defaults(**cfg)
        args = parser.parse_args(argv)  # re-parse: config now backs the defaults
    validate_config(args)
    return args


def validate_config(args):
    if not args.ws_uri:
        raise exceptions.InvalidConfigError("Missing required config value: ws_uri")
    check_ws_uri(args.ws_uri)

    if args.fps <= 0:
        raise exceptions.InvalidConfigError("fps must be greater than 0")

    if not isinstance(args.cam, list) or not args.cam:
        raise exceptions.InvalidConfigError(
            "cam must be a non-empty list of camera configs with 'name' and 'uri'"
        )
    for cam in args.cam:
        if not isinstance(cam, dict):
            raise exceptions.InvalidConfigError(
                "Each cam entry must be a dict with 'name' and 'uri'"
            )
        # Catches typos, and top-level keys accidentally placed below a [[cam]]
        # table, which TOML assigns to that table
        unknown_keys = set(cam) - {"name", "uri"}
        if unknown_keys:
            raise exceptions.InvalidConfigError(
                f"Unknown key(s) in cam entry '{cam.get('name')}': "
                f"{', '.join(sorted(unknown_keys))}. Note that top-level settings "
                "must come before any [[cam]] or [[printer_object]] table"
            )
        if not cam.get("name") or not cam.get("uri"):
            raise exceptions.InvalidConfigError(
                "Each cam entry must define non-empty 'name' and 'uri' values"
            )

    args.printer_objects = parse_printer_objects(args.printer_object)

    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise exceptions.InvalidConfigError(
            f"Unable to create output_dir '{args.output_dir}': {exc}"
        ) from exc


def parse_printer_objects(entries):
    """
    Converts the [[printer_object]] config tables into the format used by
    Moonraker's printer.objects.subscribe: {name: [fields] or None}, where None
    means all fields. Example config:

        [[printer_object]]
        name = "extruder"
        fields = ["temperature", "target", "power"]

        [[printer_object]]
        name = "temperature_sensor chamber"  # no fields: all fields
    """
    if not isinstance(entries, list):
        raise exceptions.InvalidConfigError(
            "printer_object must be given as [[printer_object]] tables"
        )
    printer_objects = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise exceptions.InvalidConfigError(
                "Each printer_object entry must be a table with a 'name'"
            )
        unknown_keys = set(entry) - {"name", "fields"}
        if unknown_keys:
            raise exceptions.InvalidConfigError(
                f"Unknown key(s) in printer_object entry '{entry.get('name')}': "
                f"{', '.join(sorted(unknown_keys))}. Note that top-level settings "
                "must come before any [[cam]] or [[printer_object]] table"
            )
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise exceptions.InvalidConfigError(
                "Each printer_object entry must define a non-empty 'name'"
            )
        if name in printer_objects:
            raise exceptions.InvalidConfigError(
                f"printer_object '{name}' is defined more than once"
            )
        fields = entry.get("fields")
        if fields is not None and (
            not isinstance(fields, list)
            or not fields
            or not all(isinstance(f, str) and f.strip() for f in fields)
        ):
            raise exceptions.InvalidConfigError(
                f"'fields' of printer_object '{name}' must be a non-empty list of "
                "field names, or left out to subscribe to all fields"
            )
        printer_objects[name] = fields
    return printer_objects


def check_ws_uri(websocket_uri):
    """Raises error if the uri is missing any of scheme, network location, hostname and port"""
    result = urllib.parse.urlsplit(websocket_uri)
    if not all(
        [
            result.scheme,
            result.netloc,
            result.hostname,
            result.port,
        ]
    ):
        raise exceptions.InvalidConfigError(
            "Websocket URI has wrong format. Example: ws://0.0.0.0/80 or ws://localhost:8080/path."
        )
    if "ws" not in result.scheme:
        raise exceptions.InvalidConfigError("Websocket URI misses 'ws' in scheme")


def get_hostname_port(websocket_uri):
    """Parses hostname and port from uri"""
    check_ws_uri(websocket_uri)
    result = urllib.parse.urlsplit(websocket_uri)
    return result.hostname, result.port
