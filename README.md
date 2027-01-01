# SELVE Home Server 2 for Home Assistant

<img src="custom_components/selve_home_server/brand/icon.png" alt="Icon of the integration" width="96">

English | [Deutsch](README.de.md)

Connects the SELVE Home Server 2 to Home Assistant over the local network, without cloud and without MQTT. It is based on [SELVE's API documentation](https://www.selve.de/service-downloads/software/).

> **Beta:** iveo is in use with a real Home Server (firmware 1.13.6). A user has confirmed commeo roller shutters and their groups with firmware 1.14.1. All other commeo devices have only been tested against a simulation that follows SELVE's documentation. Feedback is welcome.

This is a private project and not an official product of SELVE.

Requires Home Assistant 2026.8 or newer.

## Installation

### Through the Marketplace (Home Assistant 2026.11 or newer)

[![Open in Home Assistant](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Dennis1402&repository=selve-home-server-2&category=integration)

1. Click the button and add the repository.
2. Install **SELVE Home Server 2** and restart Home Assistant.

Before Home Assistant 2026.11, add the repository in HACS as a custom repository of the type "Integration".

### By hand

Copy the folder `custom_components/selve_home_server` to `/config/custom_components/` and restart Home Assistant.

### Setup

1. Go to **Settings > Devices & services > Add integration** and choose **SELVE Home Server 2**.
2. Choose the server that was found, or enter its IP address. The password is the server password from the SELVE Home app. Leave it empty if none is set.

## What is recognized

| Device | In Home Assistant |
| --- | --- |
| commeo roller shutter, folding shutter, window | Cover with position |
| commeo blind | Blind with position, slats in steps |
| commeo awning | Awning, "open" means extended |
| commeo plug | Outlet |
| commeo switching actuator (light, heating, cooling, switch) | Switch |
| commeo sensor | Temperature, wind, brightness, sun, rain, battery; only values that exist |
| iveo device | Cover without feedback, can be changed to a plug |
| Groups | Covers or switches of their own |

The names of commeo devices and groups come from the Home Server. New devices appear by themselves. If you rename a group or the Home Server, Home Assistant takes over the name by itself. After you rename a commeo device, reload the integration. The new name then appears within a minute or so.

Every commeo motor has messages for radio connection, obstacle and overload, buttons for positions 1 and 2, and the automatic mode. Entities that are rarely needed are disabled at first.

## iveo: motor or plug

The Home Server does not tell what an iveo device is, so each one appears as a motor at first. For a plug, open the device page and set **Device type** under **Configuration** to "Plug or switch". The integration then reloads.

iveo plugs do not report their state themselves. What you see is the last state that the Home Server knows, or the last command from Home Assistant. If a plug is switched in a way that the Home Server does not notice, the state is right again after the next command.

The server does not provide names of iveo devices either. Rename them with the pencil on the device page.

## Covers without position

iveo motors do not report a position. The integration can calculate it from the travel time and stop the motor at the right moment. For this, it needs **Opening time** and **Closing time** of each cover. Measure them with a learning run, or enter them on the device page. The position slider appears afterwards. 0 turns the calculation off again.

An iveo group gets a position slider as well, as soon as the travel times of all its covers are known. Each cover is then started and stopped on its own, so they do not move at exactly the same time.

### Learning run

With it, you measure the travel times yourself. You have to be able to see the cover.

1. Open or close the cover completely in Home Assistant. You can start at either end.
2. Press **Start learning run** on the device page under **Configuration**. The cover moves to the other end.
3. Press **End reached** as soon as it is at the other end. **Opening time** or **Closing time** is saved, depending on the direction.
4. Repeat steps 2 and 3. Now the cover moves back, and the other time is saved.

Stop, or any other command, ends the learning run without saving. A fully automatic measurement is not possible with iveo, because the motors do not report when they arrive.

If the position is wrong, open or close the cover completely once.

If the server reports no usable position for commeo either, turn on **Estimate positions** in the options. If travel times are already saved for a commeo cover but the option is off, a message under **Settings > Repairs** tells you. You can ignore this message if the server reports the right positions.

With iveo, the Home Server does not notice when a hand-held transmitter is used. The calculated position is right again after the next full run.

### Positions 1 and 2

Once the travel times are known, Home Assistant remembers two positions of its own for each iveo cover:

1. Move the cover to where you want it.
2. Press **Save as position 1** on the device page.
3. From now on, **Go to position 1** moves it there.

Under **Configuration**, **Position 1** shows where the button goes. You can also enter or change the value there without moving the cover. To delete it again, use the action **Clear saved position** (`selve_home_server.clear_saved_position`) under **Developer tools > Actions** or in an automation, and choose the entity **Position 1** or **Position 2** as its target. As long as nothing is saved, **Go to position 1** is unavailable.

These positions only exist in Home Assistant, not for hand-held transmitters. Without travel times, the buttons use the intermediate and ventilation positions in the motor instead, both to save and to go there. iveo does not report where the cover stops.

commeo motors save the positions themselves, and hand-held transmitters use them too. The Home Server does not tell if or where one is saved, so the buttons always stay available there. The sensors **Position 1** and **Position 2** show what was last saved with Home Assistant, or else "Unknown". These sensors are disabled at first. To use them, enable them on the device page. The buttons **Save as position 1** and **Save as position 2** are always there. If you save another position with a hand-held transmitter afterwards, Home Assistant does not notice. With **Estimate positions** and travel times, a commeo cover works like an iveo cover here.

If the position is reported or calculated, saving only works while the cover stands still and its position is known. Otherwise, an error message appears, and the old position stays.

## Options

| Option | Effect |
| --- | --- |
| Update interval | 5 to 300 seconds, 15 by default. While something moves, the state is fetched every 2 seconds, or every 10 seconds if the server answers slowly. |
| Import groups | Shows SELVE groups as devices of their own. |
| Estimate positions | Only for commeo: uses the travel time instead of the reported position. |
| Invert position | If 0% and 100% are the wrong way round. |
| Invert switch state | If commeo plugs show "on" instead of "off". |

## Known limitations

- The API does not describe Homematic IP devices on the Home Server. They are skipped.
- The network search and change notices over UDP (ports 1901 and 1902) are not part of SELVE's documentation. If they do not work, the IP address and polling are enough. If the ports are busy at the start, the integration tries them again by itself.
- If the Home Server does not answer, the devices keep their last state for 60 seconds, and a command that cannot be sent causes an error. After that, the devices are unavailable, and the integration asks less and less often, at most every 60 seconds. They can take that long to come back.
- With many moving motors, the Home Server can be busy and reject commands. The integration sends a rejected commeo command once more after 2 seconds, except for single steps. If the server does not answer in time, a commeo cover or group gets its movement or stop once more.

## Security

- **Password:** The API of the Home Server has no encryption. The password travels as plain text with every request, and anyone who can read the traffic in your network can read it. The integration cannot change that. Use a password that you use nowhere else.
- **Network:** Do not make the Home Server reachable from the internet, for example with a port forwarding. If you have a separate network for smart home devices, it belongs there, together with a rule that lets Home Assistant reach it.
- **Storage:** Like every integration, this one keeps the password in the configuration of Home Assistant, and so in its backups. Encrypt your backups.
- **UDP:** Home Assistant listens on ports 1901 and 1902 for change notices. A notice only causes an earlier update, and only a limited number of them count.
- The integration writes neither the password nor radio addresses to the log or to diagnostics. There are no connections to a cloud and no telemetry.

## Troubleshooting

- **A device is missing or recognized wrongly:** Go to **Devices & services > SELVE Home Server 2 > Download diagnostics** and attach the file to an [issue](https://github.com/Dennis1402/selve-home-server-2/issues). It contains the raw data of all devices. Password, network data and group names are redacted, and numbers replace the radio addresses. Home Assistant itself adds general information, such as its version, the time zone and the list of your custom integrations.
- **New IP address:** The integration takes it over as soon as Home Assistant sees it through DHCP, the old address no longer answers, and the server identifies itself at the new one without the password. Otherwise, use **Reconfigure**.
- **Password changed or removed:** If the Home Server rejects the saved password, Home Assistant asks for the new one. If it no longer needs one, remove it with **Reconfigure**.

## Removal

Delete the entry under **Devices & services** and remove the integration in the Marketplace, or delete the folder `custom_components/selve_home_server`. Then restart Home Assistant.

## Development

The tests run against a simulated Home Server (`tests/gateway.py`) that follows SELVE's documentation.

| Command | What it does | Needs |
| --- | --- | --- |
| `python -m pytest` | Parser, addresses and UDP | `homeassistant` |
| `python -m pytest` | Also all devices, positions and failures inside Home Assistant (`tests/ha`) | `pytest-homeassistant-custom-component` |
| `python -m tests.smoke` | Starts a complete Home Assistant with the integration | `homeassistant` in a virtual environment |

GitHub runs all of them on every push and pull request, together with hassfest, Ruff, mypy, Bandit and pip-audit.

## License

[MIT](LICENSE)
