# Battery Drain

Home Assistant integration for monitoring battery drain and lifetime.

## Current features

- Configurable via the UI (Settings → Devices & Services → Add Integration → **Battery Drain**).
- Takes **one input signal**: a battery-level sensor (`device_class: battery`).
- Creates **one output signal**: a sensor that mirrors the value of the selected input.

## Installation

1. Copy the `custom_components/battery_drain` folder into your Home Assistant `config/custom_components` directory.
2. Restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration** and search for **Battery Drain**.
4. Give the helper a name and pick the battery sensor you want to mirror.

The integration creates a new sensor whose state is a copy of the selected input.

## Project structure

```
custom_components/battery_drain/
├── __init__.py          # Integration setup / teardown
├── config_flow.py       # UI configuration flow (input selection)
├── const.py             # Constants
├── manifest.json        # Integration metadata
├── sensor.py            # Output sensor (mirrors the input)
└── translations/
    └── en.json          # UI strings
```
