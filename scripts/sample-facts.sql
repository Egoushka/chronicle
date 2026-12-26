-- PRINTS PERSONAL FACTS: names, places, plans and what people in the owner's life did. An agent must not run this
-- file, and no agent session may run it on a model that is not certified t2 (context/ai-setup/privacy-routes.toml).
-- A person runs it by hand in a terminal against the live database; a reply it prints never goes into a prompt.
--
-- Current stored facts with the entity they are about and the segment they came from.
-- Reads v_current_facts (migrations/002_retrieval.sql): one row per (subject, predicate), the newest version,
-- with t_invalid and t_expired unset and polarity = 1.
-- Run by a person only: psql "$CHRONICLE_DSN" -f scripts/sample-facts.sql
SELECT e.canonical_name AS subject,
       f.predicate,
       f.object_text,
       f.confidence,
       f.t_valid,
       f.version,
       f.source_event_ids,
       seg.thread_key      AS thread,
       seg.started_at      AS segment_started
FROM v_current_facts cf
JOIN fact f ON f.fact_id = cf.fact_id
JOIN entity e ON e.entity_id = cf.subject_id
LEFT JOIN segment seg ON seg.segment_id = f.source_segment_id
ORDER BY f.confidence DESC, f.t_valid DESC
LIMIT 20;
