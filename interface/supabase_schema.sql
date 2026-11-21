-- ============================================================================
-- Supabase Database Schema for DevSetLabel
-- Run this script in the Supabase SQL Editor:
-- Dashboard -> SQL Editor -> New Query -> Paste and Run
-- ============================================================================

-- 1. Create the users table
CREATE TABLE IF NOT EXISTS public.users (
    id BIGSERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE
);

-- Ensure is_admin column exists if table was already created
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE;

-- Case-insensitive index for fast username lookups
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON public.users (LOWER(username));

-- 2. Create the user_languages table (supports multiple languages per user)
CREATE TABLE IF NOT EXISTS public.user_languages (
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    language_code TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (user_id, language_code)
);

CREATE INDEX IF NOT EXISTS idx_user_languages_user_id ON public.user_languages (user_id);

-- 3. Create the labels table (per-user, per-item labels — multi-annotator safe)
CREATE TABLE IF NOT EXISTS public.labels (
    id           BIGSERIAL PRIMARY KEY,
    user_id      BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    annotator_id TEXT NOT NULL,          -- username, denormalised for easy export
    item_id      TEXT NOT NULL,
    label        TEXT NOT NULL CHECK (label IN ('faithful', 'hallucination', 'uncertain')),
    comment      TEXT NOT NULL DEFAULT '',
    time_spent   FLOAT NOT NULL DEFAULT 0,
    timestamp    TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    UNIQUE (user_id, item_id)            -- one label per annotator per item
);

CREATE INDEX IF NOT EXISTS idx_labels_user_id   ON public.labels (user_id);
CREATE INDEX IF NOT EXISTS idx_labels_item_id   ON public.labels (item_id);
CREATE INDEX IF NOT EXISTS idx_labels_annotator ON public.labels (annotator_id);

-- 4. Row Level Security (RLS)
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_languages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.labels ENABLE ROW LEVEL SECURITY;

-- Allow server operations (anon key with full access via service_role or permissive policy)
DROP POLICY IF EXISTS "Allow server access to users" ON public.users;
CREATE POLICY "Allow server access to users" ON public.users
    FOR ALL
    TO anon, authenticated, service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS "Allow server access to user_languages" ON public.user_languages;
CREATE POLICY "Allow server access to user_languages" ON public.user_languages
    FOR ALL
    TO anon, authenticated, service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS "Allow server access to labels" ON public.labels;
CREATE POLICY "Allow server access to labels" ON public.labels
    FOR ALL
    TO anon, authenticated, service_role
    USING (true)
    WITH CHECK (true);

