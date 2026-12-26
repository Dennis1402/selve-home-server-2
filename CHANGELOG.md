# Changelog

When a new version reaches `main` and all checks pass, it is published with its text from here. The [releases](https://github.com/Dennis1402/selve-home-server-2/releases) list all older versions.

## 1.4.7

- If the Home Server did not send the name of a commeo device, the integration now asks again later. Before, the device had no name until the next reload.
- Moving a commeo group to a position now ends a learning run of its members. If positions are calculated, those of the members now follow the movement.
- Group names such as "Alle" are no longer turned into unreadable characters.

Nothing changes for iveo motors.
