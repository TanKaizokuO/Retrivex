# Release notes: bank firmware and support console

Newest first. Firmware goes out to roughly a tenth of the fleet each day, so a given bank may receive a release up to two weeks after its date here. Console releases reach all agents at once.

## Firmware 4.8.0 (15 December 2026)

- Any amount owed now appears on its own screen before the payment terminal wakes, so that nobody discovers a fee only after putting their card away.
- Added a high-contrast theme, selected with a long press on the globe symbol.
- The monthly battery runtime test is skipped when the cabinet is colder than minus 10 degrees, where results were misleading.
- The 4.8 series is the last to support the PW-C3 board. It will receive security fixes until the end of 2027.

## Console 2026.11 (24 November 2026)

- Mobile numbers and e-mail addresses are partly hidden until a ticket is opened for the parcel.
- New filter on the ticket queue for parcels due to be returned within 24 hours.
- Goodwill credit above the agent's limit can now be sent to a Senior Agent for approval without retyping the case.
- Fixed: the export of door history cut off entries after midnight.

## Firmware 4.7.1 (18 November 2026)

- Fixed: on PW-C4 boards a second release pulse could be sent although the door was already open, which made an audible double click and worried recipients.
- Idle power draw reduced by about 3 W by dimming the screen after 40 seconds without a touch.
- Fixed: the Polish keypad layout swapped two keys on the parcel reference screen.

## Firmware 4.7.0 (6 October 2026)

- The controller now rejects a heartbeat interval outside 15 to 60 seconds. This follows incident PI-2026-014.
- A settings change can be marked as trial, in which case the bank reverts it after 30 minutes unless the change is confirmed.
- The "Compartment empty" button stays on screen until the door is closed, not just for ten seconds.
- Banks report their signal strength as a daily minimum as well as the current figure.

## Console 2026.08 (19 August 2026)

- Restart screen is available to Support Agents; it was limited to technicians before.
- Reason codes must now be chosen before the remote open button becomes active.
- Ticket search accepts the last four digits of a mobile number combined with a site name.

## Firmware 4.6.1 (30 June 2026)

- Fixed: the scanner failed to read barcodes from phones with a cracked screen protector at low brightness.
- Fixed: after the spring clock change some banks showed collection deadlines one hour early on screen. The stored deadlines were always correct.
- The chime for a door left open is louder at sites that are flagged as noisy.

## Firmware 4.6.0 (12 May 2026)

- Added Urdu as a screen language.
- New service-mode page that lists every compartment with its latch cycle count, to help plan replacements. Latches are rated for 200,000 cycles.
- Deposits now ask the courier to confirm the compartment size if the sensor suggests the parcel fills an L door only marginally.
- Removed the old receipt-printer driver; no bank has had a printer since 2024.

## Known problems

Compartments on the lowest row can report a false "door open" for a few seconds after heavy rain at uncovered sites. A firmware change is planned. Until then, fit a canopy or ask for the bank to be moved.

On some older phones the step-free setting in the recipient account does not save unless the page is reloaded once after changing it.

## Console 2026.05 (20 May 2026)

- Door history can be filtered by compartment number as well as by parcel.
- Agents see a warning banner when the bank on the open ticket has been offline at any point in the last day.
- The sandbox and live environments now have visibly different header colours, after two agents tested remote open on a real bank by mistake.

## Firmware 4.5.2 (17 March 2026)

- Fixed: the fan could run continuously after the temperature sensor was briefly disconnected.
- Added a confirmation step before the technician app clears all latch fault flags at once.
- The bank now keeps the last 20 camera clips locally while offline and uploads them on reconnection.

## Upgrading notes

A bank must be on 4.5 or later before it can take 4.7.0 or anything newer. Banks that have been switched off for a long time are upgraded in two steps, which adds about fifteen minutes to the visit. Do not remove power while the amber and blue lights are both lit: the board is writing firmware and an interrupted write means exchanging it.

## Console 2026.02 (10 February 2026)

- First release of the partner tab, which lets agents see the status of a carrier's webhook endpoint without asking engineering.
- Ticket notes are saved as you type.
- Removed the old "force return" button, which bypassed the courier's return barcode.

A release that is pulled after shipping is listed here with the reason, not deleted, so that the history of any single bank can always be explained.
Questions about a particular release go to the platform team's queue, with the bank identifier if the question concerns one bank.
