-- cu-finance-lab: a made-up credit union for experiments.
-- Everything here is synthetic. Role passwords are lab-only; never reuse them.

CREATE SCHEMA core;       -- stands in for the core system (Symitar)
CREATE SCHEMA reporting;  -- the copy that tools are allowed to read

-- ---------- core tables ----------
CREATE TABLE core.member (
    member_id    integer PRIMARY KEY,
    first_name   text NOT NULL,
    last_name    text NOT NULL,
    ssn          text NOT NULL,
    dob          date NOT NULL,
    email        text NOT NULL,
    phone        text NOT NULL,
    street       text NOT NULL,
    city         text NOT NULL,
    state        text NOT NULL,
    zip          text NOT NULL,
    branch       text NOT NULL,
    joined_date  date NOT NULL
);

CREATE TABLE core.share (
    share_id     integer PRIMARY KEY,
    member_id    integer NOT NULL,
    share_type   text NOT NULL,      -- savings, checking, money_market, certificate
    balance      numeric(14,2) NOT NULL,
    opened_date  date NOT NULL,
    status       text NOT NULL       -- open, closed
);

CREATE TABLE core.loan (
    loan_id          integer PRIMARY KEY,
    member_id        integer NOT NULL,
    loan_type        text NOT NULL,  -- auto_new, auto_used, credit_card, personal, mortgage, heloc
    original_amount  numeric(14,2) NOT NULL,
    balance          numeric(14,2) NOT NULL,
    rate             numeric(5,2) NOT NULL,
    opened_date      date NOT NULL,
    next_due_date    date,
    days_past_due    integer NOT NULL,
    status           text NOT NULL,  -- current, delinquent, charged_off, paid
    note             text
);

-- ---------- reporting snapshot (filled by the batch extract) ----------
CREATE TABLE reporting.member (LIKE core.member INCLUDING ALL);
CREATE TABLE reporting.share  (LIKE core.share  INCLUDING ALL);
CREATE TABLE reporting.loan   (LIKE core.loan   INCLUDING ALL);

CREATE TABLE reporting.extract_log (
    extract_id  serial PRIMARY KEY,
    as_of       timestamptz NOT NULL DEFAULT now(),
    members     integer NOT NULL,
    shares      integer NOT NULL,
    loans       integer NOT NULL
);

-- ---------- views: what each role is allowed to see ----------
-- De-identified views for analysts.
CREATE VIEW reporting.v_members AS
    SELECT member_id, branch, city, state, joined_date
    FROM reporting.member;

CREATE VIEW reporting.v_shares AS
    SELECT s.share_id, s.member_id, m.branch, s.share_type, s.balance, s.opened_date, s.status
    FROM reporting.share s JOIN reporting.member m USING (member_id);

CREATE VIEW reporting.v_loans AS
    SELECT l.loan_id, l.member_id, m.branch, l.loan_type, l.original_amount, l.balance, l.rate,
           l.opened_date, l.next_due_date, l.days_past_due, l.status, l.note
    FROM reporting.loan l JOIN reporting.member m USING (member_id);

-- Identified member data: only for roles cleared for it.
CREATE VIEW reporting.v_member_pii AS
    SELECT member_id, first_name, last_name, ssn, dob, email, phone, street, city, state, zip, branch
    FROM reporting.member;

-- One-member lookup for tellers.
CREATE VIEW reporting.v_member_lookup AS
    SELECT m.member_id, m.first_name, m.last_name, right(m.ssn, 4) AS ssn_last4, m.phone, m.email, m.branch,
           (SELECT coalesce(sum(s.balance), 0) FROM reporting.share s
             WHERE s.member_id = m.member_id AND s.status = 'open') AS share_balance,
           (SELECT coalesce(sum(l.balance), 0) FROM reporting.loan l
             WHERE l.member_id = m.member_id AND l.status IN ('current', 'delinquent')) AS loan_balance
    FROM reporting.member m;

-- ---------- roles ----------
CREATE ROLE extract_job     LOGIN PASSWORD 'extract_job';     -- reads core, rewrites reporting
CREATE ROLE analyst_ro      LOGIN PASSWORD 'analyst_ro';      -- de-identified views only
CREATE ROLE analyst_pii_ro  LOGIN PASSWORD 'analyst_pii_ro';  -- analyst views plus identified member data
CREATE ROLE teller_ro       LOGIN PASSWORD 'teller_ro';       -- member lookup only

GRANT USAGE ON SCHEMA core TO extract_job;
GRANT SELECT ON ALL TABLES IN SCHEMA core TO extract_job;
GRANT USAGE ON SCHEMA reporting TO extract_job, analyst_ro, analyst_pii_ro, teller_ro;
GRANT SELECT, INSERT, TRUNCATE ON reporting.member, reporting.share, reporting.loan TO extract_job;
GRANT SELECT, INSERT ON reporting.extract_log TO extract_job;
GRANT USAGE ON SEQUENCE reporting.extract_log_extract_id_seq TO extract_job;

GRANT SELECT ON reporting.v_members, reporting.v_shares, reporting.v_loans, reporting.extract_log
    TO analyst_ro, analyst_pii_ro;
GRANT SELECT ON reporting.v_member_pii TO analyst_pii_ro;
GRANT SELECT ON reporting.v_member_lookup TO teller_ro;
