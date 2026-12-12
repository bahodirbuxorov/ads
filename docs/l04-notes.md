Peak: 3.33 searches a second = 200 a minute (1,440 visitors x 20 searches / 86,400 s x peak factor 10); S1.

# L04 notes: three answers

Written down at the start of P07 (the L04 notes were not in the P06 folder), from the L04 estimate and the P07 sheet.

1. **The peak.** 1,440 visitors a day x 20 searches = 28,800 searches a day = 0.33 a second on average; x 10 at the peak = 3.33 a second = 200 a minute. Each search asks the store once per room (40 rooms), so 133 database questions a second at the peak. docs/capacity.md has the whole calculation.
2. **One request, followed to the database.** A guest's request needs a network address (an HTTP endpoint), the endpoint calls BookingService, and the store keeps the reservation in a database that outlives the app process. The answer goes back as an HTTP status and a JSON body (201, 409, 400, 404; errors as problem details).
3. **What breaks today.** The P06 app has no network entry (only the person at the laptop can use it), loses every booking when it stops (the list lives in memory), and two copies of it do not share bookings (each has its own list, so both can accept R7). P07 fixes the first two; scaling out comes later.
