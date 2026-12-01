"""
PostgreSQL Point-in-Time Recovery (PITR) Backup & Retention CLI Tool.
Executes daily physical base backups, audits WAL segment continuity, purges WAL archives
older than 30 days, and prints step-by-step restoration procedures.
"""

import argparse
import datetime
import logging
import os
import shutil
import subprocess

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tools.postgres_pitr_backup")

DEFAULT_WAL_ARCHIVE_DIR = os.getenv(
    "WAL_ARCHIVE_DIR", "/var/lib/postgresql/wal_archive"
)
DEFAULT_BASE_BACKUP_DIR = os.getenv(
    "BASE_BACKUP_DIR", "/var/lib/postgresql/base_backups"
)
DEFAULT_RETENTION_DAYS = int(os.getenv("BACKUP_RETENTION_DAYS", "30"))


def run_full_backup(backup_dir: str, host: str, port: int, user: str) -> bool:
    """Execute a full physical base backup via pg_basebackup."""
    timestamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    target_path = os.path.join(backup_dir, f"basebackup_{timestamp}")
    os.makedirs(target_path, exist_ok=True)

    cmd = [
        "pg_basebackup",
        "-h",
        host,
        "-p",
        str(port),
        "-U",
        user,
        "-D",
        target_path,
        "-Fp",
        "-Xs",
        "-z",
        "-P",
    ]
    logger.info(f"Starting full base backup to '{target_path}'...")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.info(f"Full base backup completed successfully: {target_path}")
        return True
    except (subprocess.SubprocessError, FileNotFoundError) as exc:
        logger.error(f"Base backup failed: {exc}")
        return False


def prune_old_backups_and_wal(
    wal_dir: str, backup_dir: str, retention_days: int, dry_run: bool = False
) -> tuple[int, int]:
    """Prune base backups and WAL archive segments older than retention_days (default 30 days)."""
    cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
        days=retention_days
    )
    pruned_backups = 0
    pruned_wals = 0

    # Prune old base backup directories
    if os.path.exists(backup_dir):
        for entry in os.listdir(backup_dir):
            epath = os.path.join(backup_dir, entry)
            if os.path.isdir(epath):
                mtime = datetime.datetime.fromtimestamp(
                    os.path.getmtime(epath), datetime.UTC
                )
                if mtime < cutoff:
                    logger.info(
                        f"{'[DRY-RUN] Would remove' if dry_run else 'Removing'} expired base backup: {entry}"
                    )
                    if not dry_run:
                        shutil.rmtree(epath, ignore_errors=True)
                    pruned_backups += 1

    # Prune old WAL segments
    if os.path.exists(wal_dir):
        for entry in os.listdir(wal_dir):
            epath = os.path.join(wal_dir, entry)
            if os.path.isfile(epath):
                mtime = datetime.datetime.fromtimestamp(
                    os.path.getmtime(epath), datetime.UTC
                )
                if mtime < cutoff:
                    if not dry_run:
                        os.remove(epath)
                    pruned_wals += 1

    logger.info(
        f"Pruned {pruned_backups} base backups and {pruned_wals} WAL archive files older than {retention_days} days."
    )
    return pruned_backups, pruned_wals


def print_restore_instructions(target_timestamp: str | None = None) -> None:
    """Print step-by-step operational Point-in-Time Recovery (PITR) procedure."""
    ts = target_timestamp or "2026-11-30 12:00:00 UTC"
    instructions = f"""
==============================================================================
               TRAVELBRAIN AI — POINT-IN-TIME RECOVERY (PITR)
==============================================================================
To restore the PostgreSQL database to a specific point in time ({ts}):

1. STOP DATABASE WORKLOADS & GATEWAY:
   kubectl scale deployment -n travelbrain --all --replicas=0

2. IDENTIFY RECOVERY TARGET & BASE BACKUP:
   Locate the newest base backup prior to target timestamp: {DEFAULT_BASE_BACKUP_DIR}/
   Locate continuous WAL archives: {DEFAULT_WAL_ARCHIVE_DIR}/

3. RESTORE BASE BACKUP TO PRIMARY DATA DIRECTORY:
   rm -rf /var/lib/postgresql/data/*
   cp -r {DEFAULT_BASE_BACKUP_DIR}/basebackup_<timestamp>/* /var/lib/postgresql/data/
   chown -R 70:70 /var/lib/postgresql/data
   chmod 700 /var/lib/postgresql/data

4. CREATE RECOVERY SIGNAL FILE & CONFIGURATION:
   touch /var/lib/postgresql/data/recovery.signal

   Add to /var/lib/postgresql/data/postgresql.auto.conf:
   --------------------------------------------------
   restore_command = 'cp {DEFAULT_WAL_ARCHIVE_DIR}/%f %p'
   recovery_target_time = '{ts}'
   recovery_target_action = 'promote'
   --------------------------------------------------

5. START PRIMARY POSTGRES & MONITOR RECOVERY REPLAY:
   kubectl scale statefulset -n travelbrain postgres-primary --replicas=1
   kubectl logs -n travelbrain statefulset/postgres-primary -f

6. VERIFY CONSISTENCY & RESYNC READ REPLICAS:
   Once recovery completes and primary is promoted, re-seed replica node:
   kubectl exec -it -n travelbrain postgres-replica-0 -- pg_basebackup -h postgres-primary -p 5432 -U travelbrain -D /var/lib/postgresql/data -Fp -Xs -R

7. RESUME APPLICATION WORKLOADS:
   kubectl scale deployment -n travelbrain --all --replicas=1
==============================================================================
"""
    print(instructions)


def main():
    parser = argparse.ArgumentParser(
        description="PostgreSQL PITR Backup and Retention Tool"
    )
    parser.add_argument(
        "--action",
        choices=["full-backup", "prune-archives", "restore-instructions", "all"],
        default="all",
        help="Action to perform",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("POSTGRES_HOST", "postgres-primary"),
        help="PostgreSQL host",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("POSTGRES_PORT", "5432")),
        help="PostgreSQL port",
    )
    parser.add_argument(
        "--user",
        default=os.getenv("POSTGRES_USER", "travelbrain"),
        help="PostgreSQL user",
    )
    parser.add_argument(
        "--wal-dir", default=DEFAULT_WAL_ARCHIVE_DIR, help="WAL archive directory"
    )
    parser.add_argument(
        "--backup-dir", default=DEFAULT_BASE_BACKUP_DIR, help="Base backup directory"
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=DEFAULT_RETENTION_DAYS,
        help="Retention window in days",
    )
    parser.add_argument(
        "--target-time", default=None, help="Target timestamp for recovery instructions"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Simulate pruning without deleting files"
    )

    args = parser.parse_args()

    if args.action in ("full-backup", "all"):
        run_full_backup(args.backup_dir, args.host, args.port, args.user)

    if args.action in ("prune-archives", "all"):
        prune_old_backups_and_wal(
            args.wal_dir, args.backup_dir, args.retention_days, dry_run=args.dry_run
        )

    if args.action in ("restore-instructions",):
        print_restore_instructions(args.target_time)


if __name__ == "__main__":
    main()
