# Checkpoint 4.4 consumer recovery verification

The live run used a disposable PostgreSQL database and two one-partition topics on the local Kafka broker. The business database and the retained order and demo topics were outside the experiment. The same worker implementations used in normal operation ran with isolated group IDs.

## Procedure

1. Publish a placement at offset 0. Start a notification worker in a subprocess whose fault injection exits immediately after `apply_order_event()` commits. Confirm one notification and a durable marker with no committed Kafka offset.
2. Append the same event at offset 1, an invalid binary message at offset 2, and a valid status change at offset 3. Restart notifications with the original group and start analytics with a separate group. Leave the disposable dead-letter topic absent until the workers have retried publication and both committed offsets are still 2.
3. Create the dead-letter topic, then verify both groups advance to offset 4. Read both dead letters and compare their decoded key, value, headers, and source coordinates to the original record.
4. Disable new connections to the disposable PostgreSQL database and terminate only its two worker sessions. Append a valid placement at offset 4. Confirm the groups keep offset 4 while the workers log database retries. Restore connections and confirm both workers advance to offset 5. Close the workers and remove the disposable database and topics.

## Observations

| Point in the run | Notification next offset | Analytics next offset |
| --- | ---: | ---: |
| After the notification subprocess exited with code 24 | Unset | Unset |
| While dead-letter publication failed | 2 | 2 |
| After dead-letter recovery and the next valid event | 4 | 4 |
| During the disposable PostgreSQL outage | 4 | 4 |
| After PostgreSQL recovery | 5 | 5 |

Across five source records, the final database had 3 notification rows, 3 registration rows per role, and analytics counts of 2 placements and 1 status change. The two groups logged 3 duplicate skips in total. Each group published one dead-letter record for source partition 0, offset 2. Binary bytes and headers were preserved, and neither group's offset advanced during either failure.

The [raw observations](raw.json) record the exact offsets, counters, retry count, and crash status. [Focused tests](../../../tests/test_order_event_consumers.py) exercise the concurrent duplicate race, rollback at a deferred constraint check, retry before offset commit, and partition reassignment.
