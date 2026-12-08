-- Bind pending work to the admission policy that actually received it.
-- Old writers and all pre-Governor receipts remain unverified.
ALTER TABLE coach_ingest_receipts ADD COLUMN governor_admitted BOOLEAN NOT NULL DEFAULT FALSE;
