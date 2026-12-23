# Pellwick locker bank hardware reference

This reference describes the physical parts of a Pellwick locker bank: the cabinet, the compartments, the electronics inside the controller column and the limits within which the equipment is expected to work. Installers, field technicians and second-line support use it. It does not cover how to site or anchor a bank, which is in the installation guide.

## Layout of a bank

A locker bank is made of one controller column and, optionally, a number of add-on columns bolted to either side of it. The controller column carries the touch screen, the barcode scanner, the camera and the controller board. Add-on columns contain only compartments, latches, sensors and a small breakout board. One controller column can drive at most six add-on columns. A bank with more demand than that is split into two banks, each with its own controller and its own entry in the fleet list.

Columns are 2 metres tall. An empty add-on column weighs 85 kg and the controller column weighs 97 kg, so neither should be moved by one person.

## Compartment sizes

Every compartment is one of four sizes. Internal dimensions are given as height by width by depth.

| Size | Internal dimensions | Maximum load | Typical use |
|------|---------------------|--------------|-------------|
| S    | 9 x 38 x 60 cm      | 5 kg         | letters, books, phone accessories |
| M    | 19 x 38 x 60 cm     | 12 kg        | shoe boxes, small appliances |
| L    | 39 x 38 x 60 cm     | 20 kg        | clothing bundles, medium cartons |
| XL   | 60 x 45 x 60 cm     | 30 kg        | bulky cartons, small furniture parts |

XL compartments only fit in the wider add-on columns, so a bank that consists of a controller column alone has none. The floor of each compartment is a removable steel tray. A tray that has been bent by overloading should be replaced rather than straightened, because a bowed tray can press against the door and stop the latch from releasing.

## Latches and sensors

Each door is held by a solenoid latch that runs at 12 V. To open a door the controller energises the solenoid for 400 milliseconds, and a spring then pushes the door out by about a centimetre so that the person at the bank can see which one has opened. The latch is not powered while the door is closed. A door therefore stays locked when the bank loses power.

A reed switch in the door frame reports whether the door is open or closed. If the switch still reads closed two seconds after a release pulse, the controller sends a second pulse. If the second pulse also fails, the compartment is marked as faulted and no further parcels are assigned to it until a technician or a support agent clears the flag.

L and XL compartments also have an infrared occupancy sensor mounted in the rear wall. It tells the controller whether something is still inside after a collection. S and M compartments have no occupancy sensor, which is why a parcel left behind in a small compartment is usually discovered by the next courier.

## Controller board

The current controller board is the PW-C4. Banks installed before 2025 may still run the older PW-C3. The two boards accept the same breakout boards and latch wiring, but the PW-C4 has a second network port, more storage for offline events and a different backup battery. A PW-C3 cannot be upgraded in place; the whole board is exchanged.

Four status lights on the board can be seen once the service panel is removed:

- Green, steady: the board is connected to the Pellwick device gateway.
- Amber, slow blink: the board is running in offline mode.
- Red, fast blink: at least one latch fault is recorded.
- Blue, steady: a technician has put the board into service mode.

## Power and backup

A bank takes a 230 V mains feed into a sealed power enclosure at the bottom of the controller column. Power draw is about 25 W when idle and peaks near 90 W while the heater is running. The enclosure supplies 12 V to the board and latches.

If mains power fails, a backup battery inside the enclosure takes over. On PW-C4 banks this is a lithium iron phosphate pack that keeps the bank working for about eight hours of normal use. PW-C3 banks use a sealed lead-acid battery with a shorter life of roughly five hours. Both types are replaced every three years, or sooner if the fleet dashboard reports that a runtime test fell below half of the rated figure. The controller runs that test automatically on the first Sunday of each month.

## Connectivity

The board has a cellular modem with a slot for one SIM card. Where the site host can offer a wired Ethernet drop, the wired link is used first and the modem stays in reserve. Short-range Bluetooth is available only to the technician service app and only while the board is in service mode.

## Environmental limits

The cabinet is rated for ambient temperatures from minus 20 to 45 degrees Celsius. A heater pad in the controller column switches on below minus 5 degrees to keep the screen and battery usable, and a fan starts above 35 degrees. The cabinet may be installed outdoors, but a canopy is strongly advised because direct afternoon sun can push the internal temperature well above the air temperature.

## Manual release

Every compartment has a release cable that runs to a row of loops behind the service panel. Pulling a loop opens that door without power. The service panel is locked with the K7 T-handle key, which is signed out to technicians from the key register and is never left at a site.
