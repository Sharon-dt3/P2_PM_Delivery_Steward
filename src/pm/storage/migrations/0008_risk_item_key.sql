-- 0008_risk_item_key.sql
-- A risk can be about an item of any tracker, not only one this database holds.
--
-- `related_item_id` is a foreign key to the seeded `items` table, so it can only name a seeded item (PM-031). Refreshing this copy of the risk log
-- with an entry about a Jira item (RISK-019 about CAG-241) failed on that key, the whole refresh was rolled back, and the gap detector went on believing
-- that CAG-241 had no risk entry. `item_key` holds the tracker's own key for the item, with no foreign key.
--
-- Additive and optional (NULL): every existing row is unchanged and keeps reading its item from `related_item_id`.

ALTER TABLE risks ADD COLUMN item_key TEXT;
