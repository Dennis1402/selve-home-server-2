# Changelog

When a new version reaches `main` and all checks pass, it is published with its text from here. The [releases](https://github.com/Dennis1402/selve-home-server-2/releases) list all older versions.

## 1.4.8

This is only for commeo covers whose position the Home Server does not report, or for which **Estimate positions** is on:

- If the position was unknown and you moved the cover to 50 %, for example, it could show 0 % or 100 % afterwards. Now it shows 50 %.
- Without travel times, the position no longer gets stuck at an old value. It is known whenever the cover has arrived, and unknown after a stop on the way or a movement with the remote control.
- The learning run now starts after you have opened or closed the cover completely in Home Assistant.
- If a cover changed its direction on the way, the position could get stuck. Now it follows the new movement.

Nothing changes for iveo motors.

## 1.4.7

- If the Home Server did not send the name of a commeo device, the integration now asks again later. Before, the device had no name until the next reload.
- Moving a commeo group to a position now ends a learning run of its members. If positions are calculated, those of the members now follow the movement.
- Group names such as "Alle" are no longer turned into unreadable characters.

Nothing changes for iveo motors.
