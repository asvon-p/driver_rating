import os

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .comparison import compare, decision
from .scoring import POLICY, POLICY_ID


def connect():
    return psycopg.connect(
        os.environ["DRIVER_DATABASE_URL"], row_factory=dict_row, connect_timeout=5
    )


def initialize():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS image_comparisons (
                id uuid PRIMARY KEY, title text NOT NULL, state text NOT NULL DEFAULT 'queued',
                models jsonb NOT NULL, rules jsonb NOT NULL, summary jsonb, error text,
                attempts integer NOT NULL DEFAULT 0, pinned boolean NOT NULL DEFAULT false,
                photo_count integer NOT NULL, processed integer NOT NULL DEFAULT 0,
                created timestamptz NOT NULL DEFAULT now(), expires timestamptz NOT NULL DEFAULT now()+interval '7 days'
            );
            ALTER TABLE image_comparisons ADD COLUMN IF NOT EXISTS browser_key text;
            ALTER TABLE image_comparisons ADD COLUMN IF NOT EXISTS driver_name text NOT NULL DEFAULT '';
            ALTER TABLE image_comparisons ADD COLUMN IF NOT EXISTS last_added timestamptz;
            ALTER TABLE image_comparisons ADD COLUMN IF NOT EXISTS showcase boolean NOT NULL DEFAULT false;
            CREATE TABLE IF NOT EXISTS comparison_events (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                comparison_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                kind text NOT NULL, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                details jsonb NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS comparison_event_history ON comparison_events(comparison_id,id);
            CREATE TABLE IF NOT EXISTS comparison_dismissals (
                comparison_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                browser_key text NOT NULL,
                PRIMARY KEY(browser_key,comparison_id)
            );
            CREATE TABLE IF NOT EXISTS comparison_appends (
                source_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                batch_id uuid NOT NULL,
                result_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                PRIMARY KEY(source_id,batch_id)
            );
            CREATE TABLE IF NOT EXISTS comparison_reanalyses (
                comparison_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                request_id uuid NOT NULL,
                PRIMARY KEY(comparison_id,request_id)
            );
            CREATE INDEX IF NOT EXISTS image_queue ON image_comparisons(state,created);
            CREATE TABLE IF NOT EXISTS comparison_photos (
                id uuid PRIMARY KEY, comparison_id uuid NOT NULL REFERENCES image_comparisons ON DELETE CASCADE,
                position integer NOT NULL, name text NOT NULL, metadata jsonb NOT NULL,
                pixels bytea NOT NULL, thumbnail bytea NOT NULL, results jsonb,
                UNIQUE(comparison_id,position)
            );
            CREATE TABLE IF NOT EXISTS comparison_heatmaps (
                photo_id uuid NOT NULL REFERENCES comparison_photos ON DELETE CASCADE,
                role text NOT NULL, method text NOT NULL, state text NOT NULL DEFAULT 'queued',
                image bytea, error text, attempts integer NOT NULL DEFAULT 0,
                PRIMARY KEY(photo_id,role,method)
            );
            CREATE TABLE IF NOT EXISTS policy_versions (
                id text PRIMARY KEY, settings jsonb NOT NULL
            );
            CREATE TABLE IF NOT EXISTS analyses (
                id uuid PRIMARY KEY, owner text NOT NULL, state text NOT NULL,
                duration_ms integer NOT NULL, processed_ms integer NOT NULL DEFAULT 0,
                model jsonb NOT NULL, policy text NOT NULL REFERENCES policy_versions(id),
                attempts integer NOT NULL DEFAULT 0, result jsonb, error text,
                created timestamptz NOT NULL DEFAULT now(),
                expires timestamptz NOT NULL DEFAULT now()+interval '7 days'
            );
            CREATE INDEX IF NOT EXISTS analyses_queue ON analyses(state,created);
            CREATE TABLE IF NOT EXISTS segments (
                analysis_id uuid NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
                start_ms integer NOT NULL, end_ms integer NOT NULL CHECK(end_ms>start_ms),
                label text, reason text, PRIMARY KEY(analysis_id,start_ms),
                CHECK ((label IS NULL) <> (reason IS NULL))
            );
            CREATE TABLE IF NOT EXISTS worker_status (
                singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
                state text NOT NULL, model jsonb, updated timestamptz NOT NULL, error text
            );
        """)
        db.execute(
            "INSERT INTO policy_versions VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (POLICY_ID, Jsonb(POLICY)),
        )

        db.execute("""WITH legacy AS (
                          SELECT id,created,last_added FROM image_comparisons c
                          WHERE NOT EXISTS (SELECT 1 FROM comparison_events e WHERE e.comparison_id=c.id))
                      INSERT INTO comparison_events(comparison_id,kind,occurred_at)
                      SELECT id,'legacy_created',created FROM legacy
                      UNION ALL
                      SELECT id,'legacy_photos_added',last_added FROM legacy WHERE last_added IS NOT NULL""")
        upgrade_photo_scores(db)


def upgrade_photo_scores(db):
    """Apply the top-1 policy to saved predictions before the worker starts."""
    cases = db.execute("""SELECT id,rules,state FROM image_comparisons
                          WHERE rules->>'version'='image-ema-v1' FOR UPDATE""").fetchall()
    for case in cases:
        rules = dict(case["rules"], version="image-ema-v2")
        rules.pop("confidence", None)
        photos = db.execute("""SELECT id,results FROM comparison_photos
                               WHERE comparison_id=%s ORDER BY position""", (case["id"],)).fetchall()
        for photo in photos:
            results = photo["results"]
            if not results:
                continue
            changed = False
            for role, result in results.items():
                if result.get("reason") == "신뢰도 기준 미달" and result.get("probabilities"):
                    results[role] = decision(result["probabilities"], rules)
                    changed = True
            if changed:
                db.execute("UPDATE comparison_photos SET results=%s WHERE id=%s", (Jsonb(results), photo["id"]))
        summary = Jsonb(compare(photos, rules)) if case["state"] == "completed" else None
        db.execute("UPDATE image_comparisons SET rules=%s,summary=%s WHERE id=%s",
                   (Jsonb(rules), summary, case["id"]))

    # Previously filtered photos have no predictions. Requeue them under the
    # saved model versions and preserve each bundle's original scoring settings.
    db.execute("""WITH retry AS (
                    UPDATE comparison_photos AS p SET results=NULL FROM image_comparisons AS c
                    WHERE p.comparison_id=c.id AND c.rules->>'version'='image-ema-v2'
                      AND COALESCE(p.metadata->>'exclude','')=''
                      AND (p.results->'A'->>'reason'=%s OR p.results->'B'->>'reason'=%s)
                    RETURNING p.comparison_id)
                  UPDATE image_comparisons SET state='queued',summary=NULL,attempts=0,error=NULL,processed=0
                  WHERE id IN (SELECT comparison_id FROM retry)""", ("어둡거나 불분명한 사진",) * 2)
    db.execute("""UPDATE image_comparisons SET rules=(rules - 'quality') || '{"version":"image-ema-v3"}'::jsonb
                  WHERE rules->>'version'='image-ema-v2'""")


def record_comparison_event(db, ident, kind, **details):
    db.execute("INSERT INTO comparison_events(comparison_id,kind,details) VALUES (%s,%s,%s)",
               (ident, kind, Jsonb(details)))


def worker_status():
    with connect() as db:
        row = db.execute("""SELECT state,model,error, updated > now()-interval '60 seconds' AS live
                            FROM worker_status WHERE singleton""").fetchone()
    if row and row["state"] == "error":
        return {"state": "error", "message": row["error"]}
    if not row or not row["live"] or row["state"] != "ready":
        return {"state": "starting", "message": "분석 모델을 준비하고 있습니다."}
    return {"state": "ready", "model": row["model"]}
