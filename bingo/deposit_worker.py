"""Local receipt worker. Reuses the wallet's checks and atomic credit transaction.

Only pending message/reference requests are eligible. Screenshots and withdrawals
remain manual. No Telegram polling, public port, or third-party verifier is used.
"""
import argparse
import json
from pathlib import Path
import time

from . import receipts
from .config import Settings
from .engine import Engine, GameError
from .wallet import Wallet


class DepositWorker:
    def __init__(self, wallet, *, timeout_seconds=120, lookup=None):
        wallet._enabled()
        if not wallet.settings.owner_telegram_id:
            raise ValueError("Configure OWNER_TELEGRAM_ID for the receipt worker.")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 120:
            raise ValueError("Worker receipt timeout must be between 0 and 120 seconds.")
        self.wallet = wallet
        self.owner = wallet.settings.owner_telegram_id
        self._dry_checked = {}
        self.lookup = lookup or (lambda reference: receipts.fetch_receipt(
            reference, timeout_seconds=timeout_seconds, budget_seconds=timeout_seconds))

    def candidates(self, *, request_id=None, limit=10):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Worker batch size must be between 1 and 100.")
        with self.wallet.engine._transaction() as db:
            rules = self.wallet._verification_settings(db)
            if rules["mode"] == "manual":
                return [], rules
            conditions = "m.kind='deposit' AND m.status='pending' AND e.attempts<5 "
            conditions += "AND (e.checked IS NULL OR e.checked<=?) "
            parameters = [time.time() - 60]
            # Do not repeatedly fetch receipts with a known permanent mismatch.
            conditions += ("AND (e.status IN ('pending','checking') OR "
                           "e.reason IN ('lookup_unavailable','settings_changed','sender_needs_admin_review')) ")
            if request_id is not None:
                conditions += "AND m.id=? "
                parameters.append(request_id)
            parameters.append(limit)
            rows = db.execute("SELECT m.id FROM money_requests m JOIN deposit_messages e ON e.request_id=m.id "
                              "WHERE " + conditions + "ORDER BY m.created,m.id LIMIT ?", parameters).fetchall()
            return [row["id"] for row in rows], rules

    def run_once(self, *, dry_run=True, request_id=None, limit=10):
        ids, original_rules = self.candidates(request_id=request_id, limit=limit)
        mode = original_rules["mode"]
        results = []
        if not dry_run:
            self.heartbeat()
        queued = self.wallet.jobs.candidates(limit=limit, request_id=request_id)
        for request in queued:
            if dry_run and time.monotonic() - self._dry_checked.get(request, float('-inf')) < 60:
                continue
            started = time.monotonic()
            if not dry_run:
                self.heartbeat()
            if dry_run:
                inspection = self.wallet.jobs.inspect(self.owner, request, self.lookup)
                result = {"request_id": request, "dry_run": True, "verification": inspection["verification"],
                          "reason": inspection["reason"], "would_credit": inspection["would_credit"],
                          "failure": inspection["bank_report"].get("failure")}
                self._dry_checked[request] = time.monotonic()
            else:
                row = self.wallet.jobs.process(self.owner, request, self.lookup)
                if row is None:
                    continue
                result = {"request_id": request, "dry_run": False, "status": row["status"],
                          "verification": row.get("verification"), "reason": row.get("verification_reason"),
                          "credited": row["status"] == "approved"}
            result["elapsed_seconds"] = round(time.monotonic() - started, 3)
            results.append(result)
        for request in ids:
            if len(results) >= limit:
                break
            if dry_run and time.monotonic() - self._dry_checked.get(request, float('-inf')) < 60:
                continue
            started = time.monotonic()
            if not dry_run:
                self.heartbeat()
            if dry_run:
                inspection = self.wallet.inspect_deposit(self.owner, request, _lookup=self.lookup)
                verified = inspection["verification"] == "verified"
                # Re-read policy and request status after the potentially slow lookup.
                with self.wallet.engine._transaction() as db:
                    rules = self.wallet._verification_settings(db)
                    current = db.execute("SELECT status FROM money_requests WHERE id=?", (request,)).fetchone()
                would_credit = verified and rules == original_rules and mode == "automatic" and current[0] == "pending"
                result = {"request_id": request, "dry_run": True, "verification": inspection["verification"],
                          "reason": inspection["reason"], "would_credit": would_credit,
                          "failure": inspection["bank_report"].get("failure")}
                if rules != original_rules:
                    result.update(would_credit=False, verification="review", reason="settings_changed")
                self._dry_checked[request] = time.monotonic()
            else:
                row = self.wallet.verify_deposit(self.owner, request, _lookup=self.lookup)
                result = {"request_id": request, "dry_run": False, "status": row["status"],
                          "verification": row.get("verification"), "reason": row.get("verification_reason"),
                          "credited": row["status"] == "approved"}
            result["elapsed_seconds"] = round(time.monotonic() - started, 3)
            # Never log names, phone numbers, receipt bodies or database credentials.
            results.append(result)
        return {"dry_run": dry_run, "mode": mode, "processed": len(results), "results": results}

    def heartbeat(self):
        with self.wallet.engine._transaction() as db:
            db.execute("INSERT INTO metadata(key,value) VALUES ('deposit_worker_heartbeat',?) "
                       "ON CONFLICT (key) DO UPDATE SET value=excluded.value", (str(time.time()),))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True, type=Path,
                        help="Explicit worker configuration file; keep its database credentials out of Git.")
    parser.add_argument("--apply", action="store_true", help="Persist checks and credit eligible deposits in this configured database.")
    parser.add_argument("--watch", action="store_true", help="Keep polling; otherwise exit after one batch.")
    parser.add_argument("--request-id", help="Only consider this pending deposit.")
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if not args.env_file.is_file():
        parser.error("The worker environment file does not exist.")
    if args.interval < 5 or not 1 <= args.limit <= 100 or not 1 <= args.timeout <= 120:
        parser.error("Use interval >= 5, limit 1–100, and timeout 1–120 seconds.")
    try:
        worker = DepositWorker(Wallet(Engine(Settings.from_env(env_file=args.env_file))), timeout_seconds=args.timeout)
        print(json.dumps({"event": "worker_started", "dry_run": not args.apply,
                          "backend": "postgresql" if worker.wallet.settings.database_url else "sqlite",
                          "watch": args.watch}), flush=True)
        while True:
            try:
                result = worker.run_once(dry_run=not args.apply, request_id=args.request_id, limit=args.limit)
                print(json.dumps(result), flush=True)
            except Exception:
                print(json.dumps({"error": "worker_batch_failed", "retrying": args.watch,
                                  "detail": "Private exception details withheld; queued jobs are retained."}), flush=True)
                if not args.watch:
                    return 1
            if not args.watch:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    except (GameError, ValueError):
        print(json.dumps({"error": "worker_configuration_or_request_error"}), flush=True)
        return 1
    except Exception:
        # Driver exceptions can contain connection strings or account information.
        print(json.dumps({"error": "worker_failed", "detail": "Check configuration and database access; private exception details were withheld."}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
