-- Signal gap queries filter by source and kind, then group every matching event by thread_key
-- and aggregate its dates. Without an index leading into thread_key the planner sorts or hashes
-- the whole matching history per call (pg_stat_statements: about 127 MB temp per call, 4.4 TB
-- written), firing PostgresTempSpill. This index lets the aggregation walk groups in order.
CREATE INDEX IF NOT EXISTS event_signal_group_idx
    ON event (source, kind, thread_key, ts);
