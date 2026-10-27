-- 0007_commitment_item_key.sql
-- A commitment can be about an item of any tracker, not only one this database holds.
--
-- `item_id` is a foreign key to the seeded `items` table, so it can only name a seeded item (PM-031). A promise about a Jira item (RSA-91) had nowhere
-- to keep it, and so was never closed when the work was done. `item_key` holds the tracker's own key for the item with no foreign key: the follow-ups
-- read it from the tracker itself, so a promise about work that is already done is closed, not chased.
--
-- Additive and optional (NULL): every existing commitment is unchanged, and keeps reading its item from `item_id`.

ALTER TABLE commitments ADD COLUMN item_key TEXT;
