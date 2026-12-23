# Partner API guide for carriers and retailers

Carriers use the Pellwick partner API to reserve a compartment before a delivery round and to follow each parcel until it is collected or returned. Retailers use the same API when they offer locker delivery at checkout. All paths below are relative to `/partner/v1`.

## Getting access

Pellwick issues each partner two keys, one for the sandbox and one for live traffic. Send the key in the `Pellwick-Key` header of every request. A key can be rotated from the partner portal; the previous key keeps working for 48 hours so that a rotation does not interrupt a delivery round.

The sandbox contains a single site, `site_sandbox_01`, whose compartments are virtual. Deposits and collections there are triggered by calling the `/simulate` endpoints, which do not exist in the live environment.

## Rate limits

Each key may make 120 requests per minute, with short bursts of up to 20 requests in a single second. Exceeding either limit returns status 429 with a `Retry-After` header that gives the number of seconds to wait. Polling for parcel status is the most common way partners hit the limit; subscribe to webhooks instead.

## Finding sites

`GET /sites` lists the banks a partner is allowed to use. Each entry has a `site_id`, a street address, opening hours of the host premises and a `status` of `online`, `degraded` or `offline`. Capacity is reported per compartment size as `plenty`, `limited` or `none`, not as an exact count, because the figure changes minute by minute.

## Reservations

`POST /reservations` asks for a compartment. The body names the site, the compartment size, your own parcel reference and at least one way to reach the recipient, either a mobile number or an e-mail address. A reservation may be made up to three days before the planned drop-off.

A successful reservation returns a `reservation_id` and a deposit barcode for the courier to scan at the bank. The reservation is held for 36 hours. If nothing is deposited in that window the reservation lapses, the compartment goes back into the pool and a `reservation.lapsed` event is sent.

Send an `Idempotency-Key` header with every reservation request. Repeating a request with the same key within 48 hours returns the original response rather than booking a second compartment. Reusing a key with a different body is rejected with status 409.

`DELETE /reservations/{reservation_id}` cancels a reservation that has not yet been used. A reservation cannot be cancelled after the courier has closed the door on the parcel.

## Parcel status

`GET /parcels/{parcel_ref}` returns the current state, one of `reserved`, `deposited`, `collected`, `expired`, `returned` or `lapsed`, with the time of each change. Recipient contact details are never returned by this endpoint, not even to the partner who supplied them.

## Error codes

Errors are returned as a JSON object with a `code`, a human-readable `message` and a `request_id` to quote when contacting partner support.

| Code                | Status | Meaning |
|---------------------|--------|---------|
| PW-ERR-NOCAP        | 409    | no compartment of the requested size, or the next size up, is free |
| PW-ERR-SIZE         | 422    | the parcel dimensions given do not fit any compartment |
| PW-ERR-SITE-OFFLINE | 503    | the bank is offline and cannot take reservations |
| PW-ERR-DUPREF       | 409    | the parcel reference already has an active reservation |
| PW-ERR-CONTACT      | 422    | neither a usable mobile number nor an e-mail address was given |

When the requested size is full, the allocator may offer the next size up at no extra charge. The response then shows the size actually reserved in the `allocated_size` field, so do not assume it matches what you asked for.

## Webhooks

Register one HTTPS endpoint per key in the partner portal. Pellwick sends `parcel.deposited`, `parcel.collected`, `parcel.expired`, `parcel.returned` and `reservation.lapsed` events to it.

Each delivery carries a `Pellwick-Signature` header containing a timestamp and an HMAC-SHA256 digest computed over the timestamp, a full stop and the raw request body. Verify the digest against the raw bytes, before any JSON parsing, and reject deliveries whose timestamp is more than 300 seconds away from your own clock.

Answer with any 2xx status within ten seconds. Anything else counts as a failure and the delivery is retried after 1 minute, 5 minutes, 30 minutes, 2 hours and 12 hours. An event that still fails after the last retry is parked for seven days, during which it can be replayed from the partner portal. Events may arrive out of order, so compare the `occurred_at` field before overwriting a newer state with an older one.

## Versioning

New optional fields may be added to responses at any time without notice. Removing a field or changing its meaning requires a new version path, and the old version then remains available for at least twelve months.

## Going live

Before Pellwick issues a live key, a partner must show in the sandbox that it can complete a deposit and collection, survive a 429 response without losing requests, handle a lapsed reservation and verify a webhook signature. The partner team reviews the sandbox logs and normally answers within five working days.
