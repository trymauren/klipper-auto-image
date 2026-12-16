# Klipper auto image

Klipper auto image records every print on a Klipper 3D printer. For each print it saves camera images, temperatures and other printer values, and the print job's details from Moonraker.

We built it to collect recorded prints, with images and sensor data on one timeline, for developing and testing a detector for print defects.

It runs as a background service, either on the printer itself (the same machine as Klipper and Moonraker, usually a Raspberry Pi) or on another machine on the same network. It starts recording by itself when a print starts and stops when the print is done.

## Quick start

On the printer's computer, as your normal user (not root):

```bash
git clone https://github.com/trymauren/klipper-auto-image.git
cd klipper-auto-image
make install
nano ~/printer_data/config/klipper-auto-image.conf   # set output_dir and your cameras
sudo systemctl start klipper-auto-image
tail -f ~/printer_data/logs/klipper-auto-image.log
```

Start a print. A new folder with images appears in `output_dir` once the first layer is printed.

## Contents

- [Functionality](#functionality)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Running the service](#running-the-service)
- [Recorded data](#recorded-data)
- [Troubleshooting](#troubleshooting)
- [How it works](#how-it-works)
- [Development](#development)
- [License](#license)

## Functionality

- Watches the printer through Moonraker and knows when a print starts, pauses, resumes, finishes, is cancelled or fails.
- Creates one folder per print.
- Takes a snapshot from each configured camera at a fixed interval, starting at the first layer.
- Keeps recording for a configurable time after the print ends, to capture images and sensor data from the finished print.
- Records the printer values you choose, such as extruder and bed temperatures, heater power and fan speeds, every time they change.
- Saves the print job's details from Moonraker's job history (file name, slicer metadata, etc).
- Reconnects by itself if Moonraker restarts, Klipper restarts, the network drops or a camera stops responding.

## Requirements

- A printer running Klipper and Moonraker.
- Cameras with an HTTP snapshot URL. [Crowsnest](https://docs.mainsail.xyz/crowsnest/) provides this.
- [uv](https://docs.astral.sh/uv/) installed at `~/.local/bin/uv`, which is uv's default location. uv installs the right Python version (3.14) and all dependencies by itself.
- **For capture during printing:** your slicer must report layer changes to Klipper. Without this, images are only taken after the print ends (see [Layer information from the slicer](#layer-information-from-the-slicer)).
- **When running on another machine than the printer:** that machine must be able to reach Moonraker and the cameras over the network (see [Running on another machine](#running-on-another-machine)).

## Installation

```bash
git clone https://github.com/trymauren/klipper-auto-image.git
cd klipper-auto-image
make install
```

You can clone the repository anywhere. The service is set up to run from wherever you ran `make install`, so don't move the folder afterwards (or run `make install` again if you do).

`make install` installs Python and the dependencies into the repository folder, installs the systemd service and enables it, and copies an example config file to `~/printer_data/config/klipper-auto-image.conf`. An existing config file is kept. It doesn't start the service.

Klipper auto image is a standalone systemd service. It's not managed by Moonraker, and installing it doesn't change any Moonraker files.

After installing, edit the config file (next section), then start the service:

```bash
sudo systemctl start klipper-auto-image
```

### Updating

```bash
cd ~/klipper-auto-image
make update
```

### Uninstalling

```bash
cd ~/klipper-auto-image
make uninstall
```

This stops and disables the service, and removes the service file. It keeps your config file (`~/printer_data/config/klipper-auto-image.conf`) and your recorded data. Delete those, and the repository folder, yourself if you no longer need them.

## Configuration

The config file is `~/printer_data/config/klipper-auto-image.conf`.

The file uses [TOML](https://toml.io): `key = value`, text in double quotes, and `#` for comments. After every change, restart the service (see [Running the service](#running-the-service)).

### Full example

```toml
ws_uri = "ws://localhost:7125/websocket"
output_dir = "/home/pi/image-data"
fps = 0.05                 # one image every 20 seconds
post_printing_time = 60    # keep recording 60 seconds after the print ends

[[cam]]
name = "nozzle"
uri = "http://127.0.0.1:8080/snapshot"

[[cam]]
name = "bed"
uri = "http://127.0.0.1:8081/snapshot"

[[printer_object]]
name = "extruder"
fields = ["temperature", "target", "power"]

[[printer_object]]
name = "heater_bed"
fields = ["temperature", "target", "power"]

[[printer_object]]
name = "temperature_sensor chamber"
```

**Order matters:** all plain settings (`ws_uri`, `fps`, …) must come **before** the first `[[cam]]` or `[[printer_object]]`. In TOML, a setting written below a table belongs to that table.

### Settings

| Setting | Required | Meaning |
|---|---|---|
| `ws_uri` | yes | Moonraker's websocket address. On the same machine: `ws://localhost:7125/websocket`. |
| `output_dir` | no | Folder where recordings are saved. Default: `/tmp`, which is emptied on reboot, so set this. Created if it doesn't exist. |
| `fps` | no | Images per second, per camera. Default: `1`. `0.05` means one image every 20 seconds. Must be greater than 0. |
| `post_printing_time` | no | Seconds to keep recording after a print finishes, is cancelled or fails. Default: `10`. |

### Cameras: `[[cam]]`

Add one `[[cam]]` table per camera. At least one is required.

| Key | Meaning |
|---|---|
| `name` | Your name for the camera. Used as the folder name for its images, so keep it short and without slashes. |
| `uri` | The camera's snapshot URL. It must return a single image (JPEG) per request. |

**With Crowsnest on the same machine,** the snapshot URL is `http://127.0.0.1:<port>/snapshot`, where `<port>` is the `port` of that camera in `crowsnest.conf`:

```ini
# ~/printer_data/config/crowsnest.conf
[cam nozzle]
mode: ustreamer
port: 8080
device: /dev/video0
```

```toml
# ~/printer_data/config/klipper-auto-image.conf
[[cam]]
name = "nozzle"
uri = "http://127.0.0.1:8080/snapshot"
```

To check a URL, open it in a browser. You should see a single still image.

### Printer values: `[[printer_object]]`

Add one `[[printer_object]]` table for each Klipper object you want to record.

| Key | Meaning |
|---|---|
| `name` | The object's exact name in Klipper, e.g. `extruder`, `extruder1`, `heater_bed`, `temperature_sensor chamber`, `temperature_fan electronics`. |
| `fields` | Optional. Which of the object's values to record, e.g. `["temperature", "target", "power"]`. Leave it out to record all of the object's values. |

If you configure no printer objects, no sensor data is recorded. Images and job details are still saved.

**Finding the object names:** each time the service connects to the printer, it writes the list of all available objects to its log. Open the log (see [Logs](#logs)), find the line `Available printer objects:`, and copy the names you want into the config. Names with a space, like `temperature_sensor chamber`, must be written exactly like that, including the space.

**Common objects and their values** (from the [Moonraker printer objects reference](https://moonraker.readthedocs.io/en/latest/printer_objects/)):

| Object | Values |
|---|---|
| `extruder`, `extruder1`, … | `temperature`, `target`, `power`, `pressure_advance`, `smooth_time`, `can_extrude` |
| `heater_bed` | `temperature`, `target`, `power` |
| `heater_generic <name>` | `temperature`, `target`, `power` |
| `temperature_sensor <name>` | `temperature`, `measured_min_temp`, `measured_max_temp` |
| `temperature_fan <name>` | `temperature`, `target`, `speed`, `rpm` |
| `fan` | `speed`, `rpm` |

If a configured object doesn't exist on your printer, for example because of a typo or a sensor that was renamed in `printer.cfg`, the service logs a warning and records the other objects.

### Layer information from the slicer

Image capture during a print starts at **layer 1**. Klipper only knows the current layer if your slicer reports it. Add this to your slicer's G-code settings:

- **Start G-code:** `SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]`
- **Layer change G-code:** `SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}`

The exact placeholder names differ between slicers. The example is for PrusaSlicer, OrcaSlicer and SuperSlicer; check your slicer's documentation for others.

Without this, the print is still recorded as a session (job details and sensor data), but images are only taken during the time after the print ends.

### Running on another machine

`127.0.0.1` and `localhost` mean "this machine", so the examples above only work on the printer itself. On another machine, use the printer's address:

- **`ws_uri`:** `ws://<printer-ip>:7125/websocket`.
- **Cameras:** the camera's port in `crowsnest.conf` is often only reachable on the printer itself. Through Mainsail's web server, the snapshot URL is usually `http://<printer-ip>/webcam/?action=snapshot` (`/webcam2/` for the second camera, and so on). Open the URL in a browser on the machine running this service to check it.
- **Moonraker access:** if the connection is refused, add the machine's address or network to `trusted_clients` in the `[authorization]` section of the printer's `moonraker.conf`.

## Running the service

The service is managed by systemd. All commands need `sudo`.

| Task | Command |
|---|---|
| Start | `sudo systemctl start klipper-auto-image` |
| Stop | `sudo systemctl stop klipper-auto-image` |
| Restart (after changing the config) | `sudo systemctl restart klipper-auto-image` |
| See whether it's running, plus the latest log lines | `sudo systemctl status klipper-auto-image` |
| Start automatically at boot | `sudo systemctl enable klipper-auto-image` |
| Don't start at boot | `sudo systemctl disable klipper-auto-image` |

If the program stops for any reason other than `systemctl stop`, systemd starts it again after 5 seconds.

If the config file has a mistake, the program exits at startup with a message such as `Unknown key(s) in cam entry 'nozzle': url` or `printer_object 'extruder' is defined more than once`. systemd keeps restarting it every 5 seconds until the config is fixed. `sudo systemctl status klipper-auto-image` or the log shows the message.

### Logs

- **Log file:** `~/printer_data/logs/klipper-auto-image.log`. Older lines move to `klipper-auto-image.log.x`.
- **systemd's log:** `sudo journalctl -u klipper-auto-image -f` shows new lines as they come in. `--since "10 minutes ago"` shows recent ones.

The service runs with `-v` (info level), so the log shows connections, print starts and ends, the available printer objects, and camera problems. For more detail when debugging, change `-v` to `-d` in `/etc/systemd/system/klipper-auto-image.service`, then run `sudo systemctl daemon-reload` and restart the service.

## Recorded data

Each print gets its own folder in `output_dir`, named after the time the print started:

```
image-data/
└── 20261204-140211/
    ├── metadata.json
    ├── sensor_data.jsonl
    ├── nozzle/
    │   ├── frame_000001_nozzle_20261204T140342.118.jpg
    │   ├── frame_000002_nozzle_20261204T140402.120.jpg
    │   └── ...
    └── bed/
        ├── frame_000001_bed_20261204T140342.118.jpg
        └── ...
```

### Images

One folder per camera. The file name has three parts:
- **The frame number,** counted per print. Images with the same number from different cameras were taken at the same moment.
- **The camera name.**
- **The time the image was taken.**

### `sensor_data.jsonl`

One line per sensor update, in the [JSON Lines](https://jsonlines.org) format. Each line is complete on its own:

```json
{"object": "extruder", "eventtime": 1234.56, "time": "2026-12-04T14:03:42.118+01:00", "values": {"temperature": 214.9, "target": 215.0, "power": 0.42}}
```

| Key | Meaning |
|---|---|
| `object` | The Klipper object the values belong to. |
| `eventtime` | Klipper's internal clock, in seconds. (Not calendar time) |
| `time` | When the value reached this software, as a date and time. |
| `values` | **All** recorded values of the object at that moment, not just the one that changed. |

A line is written every time one of the object's values changes, while images are being taken. Each line is written to disk right away, so a crash or power cut loses at most the last few seconds.

Reading it in Python:

```python
import pandas as pd
df = pd.json_normalize(pd.read_json("sensor_data.jsonl", lines=True).to_dict("records"))
```

### `metadata.json`

The print job as Moonraker's job history records it: file name, start time, slicer information and so on. It's fetched when the print starts. If Moonraker can't provide it yet, the service tries again every 5 seconds.

## Troubleshooting

| Problem | Cause and fix |
|---|---|
| `systemctl status` shows the service restarting every 5 seconds | The config file has a mistake. The message in `systemctl status` or the log says what's wrong. |
| Images only appear after the print ends | Your slicer doesn't report layers. See [Layer information from the slicer](#layer-information-from-the-slicer). |
| `Camera <name> (<url>) failed: ...` in the log | The service can't fetch from that camera. Open the URL in a browser on the machine running the service. If it's another machine than the printer, see [Running on another machine](#running-on-another-machine). |
| `sensor_data.jsonl` is empty or missing objects | No `[[printer_object]]` is configured, or a name doesn't match. Look for `Configured printer object ... is not available` in the log, and compare with the list under `Available printer objects:`. |
| Nothing is recorded and the log shows no connection | The service can't reach Moonraker. Check `ws_uri`. Run with `-d` (see [Logs](#logs)) to see the connection attempts. |
| Recordings disappear after a reboot | `output_dir` isn't set, so the default `/tmp` is used. Set it to a permanent folder. |

## How it works

The program has six parts:

| Part | File | Job |
|---|---|---|
| Moonraker connector | `moonrakerconnector.py` | Keeps the websocket connection to Moonraker open and turns its messages into events. Reconnects after 1, 2, 4 … up to 30 seconds. |
| State machine | `statemachine.py` | Decides when a print session starts and ends, and when to take images. |
| Controller | `controller.py` | Passes events to the state machine and carries out its decisions. |
| Camera manager | `cameramanager.py` | Takes and saves the images. |
| Data capture manager | `datacapturemanager.py` | Writes `sensor_data.jsonl`. |
| Config parser | `parsing_utils.py` | Reads and checks the config file. |

**Subscribing.** Klipper only sends updates for subscribed objects, and every Klipper restart cancels the subscriptions. So each time Klipper becomes ready, the controller asks Moonraker for the available objects, logs them, and subscribes to the configured ones plus `print_stats` (the print's state, file name, duration and layer). After that, Moonraker only sends values that change.

**Deciding.** The state machine receives every event with the time it happened and returns a list of actions. It doesn't touch files, the network or the clock, which makes it easy to test. It is always in one of five phases:

| From | Event | To | Actions |
|---|---|---|---|
| Unknown (just started) | The printer is printing or paused | Printing / Paused | Start a session. Covers starting in the middle of a print. |
| Unknown | The printer is idle | Idle | none |
| Idle | A print starts | Printing | Start a session |
| Printing | Layer 1 or higher is reached | Printing | Start taking images |
| Printing ↔ Paused | The print pauses or resumes | Paused / Printing | none (images continue) |
| Printing / Paused | The print finishes, is cancelled or fails, or Klipper goes down | Post-printing | Start taking images if not already |
| Post-printing | `post_printing_time` has passed | Idle | Stop taking images, end the session |
| Post-printing | A new print starts | Printing | Stop images, end the old session, start a new one |

A session is one print: one folder and everything recorded for it.

**Moonraker disconnects.** Moonraker can restart in the middle of a print, for example during an update, while Klipper keeps printing. So a lost connection keeps the session going for 60 seconds, and the cameras keep taking images. If Moonraker returns in time and the printer is on a different print (the file name changed, or the layer or duration went backwards), the old session is ended and a new one started. If Moonraker is gone for longer, the session is ended. A print still running when Moonraker returns is then not picked up again; recording resumes with the next print.

**Carrying out actions.** The controller takes each event from the connector, or creates a clock tick after one second without events, so time-based decisions also happen when it's quiet. It passes the event to the state machine and carries out the actions in order. If handling an event fails, the error is logged and the loop continues.

**Images.** All cameras are asked at the same time, each with a time limit of 5 seconds (or the interval, if shorter). The first image is taken as soon as capture starts. If a round runs late, missed images are skipped rather than taken back to back. A camera that fails is logged once, and again when it works again.

**Sensor data.** Moonraker only sends values that changed. The data capture manager keeps the latest value of every field and writes the full set on each line.

**Current limitations:**
- Defect detection and the web API (`defectdetection.py`, `webapi.py`) are work in progress and not used by the service.
- There is no disk space check. Failed writes are logged, but nothing stops or cleans up.
- `metadata.json` is the latest entry in Moonraker's job history when the print starts. In rare timing cases this can be the previous print's entry.

## Development

Run the program in the foreground, without the service, with debug logging:

```bash
uv run run.py --config ~/printer_data/config/klipper-auto-image.conf -d
```

Stop the service first (`sudo systemctl stop klipper-auto-image`) if it's running, so the two don't record the same prints.

Run the tests and the linter:

```bash
uv run pytest
uvx ruff check
```

The service runs the code directly from the repository folder. After changing the code, restart the service to use the new code. If you changed the dependencies in `pyproject.toml`, run `uv sync` first:

```bash
uv sync
sudo systemctl restart klipper-auto-image
```

If you changed `resources/klipper-auto-image.service`, run `make install` instead. It keeps your config file.

## Use of LLMs

The first versions of the software was developed without the use of LLMs. The program was made more robust and restructured by consulting LLM chat-tools. This README file was generated using Claude Opus.

## License

Klipper auto image is licensed under the GNU General Public License v3.0. See [LICENSE](LICENSE).
