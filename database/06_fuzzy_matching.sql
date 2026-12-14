-- Optional: lets the Scribe pad offer brands whose spelling is one edit away from
-- a misread handwritten name (see _near_miss_candidates in scribe_api.py).
-- The app works without it; recall for misread names is just narrower.
CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;
