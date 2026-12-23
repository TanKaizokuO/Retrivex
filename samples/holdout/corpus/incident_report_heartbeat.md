# Incident report PI-2026-014: banks marked offline after a settings change

**Date of incident:** 14 September 2026
**Severity:** major
**Status:** closed
**Author:** platform on-call engineer

## Summary

A fleet settings change intended to alter how often banks report battery figures was entered into the wrong field and changed the heartbeat interval instead. Forty-six banks began sending a heartbeat only every 900 seconds. The gateway treated them as offline, and the partner API refused new reservations for those sites for a little over two hours. Collections continued normally throughout. No parcel was lost and no personal data was involved.

## Impact

- 46 banks across the Oakmere campus and Saltby harbour areas shown as offline.
- 312 reservation requests from partners refused.
- About 70 parcels taken back to carrier depots and delivered the following day.
- Support received 58 tickets, most from carriers.

## Timeline (local time)

| Time  | Event |
|-------|-------|
| 10:42 | An operations team member runs the settings script against the two areas. All banks accept the change. |
| 10:54 | The first banks cross the offline threshold. |
| 10:58 | The pager fires for a group of banks going offline. |
| 11:10 | On-call engineer suspects the mobile network and contacts the provider. |
| 11:35 | Provider reports no fault. Engineer restarts one gateway instance, with no effect. |
| 12:05 | A second engineer notices that the affected banks are still sending heartbeats, fifteen minutes apart. |
| 12:19 | The settings change from 10:42 is identified. |
| 12:31 | A corrective change restoring the 30 second interval is pushed to all 46 banks. |
| 12:52 | The last bank is confirmed online and reservations resume. |

## Why it happened

The settings script showed field names in a list without units or descriptions, and the battery report field sat directly below the heartbeat field. The value 900 was valid for one and nonsense for the other. The controller's validation accepted any heartbeat interval from 10 to 3600 seconds, a range set during early development and never revisited.

The change was applied to all banks in both areas at once. Nothing in the process asked for a second person.

## Why it took so long to find

The symptom looked exactly like a network outage, and the first hour was spent on that assumption. The fleet dashboard showed the time of each bank's last heartbeat but not the interval it had been told to use. The gateway log recorded the settings change, but the alert did not link to recent changes, so nobody looked there first.

## What went well

Collections were unaffected. The group-offline alert fired within minutes of the first banks dropping. Couriers already holding deposit barcodes were able to drop off, which kept the number of returned parcels down.

## Actions

| # | Action | Owner | State |
|---|--------|-------|-------|
| 1 | Narrow the accepted heartbeat interval in firmware to 15 to 60 seconds | firmware team | done in 4.7.0 |
| 2 | Apply fleet settings changes to at most 5 banks first and wait 15 minutes before the rest | platform team | done |
| 3 | Require a second person to approve any change touching more than 20 banks | operations lead | done |
| 4 | Show units and a description beside every setting in the script | platform team | done |
| 5 | List changes from the previous two hours inside every group alert | platform team | in progress |
| 6 | Add the configured heartbeat interval to the bank page of the fleet dashboard | platform team | done |

## Follow-up with partners

Carriers affected were told what had happened on 16 September. Handling fees for the returns caused by the incident were waived. Recipients whose delivery slipped to the next day received an apology by e-mail; no compensation was offered, as no parcel had been deposited and none was damaged.

## Lessons

A change that every bank accepts is not the same as a change that is safe. Treat settings with the same care as code, and when many things fail at the same moment, ask what changed before asking who else is down.

## Where we were lucky

The change happened on a Monday morning with two engineers available. The same mistake made late on a Friday would have been handled by one person on the pager, and the collection-only behaviour of banks would not have helped carriers on a Saturday delivery round. The value chosen was also small enough that banks did report every quarter of an hour; an interval measured in hours would have hidden the clue that finally solved it.

## Open questions

We have not decided whether the gateway should refuse to send a settings change that would, by its own rules, make a bank look dead. It would have prevented this incident, but it couples the gateway to the meaning of individual settings, which we have so far avoided. The platform team will propose an answer at the December design review.

The platform team will also rehearse the diagnosis in a January exercise, starting from the alert alone, to check that the new list of recent changes is noticed.
