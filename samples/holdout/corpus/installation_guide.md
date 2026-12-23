# Installation and commissioning guide

This guide takes a new locker bank from a signed site agreement to the moment it accepts its first parcel. It assumes two installers, a host contact on site and access to the technician service app.

## Before the visit: site survey

The survey is done at least two weeks before delivery and records four things.

**Ground.** The bank needs a concrete floor, or paving slabs at least 10 cm thick on a compacted base. Timber decking and raised access floors are not accepted. The surface must be level to within 5 mm over any 2 metre length; larger differences are corrected with a steel plinth rather than with stacked shims.

**Space.** Leave 100 cm of clear space in front of the doors so that a wheelchair user can turn and an XL door can swing fully open. Add 5 cm behind the cabinet for drainage and air flow. A bank must never narrow an emergency exit route.

**Power.** Ask the host for a dedicated 10 A circuit protected by a 30 mA residual current device. Sharing a circuit with vending machines or floor polishers has caused repeated restarts in the past and is not permitted.

**Signal.** Measure cellular signal at the height of the controller column with the doors of nearby plant rooms closed. A reading weaker than minus 105 dBm RSRP means an external antenna must be ordered with the bank, unless the host can provide a wired Ethernet drop.

The surveyor also photographs the delivery route. Lifts need a door opening of at least 90 cm and a rated load of 400 kg or more, since two columns travel together on the trolley.

## Delivery and positioning

Unpack columns where they will stand. Move each one upright on the column trolley with one installer steering and one steadying; do not walk a column across the floor on its corners, which twists the frame and makes doors bind later.

Start with the controller column. Set it in its marked position, check it for plumb on two faces and only then place the add-on columns beside it. Join neighbouring columns with the six M8 bolts supplied, working from the bottom upward.

## Anchoring

Each column is fixed to the floor with four M10 expansion anchors through the holes in its base frame. Torque them to 40 Nm. Where the host forbids drilling, a ballast plinth may be used instead, but only indoors and only after written approval from the operations lead. An unanchored column must never be left standing overnight.

## Wiring the columns

Run the ribbon cable from each add-on column to the next through the side grommets. Set the column address on each breakout board with its DIP switches, numbering outward from the controller: 1 to 3 on the left, 4 to 6 on the right. Two boards with the same address will open two doors on a single command, so check the addresses before closing the panels.

Connect the mains feed last, inside the power enclosure, with the circuit isolated at the host's distribution board. Fit the backup battery and connect its lead only after mains power is live and the enclosure indicator shows charging.

## Commissioning

1. Remove the service panel and hold the service button for three seconds. The blue light shows that the board is in service mode.
2. Pair the technician service app over Bluetooth and scan the bank label inside the panel.
3. Choose **Commission**. The app requests a client certificate from the gateway and writes it to the board.
4. Confirm the column map shown on screen against the physical layout.
5. Run the door cycle test, which opens every compartment three times. Any door that fails once is investigated; do not repeat the test until it passes by chance.
6. Pull the mains isolator and confirm that the screen stays on and that the fleet dashboard reports battery operation.
7. Restore power, make one test deposit and one test collection with the training account.
8. Leave service mode and refit the panel.

A bank that skips the door cycle test cannot be set to live: the dashboard keeps it in the `pending` state until a passing result has been uploaded.

## Handover

Walk the host contact through how a recipient collects a parcel, show them the support telephone number printed on the screen frame and give them the site sheet. The host signs the handover form in the app. Hosts receive no keys and no override codes. The operations lead reviews the photographs and test results and switches the bank to live, normally on the next working day.

## Common installation mistakes

Most repeat visits come from a short list of causes: a column left a few millimetres out of plumb so that its upper doors drift open or rub; duplicate column addresses; an antenna cable trapped behind the rear panel; and a battery left unplugged after the power-cut test. Check all four before leaving the site.

## Outdoor sites

Outdoor banks need a canopy that extends at least 60 cm beyond the doors, so that a recipient can stand out of the rain while typing a code. Fit the drip strip along the top of every column before anchoring, because it cannot be slid in once the canopy is up. Seal the cable entry under the power enclosure with the gland supplied, and leave a small loop in the cable below it so that water runs off instead of following the wire inside.
