#!/bin/sh
# Do the tests notice when the protection is removed? Each mutation below breaks one
# guarantee on purpose, and the matching tests must fail. Runs on a throwaway copy.
#   docker compose run --rm --user root tests sh tests/mutation_check.sh
set -u
FAILED=0

check() {
    name="$1"; file="$2"; from="$3"; to="$4"; tests="$5"
    rm -rf /tmp/mutant && mkdir /tmp/mutant && cp -r /app/callpipe /app/migrations /app/seed /app/tests /app/crm-mock /tmp/mutant/
    cd /tmp/mutant || exit 1
    if ! grep -qF "$from" "$file"; then
        echo "BROKEN CHECK  $name: text not found in $file"; FAILED=1; return
    fi
    python - "$file" "$from" "$to" <<'PY'
import sys
path, old, new = sys.argv[1:]
text = open(path, encoding="utf-8").read()
open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
PY
    if python -m pytest $tests -q -x -p no:cacheprovider >/tmp/mutant.log 2>&1; then
        echo "NOT CAUGHT    $name"; FAILED=1
    else
        echo "caught        $name  ($(grep -m1 '^FAILED' /tmp/mutant.log | sed 's/.*:://; s/ - .*//'))"
    fi
}

check "RLS removed from one table" migrations/001_schema.sql "'transcripts','meetings'" "'meetings'" tests/test_tenant_isolation.py
check "RLS not forced" migrations/001_schema.sql "EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);" "" tests/test_tenant_isolation.py
check "policy allows everything" migrations/001_schema.sql "USING (tenant_id = current_tenant())" "USING (true)" tests/test_tenant_isolation.py
check "tenant scope leaks to the next transaction" callpipe/db.py "(tenant_id,))" "(tenant_id,)) if False else conn.execute(\"SELECT set_config('app.tenant_id', %s, false)\", (tenant_id,))" tests/test_tenant_isolation.py
check "runtime role can bypass RLS" callpipe/init_db.py 'NOSUPERUSER NOBYPASSRLS" if exists' 'NOSUPERUSER BYPASSRLS" if exists' tests/test_tenant_isolation.py
check "claim ignores other workers' locks" migrations/001_schema.sql "FOR UPDATE SKIP LOCKED LIMIT 1" "LIMIT 1" tests/test_queue.py
check "expired leases are never reclaimed" migrations/001_schema.sql "OR (c.status = 'processing' AND c.lease_expires < now())" "" tests/test_queue.py
check "a stale worker may still write" callpipe/steps.py "if not queue.holds_lease(conn, self.job):" "if False:" tests/test_queue.py
check "booking retry ignores the saved attempt" callpipe/steps.py 'pending = next((a for a in attempts if a["outcome"] == "pending"), None)' 'pending = None' tests/test_crm_integration.py
check "new idempotency key on every try" callpipe/crm.py 'headers={"Idempotency-Key": idempotency_key}' 'headers={"Idempotency-Key": __import__("uuid").uuid4().hex}' tests/test_crm_integration.py
check "CRM records not consulted after data loss" callpipe/steps.py 'existing = crm.find_booking(ctx.recording_id)' 'existing = None' tests/test_crm_integration.py
check "bookings ignore call order" callpipe/steps.py 'if step != "book":' 'if True:' tests/test_crm_integration.py
check "wall clock instead of the caller's time zone" callpipe/steps.py '.astimezone(ZoneInfo(timezone))' '' tests/test_crm_integration.py
check "CRM sees unmasked text" callpipe/steps.py 'masked, counts = masking.mask_text(raw)' 'masked, counts = raw, {}' tests/test_crm_integration.py
check "raw transcript stored in clear" callpipe/crypto.py 'return self._fernet(tenant_id).encrypt(text.encode())' 'return text.encode()' tests/test_queue.py

exit $FAILED
