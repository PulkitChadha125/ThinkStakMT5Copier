Scenario: 1 master OPEN (ticket 1876187145) broadcast to 3 clients.
- 1000001: SUCCESS + ticket_map row (client ticket 4521987634)
- 1000002: PENDING (polled, sent_at set, not confirmed)
- 1000003: FAILED (Not enough money)

Copy all *.csv from this folder into data/ to load the demo.
