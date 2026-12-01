"""Tamper-evident audit log: a hash chain per tenant, kept by a trigger (ADR 0027).

Every audit row now carries ``chain_key`` (its tenant, or all zeros for platform events),
``chain_seq`` (its position in that chain), ``prev_hash`` and ``hash`` (SHA-256 over the previous
hash and the row's own fields). A ``BEFORE INSERT`` trigger sets them under a per-chain advisory
lock, so every insert path is chained, whoever writes. A head table records each chain's newest
(seq, hash), which is what exposes deleted newest rows. The retention prune records an anchor (the
hash of the newest pruned row) so a chain still verifies after old rows are removed. The
trigger functions are SECURITY DEFINER: the app role has no privilege on the head or anchor
tables, so it cannot rewrite them.

``auth.verify_audit_chain()`` recomputes every chain and reports the first bad row. Existing
rows are chained here, in id order.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ZERO = "00000000-0000-0000-0000-000000000000"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE auth.audit_log
            ADD COLUMN chain_key uuid,
            ADD COLUMN chain_seq bigint,
            ADD COLUMN prev_hash varchar(64),
            ADD COLUMN hash varchar(64)
        """
    )
    op.execute(
        """
        CREATE TABLE auth.audit_chain_head (
            chain_key uuid PRIMARY KEY,
            last_id bigint NOT NULL,
            last_seq bigint NOT NULL,
            last_hash varchar(64) NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE auth.audit_chain_anchor (
            chain_key uuid PRIMARY KEY,
            pruned_through_seq bigint NOT NULL,
            pruned_hash varchar(64) NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # The hash of a row: the previous hash and every field, joined by an unambiguous separator.
    # jsonb::text is canonical (sorted keys, normalised spacing), so a verifier recomputes it.
    op.execute(
        """
        CREATE FUNCTION auth.audit_row_hash(prev text, r auth.audit_log) RETURNS text
        LANGUAGE sql IMMUTABLE AS $$
            SELECT encode(sha256(convert_to(concat_ws(chr(31),
                prev, r.chain_seq::text, r.id::text,
                coalesce(r.tenant_id::text, ''), coalesce(r.user_id::text, ''), r.action,
                coalesce(r.resource_type, ''), coalesce(r.resource_id, ''),
                coalesce(r.ip, ''), coalesce(r.user_agent, ''), coalesce(r.request_id, ''),
                r.details::text,
                to_char(r.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')),
                'UTF8')), 'hex')
        $$
        """
    )
    # Chain what is already there (before the append-only trigger sees an UPDATE: disabled
    # for this migration only, by the owner running it).
    op.execute("ALTER TABLE auth.audit_log DISABLE TRIGGER audit_log_no_update_delete")
    op.execute(
        """
        DO $$
        DECLARE
            k uuid; r auth.audit_log%ROWTYPE; prev text; seq bigint; last_r auth.audit_log%ROWTYPE;
        BEGIN
            FOR k IN SELECT DISTINCT coalesce(tenant_id, 'ZERO_KEY'::uuid) FROM auth.audit_log LOOP
                prev := ''; seq := 0;
                FOR r IN SELECT * FROM auth.audit_log
                         WHERE coalesce(tenant_id, 'ZERO_KEY'::uuid) = k ORDER BY id LOOP
                    seq := seq + 1;
                    r.chain_key := k; r.chain_seq := seq; r.prev_hash := prev;
                    r.hash := auth.audit_row_hash(prev, r);
                    UPDATE auth.audit_log
                       SET chain_key = k, chain_seq = seq, prev_hash = prev, hash = r.hash
                     WHERE id = r.id;
                    prev := r.hash; last_r := r;
                END LOOP;
                INSERT INTO auth.audit_chain_head (chain_key, last_id, last_seq, last_hash)
                VALUES (k, last_r.id, last_r.chain_seq, last_r.hash);
            END LOOP;
        END $$
        """.replace("ZERO_KEY", ZERO)
    )
    op.execute("ALTER TABLE auth.audit_log ENABLE TRIGGER audit_log_no_update_delete")
    op.execute(
        "ALTER TABLE auth.audit_log ALTER COLUMN chain_key SET NOT NULL, "
        "ALTER COLUMN chain_seq SET NOT NULL, ALTER COLUMN prev_hash SET NOT NULL, "
        "ALTER COLUMN hash SET NOT NULL"
    )
    op.execute("CREATE UNIQUE INDEX ux_audit_log_chain ON auth.audit_log (chain_key, chain_seq)")

    op.execute(
        """
        CREATE FUNCTION auth.audit_chain_before_insert() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = auth, pg_temp AS $$
        DECLARE
            k uuid := coalesce(NEW.tenant_id, 'ZERO_KEY'::uuid);
            h auth.audit_chain_head%ROWTYPE;
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended('auth.audit_chain:' || k::text, 0));
            SELECT * INTO h FROM auth.audit_chain_head WHERE chain_key = k;
            NEW.chain_key := k;
            IF NOT FOUND THEN
                NEW.chain_seq := 1; NEW.prev_hash := '';
            ELSE
                NEW.chain_seq := h.last_seq + 1; NEW.prev_hash := h.last_hash;
            END IF;
            NEW.hash := auth.audit_row_hash(NEW.prev_hash, NEW);
            INSERT INTO auth.audit_chain_head (chain_key, last_id, last_seq, last_hash)
            VALUES (k, NEW.id, NEW.chain_seq, NEW.hash)
            ON CONFLICT (chain_key) DO UPDATE
               SET last_id = EXCLUDED.last_id, last_seq = EXCLUDED.last_seq,
                   last_hash = EXCLUDED.last_hash, updated_at = now();
            RETURN NEW;
        END;
        $$
        """.replace("ZERO_KEY", ZERO)
    )
    op.execute(
        """
        CREATE TRIGGER audit_chain_insert BEFORE INSERT ON auth.audit_log
        FOR EACH ROW EXECUTE FUNCTION auth.audit_chain_before_insert()
        """
    )
    op.execute(
        """
        CREATE FUNCTION auth.audit_chain_after_delete() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = auth, pg_temp AS $$
        BEGIN
            -- the retention prune (the only permitted delete) leaves an anchor behind
            IF current_setting('ai_portfolio.audit_retention', true) = 'on' THEN
                INSERT INTO auth.audit_chain_anchor (chain_key, pruned_through_seq, pruned_hash)
                VALUES (OLD.chain_key, OLD.chain_seq, OLD.hash)
                ON CONFLICT (chain_key) DO UPDATE
                   SET pruned_through_seq = EXCLUDED.pruned_through_seq,
                       pruned_hash = EXCLUDED.pruned_hash, updated_at = now()
                 WHERE EXCLUDED.pruned_through_seq > auth.audit_chain_anchor.pruned_through_seq;
            END IF;
            RETURN OLD;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_chain_anchor AFTER DELETE ON auth.audit_log
        FOR EACH ROW EXECUTE FUNCTION auth.audit_chain_after_delete()
        """
    )
    op.execute(
        """
        CREATE FUNCTION auth.verify_audit_chain(p_chain uuid DEFAULT NULL)
        RETURNS TABLE (out_chain uuid, out_ok boolean, out_checked bigint, out_first_bad_id bigint,
                       out_problem text, out_head_seq bigint, out_head_hash text)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = auth, pg_temp AS $$
        DECLARE
            c uuid; hd auth.audit_chain_head%ROWTYPE; an auth.audit_chain_anchor%ROWTYPE;
            r auth.audit_log%ROWTYPE; prev_h text; prev_s bigint; n bigint;
            bad bigint; why text; floor_seq bigint;
        BEGIN
            FOR c IN
                SELECT h.chain_key FROM auth.audit_chain_head h
                 WHERE p_chain IS NULL OR h.chain_key = p_chain
                UNION
                SELECT l.chain_key FROM auth.audit_log l
                 WHERE p_chain IS NULL OR l.chain_key = p_chain
                ORDER BY 1
            LOOP
                SELECT * INTO hd FROM auth.audit_chain_head WHERE chain_key = c;
                SELECT * INTO an FROM auth.audit_chain_anchor WHERE chain_key = c;
                floor_seq := coalesce(an.pruned_through_seq, 0);
                n := 0; bad := NULL; why := NULL; prev_h := NULL; prev_s := NULL;
                FOR r IN SELECT * FROM auth.audit_log WHERE chain_key = c
                         ORDER BY chain_seq, id LOOP
                    n := n + 1;
                    IF bad IS NULL THEN
                        IF auth.audit_row_hash(r.prev_hash, r) <> r.hash THEN
                            bad := r.id;
                            why := 'row was edited (its hash does not match its contents)';
                        ELSIF r.chain_seq <= floor_seq THEN
                            NULL;  -- inside the pruned prefix: only edits are detectable
                        ELSIF prev_s IS NULL OR prev_s <= floor_seq THEN
                            IF r.chain_seq <> floor_seq + 1 THEN
                                bad := r.id; why := 'rows are missing before this one';
                            ELSIF r.prev_hash <> coalesce(an.pruned_hash, '') THEN
                                bad := r.id; why := 'this row does not follow the retention anchor';
                            END IF;
                        ELSIF r.chain_seq <> prev_s + 1 THEN
                            bad := r.id; why := 'rows are missing before this one';
                        ELSIF r.prev_hash <> prev_h THEN
                            bad := r.id; why := 'chain link broken (a row was changed or replaced)';
                        END IF;
                    END IF;
                    prev_h := r.hash; prev_s := r.chain_seq;
                END LOOP;
                IF bad IS NULL THEN
                    IF hd.chain_key IS NULL THEN
                        bad := 0; why := 'the chain head is missing';
                    ELSIF prev_s IS DISTINCT FROM hd.last_seq
                          OR prev_h IS DISTINCT FROM hd.last_hash THEN
                        bad := hd.last_id;
                        why := 'newest rows are missing, or the chain head was changed';
                    END IF;
                END IF;
                out_chain := c; out_ok := bad IS NULL; out_checked := n; out_first_bad_id := bad;
                out_problem := why; out_head_seq := hd.last_seq; out_head_hash := hd.last_hash;
                RETURN NEXT;
            END LOOP;
        END;
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS auth.verify_audit_chain(uuid)")
    op.execute("DROP TRIGGER IF EXISTS audit_chain_anchor ON auth.audit_log")
    op.execute("DROP FUNCTION IF EXISTS auth.audit_chain_after_delete()")
    op.execute("DROP TRIGGER IF EXISTS audit_chain_insert ON auth.audit_log")
    op.execute("DROP FUNCTION IF EXISTS auth.audit_chain_before_insert()")
    op.execute("DROP INDEX IF EXISTS auth.ux_audit_log_chain")
    op.execute("DROP FUNCTION IF EXISTS auth.audit_row_hash(text, auth.audit_log)")
    op.execute("DROP TABLE IF EXISTS auth.audit_chain_anchor")
    op.execute("DROP TABLE IF EXISTS auth.audit_chain_head")
    op.execute(
        "ALTER TABLE auth.audit_log DROP COLUMN hash, DROP COLUMN prev_hash, "
        "DROP COLUMN chain_seq, DROP COLUMN chain_key"
    )
