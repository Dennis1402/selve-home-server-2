# Changelog

The [releases](https://github.com/Dennis1402/selve-home-server-2/releases) list all older versions.

## 1.8.6

- If the Home Server reports a new position for a commeo cover that was not reported as moving, the debug log now shows the values before and after, without the radio address. This helps to find out why some covers are shown as open for a while although they are closed. Nothing else changes.

## 1.8.5

- iveo plugs now take over the last state that the Home Server knows: "open" means on, "closed" means off. So they show a state from the start, and a change in the Home Server appears with the next update. Before, they were unknown until you switched them in Home Assistant. It is still no feedback from the plug itself. Nothing changes for iveo covers.

## 1.8.4

- If the Home Server sends an answer that is not valid JSON, the debug log now shows how it looks: its length, its beginning and the place that is wrong. Names, addresses, numbers and the password are replaced by "x" and "0". Nothing else changes.

## 1.8.3

- If the Home Server does not answer in time, a commeo cover or group now gets its movement or stop once more. Before, the command could be lost, and the cover did not move. If the second attempt fails too, the error message appears up to 10 seconds later than before, or 20 seconds if an update is in between. Commands for iveo, switches, single steps and saving a position are still sent only once.

## 1.8.2

- If a commeo cover or group has just started, it no longer shows its old state again for a moment. The Home Server can accept a command and still report the old state right afterwards. After a stop, this can still happen if the reported position has changed in the meantime. For iveo, nothing changes.

## 1.8.1

- If the Home Server does not answer a command in time, the command may still have reached the motor. A connection that could not be built in time does not count, because then nothing was sent. An iveo cover that was sent to a position such as 50 % is then stopped, and its position is unknown until the next full run. Before, it could go on to its end.
- After a slow or missing answer, the integration asks less often for half a minute, even if the next answer is fast. Before, one fast answer was enough to ask every 2 seconds again.
- If the Home Server does not answer for a moment, the integration checks again that it is the same server. Before, another server at the same address could be used for up to five minutes. An answer that does not contain the known address of the server is not taken as another server.
- If a cover of an iveo group is disabled, the group still shows the position after the group has moved. Before, the old position of that cover stayed.
- An iveo switch keeps its last state after a restart, even if it was unavailable when Home Assistant saved it.
- If the ports for change notices are busy at the start, the integration opens them again by itself. Before, only a reload helped.
- The tests now also cover the option that turns the state of commeo switches around, and a command that the server rejects because of the password.

## 1.8.0

- The buttons **Save as position 1** and **Save as position 2** are now enabled from the start for all covers. Before, they were disabled at first for commeo. If your commeo covers were added with an older version, their buttons stay as they are, so enable them once on the device page.
- If Home Assistant ends or restarts while an iveo cover is on its way to a position such as 50 %, the cover is now stopped at once, and its position is still known afterwards. Before, it went on to its end. This also applies to groups, and to a command that is just being sent. If an automation or a script has sent that command, the position can be unknown afterwards. A command to such a position that still waits is no longer sent.
- The same now applies if you reload or turn off the integration at the very moment when such a command is sent. Before, the cover could still go on to its end.
- The start is faster if you have many commeo devices, because motors and sensors that are already known no longer wait for their names. If you rename a commeo device on the Home Server and reload the integration, the new name now appears within a minute or so.
- A commeo group and its covers now show at once that they move or stop. Before, this took until the next update.
- If you change the entity ID of an iveo cover while it moves, it still stops at its position.
- If the network ports for change notices are lost, the integration now opens them again by itself. It first tries this with growing pauses, and later every 15 minutes. Before, only a reload helped. The regular updates went on all the time.
- Error messages now name a command as you know it, such as "Go to position 1", and are completely translated.
- commeo switching actuators are now shown as switches. Before, some of them were shown as outlets, like plugs.
- An iveo device or a commeo motor of an unknown type is now called "Motor" instead of "Drive", as in the rest of the integration. In German, the texts now say "Antrieb" for all kinds of covers.
- The last position and travel times are no longer lost or replaced by older ones if you reload the integration right after a movement, and a deleted integration leaves no file behind.
- After a reload, an update that was still on its way can no longer bring back old names of the Home Server, its groups or its devices.
- The password is now also removed from error messages if the Home Server repeats it with further kinds of escaped characters.

## 1.7.1

This version is about security and stability:

- If Home Assistant sees the Home Server at a new IP address, it now first asks there, without the password, if it really is your server. Before, a forged message in your network could have sent the password to another device. If your server does not identify itself without the password, enter the new address with **Reconfigure**.
- If you reload or turn off the integration while an iveo cover is on its way to a position such as 50 %, the cover is now stopped at once. Before, it went on to its end. Its position is unknown until you open or close it completely once.
- If such a reload or a cancelled script interrupts a command for a cover with travel times, its position is now unknown. Before, a wrong position could be shown.
- The password is now also removed from error messages if the Home Server repeats it in an unusual form. An unexpected error during the setup no longer writes it to the log.
- The diagnostics file now also hides all device data that the integration does not know. You can now download it even if the Home Server has never answered.
- Travel times and saved positions are no longer lost or replaced by older ones if a script is cancelled or the integration is reloaded while they are being written.
- If a script is cancelled while it saves a position, the devices no longer become unavailable for a moment.
- Damaged or senseless answers of the Home Server, such as endless device lists, invalid addresses or huge numbers, no longer disturb Home Assistant or the other devices.
- A learning run that ends just after the longest possible time is no longer lost after a restart.
- If a device is removed from the Home Server, the integration no longer keeps temporary data about it. Its travel times and saved positions stay, in case it comes back.

## 1.7.0

- iveo groups now have a position slider, as soon as the travel times of all their covers are known. Each cover is started and stopped on its own, so they do not move at exactly the same time.
- An iveo group now also shows the movement and the position while only one of its covers moves.
- The new action **Clear saved position** deletes position 1 or 2 that Home Assistant has saved for a cover. Before, you could only change it.
- Since version 1.6.0, the travel times of commeo covers are hidden if **Estimate positions** is off. If you have such covers, a message under **Settings > Repairs** now names them and says what to do. The saved values are still there.
- The sensors for positions 1 and 2 of commeo covers are now disabled at first, like the buttons that save these positions. If you already have these sensors, nothing changes for you.
- If a travel time or a saved position cannot be written, for example because the disk is full, an error message now appears and the old value stays. Before, the new value was shown, but was lost after a restart.
- Pressing **Start learning run** or **End reached** twice no longer leads to a wrong travel time. Turning the slats now ends a learning run.
- A commeo cover no longer saves a position while a movement for it is still waiting to be sent.
- Switches and buttons no longer wait for those of other devices. If you switch something on and off quickly, only the last command counts.
- If you send a command while the state is being fetched, the old state is no longer shown again for a moment.
- If you delete a device and teach it in again, it now comes back without a reload.
- If you disable a cover, its buttons and groups now notice it at once.
- The diagnostics file now also says if a position is reported or calculated.

## 1.6.0

- The device page now shows where **Go to position 1** and **Go to position 2** move an iveo cover with travel times. You can also enter or change the value there, without moving the cover.
- If no position is saved for such a cover, its button is now unavailable. Before, the cover moved to the position that is set in the motor, and its position was unknown afterwards. Without travel times, the button still does that.
- commeo covers have new sensors for positions 1 and 2. They show what was last saved with Home Assistant. Positions that were saved before, or with a hand-held transmitter, are unknown.
- Positions can now only be saved while the cover stands still. For commeo, the integration asks for the current state first, so the right position is shown even after a movement with a hand-held transmitter.
- commeo covers now only have travel times and the learning run if **Estimate positions** is on. Before, they could also appear if the Home Server did not report a position for a moment. If yours never reports one, turn on this option.
- Travel times and saved positions are now stored at once. If the stored file is damaged, the integration still starts and only ignores the invalid values.
- The buttons for positions and the learning run are now ready right after the start. Before, they could be unavailable until the next update.
- The device page of the Home Server now has a link to its address.
- The diagnostics file now also contains the saved positions.
- Some sensors have new icons, and measured values are shown without needless decimals. In German, plugs are now called "Zwischenstecker" everywhere.

## 1.5.5

- iveo covers now stop more exactly at positions such as 50 %. Before, the time that the Home Server took to answer was added to the movement. With an answer after 0.2 seconds and a travel time of 18 seconds, that was about 1 %, so 49 % was shown instead of 50 %.
- If the Home Server reports no devices at all for a moment, for example after a restart, the last state now stays for up to 60 seconds, like after other failed updates.
- A rejected movement of a commeo cover or group is now also repeated if you switch the automatic mode in the meantime. Before, it was given up with an error.

## 1.5.4

- iveo plugs keep their last state after a restart of Home Assistant or a reload. Before, it was unknown.
- A group of iveo plugs and its members now show the same state.
- If a planned stop of an iveo cover comes closer during an update, the rest of the update now waits for it. Before, only the start of an update did, so a stop could be late.
- If you turn off **Estimate positions** or **Import groups**, the entities and groups that are no longer needed are now removed. Before, they stayed behind as unavailable.
- A saved password can now be removed with **Reconfigure**.
- If a commeo command is rejected and you send a newer one before it is repeated, the message now says that it was replaced.
- The device page of the Home Server now shows a new name or firmware within five minutes, without a reload. The firmware of a commeo device is now also shown if it arrives late.
- A commeo group of shutters and awnings now shows the right position and state if positions are calculated.

## 1.5.3

- The icon no longer has a chimney, and its signal symbol is dark gray.

## 1.5.2

- New, livelier icon. Nothing else has changed.

## 1.5.1

- Stop for a group is no longer lost if a command for one of its covers follows right away. In 1.5.0, the other covers of the group could go on moving.
- If you move a group and one of its covers at the same moment, both commands are now sent: the group moves, and then the cover goes to its own position. In 1.5.0, the group did not move at all. If you stop one of its covers while the group command is still waiting, the group still does not move.
- An action for a group and its covers together, such as closing a whole area, no longer fails with the message that a command was replaced. The same applies if you send the same command twice.
- The calculated position of iveo covers is now right if you choose a new position while the cover is moving. Before, it could be wrong by several percent until the next full run, because the cover moves on while the command waits. If the cover has already passed the new position by then, it stops at once.
- An iveo cover now also stops if you choose exactly the position that it is passing at that moment. Before, it moved on to its end.
- After several commands in a row, the state is no longer fetched less often only because the query had to wait for them.

## 1.5.0

- Stop now goes first. It no longer waits behind other commands and queries that are still in the queue.
- If you stop a cover or move it again while an older command for it is still waiting, the older one is no longer sent. The action that sent it then reports that it was replaced. This also applies to a group if the new command is for one of its covers.
- iveo covers stop more accurately at positions such as 50 %, because the regular query no longer gets in the way of the planned stop. If the stop is late anyway, the position now shows how far the cover has really moved.
- The model on the device page is now in English, such as "commeo Roller shutter". Devices without a name of their own get one in the language of Home Assistant, so in German they are still called "commeo Rollladen 01", for example.

## 1.4.10

- If you moved an iveo cover again at the moment of its planned stop, the calculated position could be wrong afterwards. Now it follows the new movement.
- If a command fails, the integration now asks for the state right away, because the motor may have moved anyway.
- If you rename a group on the Home Server, Home Assistant now shows the new name without a reload.
- Travel times below 3 seconds are now refused. 0 still turns the calculation off.
- The diagnostics file now also contains the current polling interval, whether the Home Server is busy, and the number of failed requests.

## 1.4.9

This is mostly for commeo covers whose position is calculated:

- If a command fails, a learning run and the expected position now stay as they were, because the cover is still on its old way.
- A learning run now ends if the cover is moved with the remote control. It goes on if a busy Home Server reports its start late.
- After a learning run, the position no longer changes by itself.

This is for commeo devices and groups:

- If the name of a device arrives late, it is now always taken over, and earlier failures no longer count.
- More plain group names, such as "Side", are no longer turned into unreadable characters.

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
