# Bank-to-gateway protocol

This note specifies how a locker bank controller talks to the Pellwick device gateway. It is written for people who maintain either end of the link. Partners never use this protocol; they use the partner API.

## Transport and sessions

The controller opens one long-lived TLS connection to the gateway and keeps it open. Messages in both directions are single JSON objects, one per frame. The gateway authenticates a bank by the client certificate that was written to the board at commissioning, and it closes any second connection that presents a certificate already in use.

The first frame a controller sends is `hello`. It carries the bank identifier, the board model, the firmware version and the sequence number of the last event the controller believes the gateway has stored. The gateway replies with `welcome`, which contains its own record of that sequence number so that the two sides can agree on where to resume.

## Message types

| Type              | Direction          | Purpose |
|-------------------|--------------------|---------|
| hello             | bank to gateway    | start or resume a session |
| welcome           | gateway to bank    | confirm the session and resume point |
| heartbeat         | bank to gateway    | prove liveness and report health figures |
| open_compartment  | gateway to bank    | release one door |
| door_event        | bank to gateway    | a door opened or closed |
| fault             | bank to gateway    | latch, sensor, battery or clock problem |
| config_push       | gateway to bank    | change settings |
| ack               | both               | confirm receipt of a command or event |

## Heartbeats

A healthy controller sends a heartbeat every 30 seconds. The heartbeat includes mains status, battery charge, cabinet temperature, signal strength and the number of events waiting to be uploaded. The gateway does not reply to heartbeats.

When three expected heartbeats in a row are missing, which is 90 seconds of silence, the bank is marked degraded. Degraded banks still accept reservations. After ten minutes of silence the bank is marked offline, new reservations for it are refused and an alert is raised for the operations team.

## Commands

Every command from the gateway has a `command_id`. The controller must answer with an `ack` within five seconds, saying whether it accepted the command. If no acknowledgement arrives, the gateway resends the same command with the same identifier, up to two more times, and then reports failure to whichever service asked for it.

Opening a door is safe to repeat because of this identifier. The controller remembers command identifiers for 24 hours and, when it sees one again, returns the earlier result without energising the latch. This stops a delayed duplicate from opening a compartment after the parcel has already been collected and the space refilled.

A command also has a `not_after` time. A controller that receives a command later than that, for example after a stalled connection recovers, discards it and replies with a rejection whose reason is `stale`.

## Events and ordering

Door events and faults are numbered with a sequence that increases by one for each event and survives restarts. The gateway acknowledges the highest sequence number it has written to disk, not each event separately. The controller may delete events at or below that number. Events received twice are recognised by their sequence number and dropped, so resending after an uncertain failure does no harm.

## Offline mode

A controller enters offline mode when it has had no connection to the gateway for 60 seconds. In offline mode the bank keeps serving collections: it checks pickup codes against the hashed copies it downloaded while connected. It does not accept new deposits, because it cannot confirm a reservation or send the recipient a code. Offline collections continue for up to 72 hours after the last contact. Beyond that the cached codes are considered too old and the screen asks the recipient to contact support.

Events created offline are stored on the board. A PW-C4 holds up to 5,000 events and a PW-C3 holds 500. When the store is full the oldest heartbeat summaries are discarded first; door events are never discarded, and the bank stops accepting collections instead.

## Reconnecting

After a dropped connection the controller waits one second before the first retry and doubles the wait after each failure, up to a ceiling of 60 seconds. Each wait has random jitter of up to 20 percent added, so that a few hundred banks do not return at the same instant after a gateway restart. Once `welcome` is received, stored events are replayed in their original order before any new command is processed.

## Time

Pickup code expiry and command deadlines depend on the board clock. The controller synchronises its clock from the gateway every six hours. If the measured difference exceeds 120 seconds, it sends a `fault` with the code `clock_drift` in addition to correcting itself.

## Configuration pushes

A `config_push` carries only the settings that change. The controller validates the whole message before applying any of it and replies with the list of accepted keys. If one value is out of range the entire push is rejected and the previous settings stay in force. Changes to network settings are applied tentatively: unless the controller manages to reconnect within five minutes, it reverts to the last configuration that worked.
