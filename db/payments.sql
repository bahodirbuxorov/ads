-- P12b: the payments database - a second PostgreSQL. From P12c it plays the card company: another
-- company's system, which commits every charge and refund at once and holds nothing open for the hotel.
-- PostgreSQL runs this file once, when the payments database is first created.

-- What each guest has on the card. Nobody may spend money they do not have; a closed card can take
-- nothing, and give nothing back.
CREATE TABLE accounts (
    guest_email text          PRIMARY KEY,
    balance     numeric(10,2) NOT NULL CHECK (balance >= 0),
    closed      boolean       NOT NULL DEFAULT false      -- P12c
);

-- P12c: every request the card company has decided, keyed by the request id the hotel made.
-- Asked again under the same id, it answers from this row and moves no money.
--   charge    the amount was taken            declined  nothing was taken, and never will be
--   refund    the amount was given back       void      a charge id refunded before it arrived
CREATE TABLE charges (
    request_id     text          PRIMARY KEY,
    reservation_id text          NOT NULL,
    guest_email    text          NOT NULL,
    kind           text          NOT NULL CHECK (kind IN ('charge', 'declined', 'refund', 'void')),
    amount         numeric(10,2) NOT NULL CHECK (amount >= 0)
);

INSERT INTO accounts (guest_email, balance) VALUES
    ('maya@example.com', 500),
    ('omar@example.com', 500),
    ('nora@example.com', 500),
    ('ali@example.com',  100);

-- P10's tools/burst books as guest1R7@example.com ... guest15R8@example.com. They get accounts too,
-- so it still books.
INSERT INTO accounts (guest_email, balance)
SELECT format('guest%s%s@example.com', night, room), 500
FROM generate_series(1, 15) AS night, unnest(ARRAY['R7', 'R8']) AS room;
