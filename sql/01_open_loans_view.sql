-- Experiment: put the definition of "open loan" in the database.
-- The view is created here but granted to nobody, so a fresh database behaves
-- exactly as before. `make view-on` grants it to the analyst roles;
-- `make view-off` takes it away again.

CREATE OR REPLACE VIEW reporting.v_open_loans AS
    SELECT * FROM reporting.v_loans WHERE status IN ('current', 'delinquent');

COMMENT ON VIEW reporting.v_open_loans IS
    'Open loans only (status current or delinquent). Use this view for any question about open loans.';
